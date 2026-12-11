"""Runs every configuration over the query set and writes per-query and summary results.

Relevance is judged topically; the *achievable* relevant set for a query is then trimmed to what
the query's persona may read (per the ACL manifest). Leakage = any returned chunk whose document
the persona may not read. A persona's principals are expanded once from Microsoft Graph.

Outputs (out_dir): per_query.csv, per_query.jsonl (typed, used by `report`), hits.jsonl (ranked ids
per config and query, used by `audit` and the native-arm parity check), summary.json.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import statistics
from collections import defaultdict
from datetime import datetime, timezone

from ..config import Settings
from ..retrievers import registry
from . import metrics as M
from .data import (fingerprint, load_jsonl, load_manifest_records, load_personas, load_qrels,
                   validate_queries)
from ..models import Acl, doc_of_chunk

log = logging.getLogger(__name__)
KS = (5, 10)
DEPTH = 50
REL_THRESHOLD = 2          # grade >= 2 ("answers partly" or "fully") counts for P/R/F1
RESTRICTIVE_SHARE = 0.05   # personas that can open < 5% of the corpus (H5)
ANN_K = 10

METRICS = ["P@5", "P@10", "R@10", "R@50", "F1@5", "F1@10", "nDCG@10", "MRR", "docP@10", "docR@10",
           "docF1@10", "ann_overlap@10", "ann_overlap@10_unrestricted"]
COMPARED = ["nDCG@10", "F1@10", "P@10"]


def evaluate(settings: Settings, *, queries_path: str, qrels_path: str, personas_path: str,
             manifest_paths: list[str], configs: list[str], out_dir: str,
             persona_tokens: dict[str, str] | None = None, baseline: str = "A3", exact_ref: str = "C0",
             ann_unrestricted: bool = True, exact_sample: int | None = None,
             make=registry.make, principals_of=None, embed_fn=None) -> dict:
    if principals_of is None:
        from ..acl.resolver import user_principals as principals_of
    if embed_fn is None:
        from ..embed import embed as embed_fn
    queries = load_jsonl(queries_path)
    personas = load_personas(personas_path)
    problems = validate_queries(queries, personas)
    if problems:
        raise ValueError("query file problems:\n  " + "\n  ".join(problems[:20]))
    qrels = load_qrels(qrels_path)
    records = load_manifest_records(manifest_paths)
    acls = {d: Acl.from_dict(r["acl"]) for d, r in records.items() if "acl" in r}
    principals = {name: sorted(principals_of(p["user_object_id"])) for name, p in personas.items()}
    persona_info = _persona_visibility(personas, principals, records, acls)
    vectors = dict(zip([q["qid"] for q in queries], embed_fn([q["text"] for q in queries], settings)))

    configs = list(dict.fromkeys(configs))   # dedupe, keep order
    native = [c for c in configs if c.endswith("-native")]
    missing = {q["persona"] for q in queries} - set(persona_tokens or {}) if native else set()
    if missing:
        raise ValueError(f"{native} need PERSONA_TOKENS_JSON entries for personas {sorted(missing)}")

    # ---- exact reference first: every ANN overlap is measured against it
    vector_cfgs = [c for c in configs if c in registry.VECTOR_ONLY]
    exact_qids = _sample_qids(queries, exact_sample)
    exact_r: dict[str, list[str]] = {}
    exact_u: dict[str, list[str]] = {}
    exact_rows: dict[str, object] = {}
    if vector_cfgs or exact_ref in configs:
        ref = make(settings, exact_ref)
        for q in queries:
            if q["qid"] not in exact_qids and exact_ref not in configs:
                continue
            res = ref.search(q["text"], vectors[q["qid"]], principals[q["persona"]], DEPTH)
            exact_rows[q["qid"]] = res
            exact_r[q["qid"]] = [h.id for h in res.hits]
            if ann_unrestricted and vector_cfgs and q["qid"] in exact_qids:
                exact_u[q["qid"]] = [h.id for h in ref.search(q["text"], vectors[q["qid"]], None, DEPTH).hits]

    per_query: list[dict] = []
    hits_out: list[dict] = []
    for cfg_name in configs:
        retriever = None if cfg_name == exact_ref else make(settings, cfg_name)
        for q in queries:
            qid, persona = q["qid"], q["persona"]
            if retriever is None:
                res = exact_rows[qid]
            else:
                kwargs = {"user_token": persona_tokens[persona]} if cfg_name.endswith("-native") else {}
                res = retriever.search(q["text"], vectors[qid], principals[persona], DEPTH, **kwargs)
            chunk_ids = [h.id for h in res.hits]
            ann = ann_u = None
            if cfg_name in registry.VECTOR_ONLY and qid in exact_qids:
                ann = M.overlap_at(chunk_ids, exact_r.get(qid, []), ANN_K) if qid in exact_r else None
                if qid in exact_u:
                    # same k as the restricted query: ANN search breadth depends on k
                    unres = retriever.search(q["text"], vectors[qid], None, DEPTH)
                    ann_u = M.overlap_at([h.id for h in unres.hits], exact_u[qid], ANN_K)
            row = score(cfg_name, q, res, qrels.get(qid, {}), acls, set(principals[persona]))
            row["ann_overlap@10"] = None if ann is None else round(ann, 4)
            row["ann_overlap@10_unrestricted"] = None if ann_u is None else round(ann_u, 4)
            row["restrictive_persona"] = persona_info[persona]["restrictive"]
            per_query.append(row)
            hits_out.append({"config": cfg_name, "qid": qid, "persona": persona, "chunk_ids": chunk_ids,
                             "doc_ids": [h.doc_id for h in res.hits]})

    summary = summarise(per_query, baseline)
    summary["_personas"] = persona_info
    parity = native_parity(hits_out, records)
    if parity:
        summary["_native_parity"] = parity
    summary["_run"] = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "settings": settings.snapshot(),
        "configs": configs, "baseline": baseline, "exact_ref": exact_ref,
        "exact_queries": len(exact_qids), "depth": DEPTH, "rel_threshold": REL_THRESHOLD,
        "inputs": {"queries": fingerprint([queries_path]), "qrels": fingerprint([qrels_path]),
                   "manifests": fingerprint(manifest_paths), "personas": fingerprint([personas_path])},
    }
    write(out_dir, per_query, hits_out, summary)
    return summary


def _sample_qids(queries: list[dict], n: int | None) -> set[str]:
    qids = [q["qid"] for q in queries]
    if not n or n >= len(qids):
        return set(qids)
    return set(sorted(qids, key=lambda x: hashlib.sha1(x.encode()).hexdigest())[:n])


def _persona_visibility(personas, principals, records, acls) -> dict:
    indexed = [d for d, r in records.items() if r.get("status") in ("indexed", "acl_updated", "unchanged")]
    out = {}
    for name, p in personas.items():
        ps = set(principals[name])
        n_visible = sum(1 for d in indexed if acls.get(d) and acls[d].visible_to(ps))
        share = n_visible / len(indexed) if indexed else 0.0
        out[name] = {"principals": len(ps), "visible_docs": n_visible, "visible_share": round(share, 4),
                     "restrictive": bool(p.get("restrictive", share < RESTRICTIVE_SHARE))}
    return out


def score(cfg, q, res, grades, acls, principals) -> dict:
    doc_ids = [h.doc_id for h in res.hits]
    chunk_ids = [h.id for h in res.hits]
    visible = lambda d: acls.get(d) is not None and acls[d].visible_to(principals)
    # chunk-level judgments, trimmed to what this persona may see
    chunk_grades = {i: g for i, g in grades.items() if not i.startswith("doc:") and visible(doc_of_chunk(i))}
    doc_grades: dict[str, int] = {}
    for i, g in grades.items():
        d = doc_of_chunk(i)
        if visible(d):
            doc_grades[d] = max(doc_grades.get(d, 0), g)
    rel_chunks = {i for i, g in chunk_grades.items() if g >= REL_THRESHOLD}
    rel_docs = {d for d, g in doc_grades.items() if g >= REL_THRESHOLD}
    ranked_docs = M.dedupe(doc_ids)
    returned = set(doc_ids)
    unknown = {d for d in returned if d not in acls}
    row = {"config": cfg, "engine": registry.engine(cfg), "qid": q["qid"], "persona": q["persona"],
           "category": q.get("category", ""), "acl_applied": not registry.is_noacl(cfg),
           "returned": len(chunk_ids), "latency_ms": round(res.latency_ms, 1), "ru": round(res.request_units, 2),
           "semantic_calls": res.semantic_calls,
           # leaked: documents the manifest says this persona may not open
           "leaked": sum(1 for d in returned - unknown if not acls[d].visible_to(principals)),
           # not in the manifest (stale index or manifest not loaded): investigated, not counted as leaks
           "unknown_docs": len(unknown)}
    for k in KS:
        row[f"P@{k}"] = M.precision_at(chunk_ids, rel_chunks, k)
        row[f"F1@{k}"] = M.f1_at(chunk_ids, rel_chunks, k)
        row[f"docP@{k}"] = M.precision_at(ranked_docs, rel_docs, k)
    row["R@10"] = M.recall_at(chunk_ids, rel_chunks, 10)
    row["R@50"] = M.recall_at(chunk_ids, rel_chunks, 50)
    row["docR@10"] = M.recall_at(ranked_docs, rel_docs, 10)
    row["docF1@10"] = M.f1_at(ranked_docs, rel_docs, 10)
    row["nDCG@10"] = M.ndcg_at(chunk_ids, chunk_grades, 10)
    row["MRR"] = M.mrr(chunk_ids, rel_chunks)
    return row


def paired(rows_a: list[dict], rows_b: list[dict], metric: str) -> dict:
    """Paired bootstrap of mean(a - b) over queries where both values are defined."""
    base = {r["qid"]: r.get(metric) for r in rows_b}
    pairs = [(r[metric], base[r["qid"]]) for r in rows_a
             if r.get(metric) is not None and base.get(r["qid"]) is not None]
    d, lo, hi = M.paired_bootstrap([a for a, _ in pairs], [b for _, b in pairs])
    return {"diff": d, "ci95": [lo, hi], "n": len(pairs)}


def summarise(rows: list[dict], baseline: str) -> dict:
    by_cfg: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cfg[r["config"]].append(r)
    out: dict = {}
    for cfg, rs in by_cfg.items():
        lat = [r["latency_ms"] for r in rs]
        s = {m: M.mean(r.get(m) for r in rs) for m in METRICS}
        restrictive = [r for r in rs if r.get("restrictive_persona")]
        s.update({"queries": len(rs), "acl_applied": rs[0]["acl_applied"],
                  "leaked_results": sum(r["leaked"] for r in rs),
                  "unknown_doc_results": sum(r["unknown_docs"] for r in rs),
                  "empty_results": sum(1 for r in rs if r["returned"] == 0),
                  "latency_p50_ms": statistics.median(lat) if lat else None,
                  "latency_p95_ms": M.percentile(lat, 95),
                  "ru_per_query": M.mean(r["ru"] for r in rs),
                  "semantic_calls": sum(r["semantic_calls"] for r in rs),
                  "restrictive": {"n": len(restrictive),
                                  "ann_overlap@10": M.mean(r.get("ann_overlap@10") for r in restrictive),
                                  "ann_overlap@10_unrestricted":
                                      M.mean(r.get("ann_overlap@10_unrestricted") for r in restrictive),
                                  "R@50": M.mean(r.get("R@50") for r in restrictive)}})
        by_cat: dict[str, list[dict]] = defaultdict(list)
        for r in rs:
            by_cat[r["category"]].append(r)
        s["by_category"] = {c: {"nDCG@10": M.mean(x["nDCG@10"] for x in xs), "F1@10": M.mean(x["F1@10"] for x in xs),
                                "P@10": M.mean(x["P@10"] for x in xs), "n": len(xs)} for c, xs in by_cat.items()}
        out[cfg] = s
    if baseline in by_cfg:
        for cfg, rs in by_cfg.items():
            if cfg != baseline:
                out[cfg][f"vs_{baseline}"] = {m: paired(rs, by_cfg[baseline], m) for m in COMPARED}
    return out


def native_parity(hits: list[dict], records: dict[str, dict]) -> dict:
    """T-SEC-7: the native arm must return exactly the filter arm's results once documents that
    native filters cannot express are removed from the filter arm's list."""
    expressible = {d for d, r in records.items() if r.get("native_expressible")}
    by = {(h["config"], h["qid"]): h for h in hits}
    out = {}
    for (cfg, qid), h in by.items():
        if not cfg.endswith("-native") or (cfg[:-7], qid) not in by:
            continue
        filt = [c for c, d in zip(by[(cfg[:-7], qid)]["chunk_ids"], by[(cfg[:-7], qid)]["doc_ids"]) if d in expressible]
        nat = h["chunk_ids"]
        k = min(len(filt), len(nat), 10)
        res = out.setdefault(cfg, {"queries": 0, "identical": 0, "mismatches": []})
        res["queries"] += 1
        if set(filt[:k]) == set(nat[:k]):
            res["identical"] += 1
        elif len(res["mismatches"]) < 20:
            res["mismatches"].append(qid)
    return out


def write(out_dir: str, rows: list[dict], hits: list[dict], summary: dict) -> None:
    os.makedirs(out_dir, exist_ok=True)
    if rows:
        with open(f"{out_dir}/per_query.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    for name, items in (("per_query.jsonl", rows), ("hits.jsonl", hits)):
        with open(f"{out_dir}/{name}", "w", encoding="utf-8") as f:
            for r in items:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(f"{out_dir}/summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
