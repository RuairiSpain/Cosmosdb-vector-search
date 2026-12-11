"""Runs every configuration over the query set and writes per-query and summary results.

Relevance is judged topically; the *achievable* relevant set for a query is then trimmed to what
the query's persona may read (per the ACL manifest). Leakage = any returned chunk whose document
the persona may not read. A persona's principals are expanded once from Microsoft Graph.
"""
from __future__ import annotations

import csv
import json
import logging
import statistics
from collections import defaultdict

from ..acl.resolver import user_principals
from ..config import Settings
from ..embed import embed
from ..retrievers.registry import make
from . import metrics as M
from .data import load_jsonl, load_manifest, load_personas, load_qrels

log = logging.getLogger(__name__)
KS = (5, 10)
DEPTH = 50
REL_THRESHOLD = 2   # grade >= 2 ("relevant" or "highly relevant") counts for P/R/F1


def evaluate(settings: Settings, *, queries_path: str, qrels_path: str, personas_path: str,
             manifest_paths: list[str], configs: list[str], out_dir: str,
             persona_tokens: dict[str, str] | None = None, baseline: str = "A3") -> dict:
    queries = load_jsonl(queries_path)
    qrels = load_qrels(qrels_path)
    personas = load_personas(personas_path)
    acls = load_manifest(manifest_paths)
    principals = {name: sorted(user_principals(p["user_object_id"])) for name, p in personas.items()}
    vectors = dict(zip([q["qid"] for q in queries], embed([q["text"] for q in queries], settings)))

    per_query: list[dict] = []
    exact_runs: dict[str, list[str]] = {}
    for cfg_name in (["C0"] if "C0" not in configs else []) + configs:
        retriever = make(settings, cfg_name)
        for q in queries:
            persona = q["persona"]
            kwargs = {}
            if cfg_name.endswith("-native"):
                kwargs["user_token"] = (persona_tokens or {})[persona]
            res = retriever.search(q["text"], vectors[q["qid"]], principals[persona], DEPTH, **kwargs)
            chunk_ids = [h.id for h in res.hits]
            if cfg_name == "C0":
                exact_runs[q["qid"]] = chunk_ids
                if "C0" not in configs:
                    continue
            per_query.append(_score(cfg_name, q, res, chunk_ids, qrels.get(q["qid"], {}), acls,
                                    set(principals[persona]), exact_runs.get(q["qid"], [])))
    summary = _summarise(per_query, baseline)
    _write(out_dir, per_query, summary)
    return summary


def _score(cfg, q, res, chunk_ids, grades, acls, principals, exact) -> dict:
    doc_ids = [h.doc_id for h in res.hits]
    visible = lambda doc_id: acls.get(doc_id) is not None and acls[doc_id].visible_to(principals)
    # chunk-level judgments, trimmed to what this persona may see
    chunk_grades = {i: g for i, g in grades.items() if not i.startswith("doc:") and visible(i.split("-")[0])}
    doc_grades: dict[str, int] = {}
    for i, g in grades.items():
        d = i[4:] if i.startswith("doc:") else i.split("-")[0]
        if visible(d):
            doc_grades[d] = max(doc_grades.get(d, 0), g)
    rel_chunks = {i for i, g in chunk_grades.items() if g >= REL_THRESHOLD}
    rel_docs = {d for d, g in doc_grades.items() if g >= REL_THRESHOLD}
    ranked_docs = M.dedupe(doc_ids)
    row = {"config": cfg, "qid": q["qid"], "persona": q["persona"], "category": q.get("category", ""),
           "latency_ms": round(res.latency_ms, 1), "ru": round(res.request_units, 2),
           "semantic_calls": res.semantic_calls,
           "leaked": sum(1 for d in set(doc_ids) if not visible(d)),
           "ann_overlap@10": round(M.overlap_at(chunk_ids, exact, 10), 4) if exact else None}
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


METRICS = ["P@5", "P@10", "R@10", "R@50", "F1@10", "nDCG@10", "MRR", "docP@10", "docR@10", "docF1@10",
           "ann_overlap@10"]


def _summarise(rows: list[dict], baseline: str) -> dict:
    by_cfg: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cfg[r["config"]].append(r)
    out = {}
    for cfg, rs in by_cfg.items():
        lat = sorted(r["latency_ms"] for r in rs)
        s = {m: M.mean(r.get(m) for r in rs) for m in METRICS}
        s.update({"queries": len(rs), "leaked_results": sum(r["leaked"] for r in rs),
                  "latency_p50_ms": statistics.median(lat),
                  "latency_p95_ms": lat[min(len(lat) - 1, int(0.95 * len(lat)))],
                  "ru_per_query": M.mean(r["ru"] for r in rs),
                  "semantic_calls": sum(r["semantic_calls"] for r in rs)})
        by_cat: dict[str, list[dict]] = defaultdict(list)
        for r in rs:
            by_cat[r["category"]].append(r)
        s["by_category"] = {c: {"nDCG@10": M.mean(x["nDCG@10"] for x in xs),
                                "F1@10": M.mean(x["F1@10"] for x in xs), "n": len(xs)} for c, xs in by_cat.items()}
        out[cfg] = s
    if baseline in by_cfg:
        base = {r["qid"]: r for r in by_cfg[baseline]}
        for cfg, rs in by_cfg.items():
            pairs = [(r["nDCG@10"], base[r["qid"]]["nDCG@10"]) for r in rs
                     if r["qid"] in base and r["nDCG@10"] is not None and base[r["qid"]]["nDCG@10"] is not None]
            d, lo, hi = M.paired_bootstrap([a for a, _ in pairs], [b for _, b in pairs])
            out[cfg][f"nDCG@10_vs_{baseline}"] = {"diff": d, "ci95": [lo, hi]}
    return out


def _write(out_dir: str, rows: list[dict], summary: dict) -> None:
    import os
    os.makedirs(out_dir, exist_ok=True)
    with open(f"{out_dir}/per_query.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with open(f"{out_dir}/summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
