"""Command line entry point.

  ingest      extract, chunk, embed and load one source into both engines (full or --incremental)
  profile     corpus / permission profile from manifests (week 1)
  check       chunk-count parity between engines + index sizes (week 2)
  pool        judging pool from every config (blind to configs)
  judge       LLM-as-judge grades
  kappa       human vs LLM agreement and calibration gate
  merge-qrels human + LLM grades -> frozen qrels (only if the gate passed)
  evaluate    run configs, compute relevance, leakage, latency, RU
  loadtest    replay at production rate against one config
  audit       independent permission audit (T-SEC-2/3)
  probe       permission-freshness probe (T-SEC-6 / H8)
  cost        monthly cost model (H6)
  report      H1-H8 decision table from the outputs above

Input paths may be ``runs:<blob name>`` to read from the runs container.
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import time

from .config import Settings


def _jdump(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


def _write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(_jdump(obj))


def _paths(s: Settings, csv_paths: str) -> list[str]:
    from .storage import resolve
    out = []
    for p in [x for x in csv_paths.split(",") if x]:
        p = resolve(p, s.runs_blob_url)
        out += sorted(glob.glob(p)) or [p]
    return out


def _principals(s: Settings, personas_path: str) -> dict[str, set[str]]:
    from .acl.resolver import user_principals
    from .evaluation.data import load_personas
    return {n: user_principals(p["user_object_id"]) for n, p in load_personas(personas_path).items()}


def build_parser() -> argparse.ArgumentParser:
    env = os.getenv
    p = argparse.ArgumentParser(prog="searchbench")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest", help="extract, chunk, embed and load one source into both engines")
    i.add_argument("--source", choices=["sharepoint", "azurefiles"], required=True)
    i.add_argument("--sample-rate", type=float, default=float(env("SAMPLE_RATE", "1.0")))
    i.add_argument("--limit", type=int)
    i.add_argument("--incremental", action="store_true", default=env("INCREMENTAL") == "true",
                   help="skip unchanged files, patch ACL-only changes, delete removed files")
    i.add_argument("--dry-run", action="store_true", help="read sources, ACLs and content; write nothing")
    i.add_argument("--acl-only", action="store_true", help="with --dry-run: profile ACLs without downloading content")

    pr = sub.add_parser("profile", help="corpus and permission profile from manifests")
    pr.add_argument("--manifests", required=True)
    pr.add_argument("--personas")

    ck = sub.add_parser("check", help="chunk-count parity between engines and index sizes")
    ck.add_argument("--manifests", required=True)

    po = sub.add_parser("pool", help="build the judging pool from the top-N of every config")
    po.add_argument("--queries", required=True)
    from .evaluation.pooling import DEFAULT_POOL_CONFIGS
    po.add_argument("--configs", default=",".join(DEFAULT_POOL_CONFIGS))
    po.add_argument("--depth", type=int, default=20)
    po.add_argument("--out", default="pool.tsv")

    j = sub.add_parser("judge", help="LLM-as-judge grades for a pool file (calibrate with kappa first)")
    j.add_argument("--pool", required=True)
    j.add_argument("--out", default="qrels_llm.tsv")
    j.add_argument("--only-unlabelled", action="store_true")

    k = sub.add_parser("kappa", help="agreement between human and LLM grades")
    k.add_argument("--human", required=True)
    k.add_argument("--llm", required=True)
    k.add_argument("--min-pairs", type=int, default=100)
    k.add_argument("--min-kappa", type=float, default=0.7)

    m = sub.add_parser("merge-qrels", help="human grades + LLM grades -> qrels (gate must pass)")
    m.add_argument("--human", required=True)
    m.add_argument("--llm", required=True)
    m.add_argument("--out", default="qrels.tsv")
    m.add_argument("--force", action="store_true")

    e = sub.add_parser("evaluate", help="run all configs and compute P/R/F1/nDCG/MRR, leakage, latency, RU")
    e.add_argument("--queries", required=True)
    e.add_argument("--qrels", default=env("QRELS", "/data/qrels.tsv"))
    e.add_argument("--personas", default=env("PERSONAS", "/data/personas.json"))
    e.add_argument("--manifests", default=env("MANIFESTS", "runs:state/sharepoint/manifest.jsonl,"
                                                           "runs:state/azurefiles/manifest.jsonl"))
    e.add_argument("--configs", default=env("CONFIGS", "A1,A2,A3,A4,A5,C0,C1,C1b,C2,C3,C3w,C5"))
    e.add_argument("--baseline", default="A3")
    e.add_argument("--exact-ref", default=env("EXACT_REF", "C0"), help="C0 (Cosmos brute force) or A0")
    e.add_argument("--exact-sample", type=int, default=int(env("EXACT_SAMPLE", "0")) or None,
                   help="run the exact reference on N queries only (brute force is costly at full scale)")
    e.add_argument("--no-ann-unrestricted", action="store_true")
    e.add_argument("--out", default="results")

    lt = sub.add_parser("loadtest", help="replay queries at production rate against one config")
    lt.add_argument("--config", default=env("CONFIG", "C3"))
    lt.add_argument("--queries", default=env("QUERIES", "/data/queries.jsonl"))
    lt.add_argument("--personas", default=env("PERSONAS", "/data/personas.json"))
    lt.add_argument("--per-day", type=int, default=2000)
    lt.add_argument("--business-hours", type=float, default=10)
    lt.add_argument("--peak-factor", type=float, default=3.0)
    lt.add_argument("--qps", type=float, help="explicit rate (stress test); overrides the daily volume")
    lt.add_argument("--minutes", type=float, default=30)
    lt.add_argument("--out", default="loadtest.json")

    a = sub.add_parser("audit", help="independent permission audit T-SEC-2/3")
    a.add_argument("--hits", required=True, help="hits.jsonl from evaluate")
    a.add_argument("--manifests", required=True)
    a.add_argument("--personas", default=env("PERSONAS", "/data/personas.json"))
    a.add_argument("--per-persona", type=int, default=200)
    a.add_argument("--files-results", help="CSV from infra/scripts/check-access.ps1")
    a.add_argument("--out", default="audit.json")

    pb = sub.add_parser("probe", help="time until a permission change is visible (T-SEC-6)")
    pb.add_argument("--persona", required=True)
    pb.add_argument("--personas", default=env("PERSONAS", "/data/personas.json"))
    pb.add_argument("--doc-id", required=True)
    pb.add_argument("--expect", choices=["hidden", "visible"], required=True)
    pb.add_argument("--changed-at", required=True, help="ISO-8601 time the permission was changed at source")
    pb.add_argument("--configs", default="C3,A3")
    pb.add_argument("--interval", type=int, default=60)
    pb.add_argument("--timeout-min", type=float, default=180)
    pb.add_argument("--out", default="freshness.json")

    c = sub.add_parser("cost", help="monthly cost per engine (H6)")
    c.add_argument("--summary", required=True)
    c.add_argument("--prices", required=True)
    c.add_argument("--cosmos-config", default="C3")
    c.add_argument("--search-config", default="A3")
    c.add_argument("--cosmos-write-ru", type=float, required=True, help="sum of cosmos_write_ru from full ingestion")
    c.add_argument("--cosmos-storage-gb", type=float, required=True, help="one container (production keeps one)")
    c.add_argument("--search-storage-gb", type=float, required=True, help="from `check` (one index)")
    c.add_argument("--search-vector-gb", type=float, required=True)
    c.add_argument("--search-sku", default="standard")
    c.add_argument("--search-replicas", type=int, default=2)
    c.add_argument("--peak-qps", type=float, default=2000 / (10 * 3600) * 3)
    c.add_argument("--out", default="cost.json")

    r = sub.add_parser("report", help="H1-H8 decision table")
    r.add_argument("--results", required=True, help="evaluate --out directory")
    r.add_argument("--loadtests", default="", help="comma-separated loadtest JSON files")
    r.add_argument("--freshness", default="", help="comma-separated probe JSON files")
    r.add_argument("--cost")
    r.add_argument("--audit")
    r.add_argument("--out", default="decision.md")
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = build_parser()
    a = parser.parse_args(argv)
    if a.cmd == "ingest" and a.acl_only and not a.dry_run:
        parser.error("--acl-only requires --dry-run (it must not replace the stored manifest)")
    s = Settings()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    from .storage import upload

    if a.cmd == "ingest":
        _ingest(s, a, stamp)
    elif a.cmd == "profile":
        from .evaluation.data import load_manifest_records
        from .evaluation.profile import profile
        principals = _principals(s, a.personas) if a.personas else None
        print(_jdump(profile(load_manifest_records(_paths(s, a.manifests)), principals)))
    elif a.cmd == "check":
        from .evaluation.check import check
        from .evaluation.data import load_manifest_records
        print(_jdump(check(s, load_manifest_records(_paths(s, a.manifests)))))
    elif a.cmd == "pool":
        from .evaluation.pooling import build_pool
        print(build_pool(s, a.queries, a.configs.split(","), a.depth, a.out), "pairs to judge ->", a.out)
    elif a.cmd == "judge":
        from .evaluation.pooling import llm_judge
        print(_jdump(llm_judge(s, a.pool, a.out, only_unlabelled=a.only_unlabelled)))
    elif a.cmd == "kappa":
        from .evaluation.pooling import kappa
        res = kappa(a.human, a.llm, a.min_pairs, a.min_kappa)
        print(_jdump(res))
        return 0 if res["gate_pass"] else 2
    elif a.cmd == "merge-qrels":
        from .evaluation.pooling import merge
        print(_jdump(merge(a.human, a.llm, a.out, a.force)))
    elif a.cmd == "evaluate":
        from .evaluation.run import evaluate
        tokens = json.loads(os.getenv("PERSONA_TOKENS_JSON", "{}")) or None
        from .storage import resolve
        summary = evaluate(s, queries_path=resolve(a.queries, s.runs_blob_url),
                           qrels_path=resolve(a.qrels, s.runs_blob_url),
                           personas_path=resolve(a.personas, s.runs_blob_url),
                           manifest_paths=_paths(s, a.manifests), configs=a.configs.split(","),
                           out_dir=a.out, persona_tokens=tokens, baseline=a.baseline, exact_ref=a.exact_ref,
                           ann_unrestricted=not a.no_ann_unrestricted, exact_sample=a.exact_sample)
        for f in ("per_query.csv", "per_query.jsonl", "hits.jsonl", "summary.json"):
            upload(s.runs_blob_url, f"{a.out}/{f}", f"{stamp}/eval/{f}")
        print(_jdump(summary))
    elif a.cmd == "loadtest":
        from .evaluation.loadtest import run
        from .storage import resolve
        res = run(s, config=a.config, queries_path=resolve(a.queries, s.runs_blob_url),
                  personas_path=resolve(a.personas, s.runs_blob_url), per_day=a.per_day,
                  business_hours=a.business_hours, peak_factor=a.peak_factor, minutes=a.minutes, qps=a.qps)
        _write_json(a.out, res)
        upload(s.runs_blob_url, a.out, f"{stamp}/loadtest-{a.config}.json")
        print(_jdump(res))
    elif a.cmd == "audit":
        from .evaluation.audit import run as audit
        from .evaluation.data import load_manifest_records
        res = audit(hits_path=a.hits, records=load_manifest_records(_paths(s, a.manifests)),
                    principals=_principals(s, a.personas),
                    graph_tokens=json.loads(os.getenv("PERSONA_GRAPH_TOKENS_JSON", "{}")),
                    per_persona=a.per_persona, files_results=a.files_results)
        _write_json(a.out, res)
        print(_jdump({k: v for k, v in res.items() if k != "mismatch_details"}))
    elif a.cmd == "probe":
        from .evaluation.freshness import probe
        principals = sorted(_principals(s, a.personas)[a.persona])
        res = probe(s, doc_id=a.doc_id, principals=principals, expect=a.expect, changed_at=a.changed_at,
                    configs=a.configs.split(","), interval_s=a.interval, timeout_min=a.timeout_min)
        _write_json(a.out, res)
        upload(s.runs_blob_url, a.out, f"{stamp}/freshness-{a.doc_id}.json")
        print(_jdump(res))
    elif a.cmd == "cost":
        from .evaluation.cost import compare
        with open(a.summary, encoding="utf-8") as f:
            summary = json.load(f)
        with open(a.prices, encoding="utf-8") as f:
            prices = json.load(f)
        res = compare(prices, summary=summary, cosmos_cfg=a.cosmos_config, search_cfg=a.search_config,
                      cosmos_write_ru=a.cosmos_write_ru, cosmos_storage_gb=a.cosmos_storage_gb,
                      search_storage_gb=a.search_storage_gb, search_vector_gb=a.search_vector_gb,
                      sku=a.search_sku, replicas=a.search_replicas, peak_qps=a.peak_qps)
        _write_json(a.out, res)
        print(_jdump(res))
    elif a.cmd == "report":
        _report(a)
    return 0


def _ingest(s: Settings, a, stamp: str) -> None:
    from .pipeline import ingest, load_manifest_records
    from .storage import download_if_exists, upload
    state_dir = os.path.join(s.state_dir, a.source)
    os.makedirs(state_dir, exist_ok=True)
    manifest_state = os.path.join(state_dir, "manifest.jsonl")
    delta_state = os.path.join(state_dir, "delta.json")
    download_if_exists(s.runs_blob_url, f"state/{a.source}/manifest.jsonl", manifest_state)
    download_if_exists(s.runs_blob_url, f"state/{a.source}/delta.json", delta_state)
    previous = load_manifest_records(manifest_state)
    state = {}
    if os.path.exists(delta_state):
        with open(delta_state, encoding="utf-8") as f:
            state = json.load(f)
    old_state = json.loads(json.dumps(state))
    out = f"/tmp/manifest-{a.source}-{stamp}.jsonl"
    stats = ingest(s, a.source, sample_rate=a.sample_rate, manifest_path=out, dry_run=a.dry_run, limit=a.limit,
                   incremental=a.incremental, previous=previous, state=state, acl_only=a.acl_only)
    upload(s.runs_blob_url, out, f"{stamp}/manifest-{a.source}.jsonl")
    if not a.dry_run:
        upload(s.runs_blob_url, out, f"state/{a.source}/manifest.jsonl")
        # Advance the delta link only when every changed file was processed, so failures are retried.
        keep = state if not stats.get("error") else old_state
        with open(delta_state, "w", encoding="utf-8") as f:
            json.dump(keep, f)
        upload(s.runs_blob_url, delta_state, f"state/{a.source}/delta.json")
    print(_jdump(stats))


def _report(a) -> None:
    from .evaluation import hypotheses as H
    from .evaluation.data import load_jsonl

    def load(path):
        if not path:
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    rows = load_jsonl(os.path.join(a.results, "per_query.jsonl"))
    summary = load(os.path.join(a.results, "summary.json"))
    results = H.evaluate_all(rows, audit=load(a.audit), cost=load(a.cost),
                             loadtests=[load(p) for p in a.loadtests.split(",") if p],
                             freshness=[load(p) for p in a.freshness.split(",") if p])
    run = summary.get("_run", {})
    cfgs = [c for c in summary if not c.startswith("_")]
    lines = ["# Search benchmark decision table", "",
             f"Run {run.get('at')} | configs {', '.join(cfgs)} | inputs {run.get('inputs')}", "",
             H.markdown(results), "", "## Relevance and cost per configuration", "",
             "| Config | nDCG@10 | F1@10 | P@10 | R@50 | MRR | leaked | p95 ms | RU/query |", "|---|---|---|---|---|---|---|---|---|"]
    fmt = lambda v, n=3: "-" if v is None else (f"{v:.{n}f}" if isinstance(v, float) else str(v))
    for c in cfgs:
        x = summary[c]
        lines.append(f"| {c} | {fmt(x['nDCG@10'])} | {fmt(x['F1@10'])} | {fmt(x['P@10'])} | {fmt(x['R@50'])} | "
                     f"{fmt(x['MRR'])} | {x['leaked_results']} | {fmt(x['latency_p95_ms'], 0)} | {fmt(x['ru_per_query'], 1)} |")
    if "_native_parity" in summary:
        lines += ["", "## Native ACL arm parity (T-SEC-7)", "", "```", _jdump(summary["_native_parity"]), "```"]
    with open(a.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    _write_json(os.path.splitext(a.out)[0] + ".json", results)
    print("\n".join(lines))
