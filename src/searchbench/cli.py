"""Command line entry point: ingest | pool | judge | evaluate | loadtest | kappa."""
from __future__ import annotations

import argparse
import json
import logging
import os
import time

from .config import Settings


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    p = argparse.ArgumentParser(prog="searchbench")
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest", help="extract, chunk, embed and load one source into both engines")
    i.add_argument("--source", choices=["sharepoint", "azurefiles"], required=True)
    i.add_argument("--sample-rate", type=float, default=float(os.getenv("SAMPLE_RATE", "1.0")))
    i.add_argument("--limit", type=int)
    i.add_argument("--dry-run", action="store_true", help="read sources and ACLs only; write nothing")

    po = sub.add_parser("pool", help="build the judging pool from the top-N of every config")
    po.add_argument("--queries", required=True)
    po.add_argument("--configs", default="A1,A2,A3,A4,C1,C1b,C2,C3")
    po.add_argument("--depth", type=int, default=20)
    po.add_argument("--out", default="/tmp/pool.tsv")

    j = sub.add_parser("judge", help="LLM-as-judge grades for a pool file (calibrate with kappa first)")
    j.add_argument("--pool", required=True)
    j.add_argument("--out", default="/tmp/qrels_llm.tsv")

    k = sub.add_parser("kappa", help="agreement between human and LLM grades")
    k.add_argument("--human", required=True)
    k.add_argument("--llm", required=True)

    e = sub.add_parser("evaluate", help="run all configs and compute P/R/F1/nDCG/MRR, leakage, latency, RU")
    e.add_argument("--queries", required=True)
    e.add_argument("--qrels", default=os.getenv("QRELS", "/data/qrels.tsv"))
    e.add_argument("--personas", default=os.getenv("PERSONAS", "/data/personas.json"))
    e.add_argument("--manifests", default=os.getenv("MANIFESTS", "/data/manifest-sharepoint.jsonl,/data/manifest-azurefiles.jsonl"))
    e.add_argument("--configs", default=os.getenv("CONFIGS", "A1,A2,A3,A4,A5,C0,C1,C1b,C2,C3,C3w,C5"))
    e.add_argument("--baseline", default="A3")
    e.add_argument("--out", default="/tmp/results")

    lt = sub.add_parser("loadtest", help="replay queries at production rate against one config")
    lt.add_argument("--config", default=os.getenv("CONFIG", "C3"))
    lt.add_argument("--queries", default=os.getenv("QUERIES", "/data/queries.jsonl"))
    lt.add_argument("--personas", default=os.getenv("PERSONAS", "/data/personas.json"))
    lt.add_argument("--per-day", type=int, default=2000)
    lt.add_argument("--business-hours", type=float, default=10)
    lt.add_argument("--peak-factor", type=float, default=3.0)
    lt.add_argument("--minutes", type=float, default=30)

    a = p.parse_args(argv)
    s = Settings()
    stamp = time.strftime("%Y%m%d-%H%M%S")

    if a.cmd == "ingest":
        from .pipeline import ingest
        from .storage import upload
        path = f"/tmp/manifest-{a.source}.jsonl"
        stats = ingest(s, a.source, sample_rate=a.sample_rate, manifest_path=path, dry_run=a.dry_run, limit=a.limit)
        upload(s.runs_blob_url, path, f"{stamp}/manifest-{a.source}.jsonl")
        print(json.dumps(stats, indent=2))
    elif a.cmd == "pool":
        from .evaluation.pooling import build_pool
        print(build_pool(s, a.queries, a.configs.split(","), a.depth, a.out), "pairs to judge ->", a.out)
    elif a.cmd == "judge":
        from .evaluation.pooling import llm_judge
        print(llm_judge(s, a.pool, a.out), "grades ->", a.out)
    elif a.cmd == "kappa":
        from .evaluation.data import load_qrels
        from .evaluation.metrics import cohen_kappa
        h, l = load_qrels(a.human), load_qrels(a.llm)
        pairs = [(g, l[q][i]) for q in h for i, g in h[q].items() if i in l.get(q, {})]
        print(json.dumps({"pairs": len(pairs), "kappa": cohen_kappa([x for x, _ in pairs], [y for _, y in pairs])}))
    elif a.cmd == "evaluate":
        from .evaluation.run import evaluate
        from .storage import upload
        tokens = json.loads(os.getenv("PERSONA_TOKENS_JSON", "{}")) or None
        summary = evaluate(s, queries_path=a.queries, qrels_path=a.qrels, personas_path=a.personas,
                           manifest_paths=a.manifests.split(","), configs=a.configs.split(","),
                           out_dir=a.out, persona_tokens=tokens, baseline=a.baseline)
        for f in ("per_query.csv", "summary.json"):
            upload(s.runs_blob_url, f"{a.out}/{f}", f"{stamp}/{f}")
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    elif a.cmd == "loadtest":
        from .evaluation.loadtest import run
        print(json.dumps(run(s, config=a.config, queries_path=a.queries, personas_path=a.personas,
                             per_day=a.per_day, business_hours=a.business_hours,
                             peak_factor=a.peak_factor, minutes=a.minutes), indent=2))
    return 0
