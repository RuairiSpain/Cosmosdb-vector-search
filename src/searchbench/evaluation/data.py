"""Loading queries, personas, relevance judgments (qrels) and the ingestion ACL manifest."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict

from ..models import Acl

CATEGORIES = {"exact", "natural", "paraphrase", "multi_doc", "typo", "no_answer", "security"}


def load_jsonl(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_personas(path: str) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return {p["name"]: p for p in json.load(f)}


def validate_queries(queries: list[dict], personas: dict[str, dict]) -> list[str]:
    """Problems that would silently distort the results (duplicate ids, unknown personas/categories)."""
    problems, seen = [], set()
    for q in queries:
        qid = q.get("qid")
        if not qid or not q.get("text"):
            problems.append(f"query without qid/text: {q}")
            continue
        if qid in seen:
            problems.append(f"duplicate qid {qid}")
        seen.add(qid)
        if q.get("persona") not in personas:
            problems.append(f"{qid}: unknown persona {q.get('persona')!r}")
        if q.get("category") not in CATEGORIES:
            problems.append(f"{qid}: category {q.get('category')!r} not in {sorted(CATEGORIES)}")
    return problems


def load_qrels(path: str) -> dict[str, dict[str, int]]:
    """Two accepted formats:
      * qrels TSV without header: qid <tab> item_id <tab> grade  (item_id = chunk id or doc:<doc_id>)
      * a pooling file (header with qid, chunk_id, grade): rows with an empty grade are skipped
    """
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    with open(path, encoding="utf-8") as f:
        first = f.readline()
        f.seek(0)
        if first.startswith("qid\t"):
            for row in csv.DictReader(f, delimiter="\t"):
                g = (row.get("grade") or "").strip()
                if g:
                    qrels[row["qid"]][row["chunk_id"]] = int(g)
            return qrels
        for row in csv.reader(f, delimiter="\t"):
            if not row or row[0].startswith("#") or len(row) < 3 or not row[2].strip():
                continue
            qrels[row[0]][row[1]] = int(row[2])
    return qrels


def write_qrels(path: str, qrels: dict[str, dict[str, int]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for qid in sorted(qrels):
            for item, g in sorted(qrels[qid].items()):
                f.write(f"{qid}\t{item}\t{g}\n")


def load_manifest_records(paths: list[str]) -> dict[str, dict]:
    recs: dict[str, dict] = {}
    for p in paths:
        for rec in load_jsonl(p):
            if rec.get("status") != "deleted":
                recs[rec["doc_id"]] = rec
    return recs


def load_manifest(paths: list[str]) -> dict[str, Acl]:
    return {d: Acl.from_dict(r["acl"]) for d, r in load_manifest_records(paths).items() if "acl" in r}


def fingerprint(paths: list[str]) -> str:
    h = hashlib.sha256()
    for p in paths:
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    return h.hexdigest()[:16]
