"""Loading queries, personas, relevance judgments (qrels) and the ingestion ACL manifest."""
from __future__ import annotations

import csv
import json
from collections import defaultdict

from ..models import Acl


def load_jsonl(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_personas(path: str) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return {p["name"]: p for p in json.load(f)}


def load_qrels(path: str) -> dict[str, dict[str, int]]:
    """TSV: qid <tab> item_id <tab> grade. item_id is a chunk id, or 'doc:<doc_id>' for doc-level labels."""
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    with open(path, encoding="utf-8") as f:
        for row in csv.reader(f, delimiter="\t"):
            if not row or row[0].startswith("#"):
                continue
            qrels[row[0]][row[1]] = int(row[2])
    return qrels


def load_manifest(paths: list[str]) -> dict[str, Acl]:
    acls: dict[str, Acl] = {}
    for p in paths:
        for rec in load_jsonl(p):
            if "acl" in rec:
                acls[rec["doc_id"]] = Acl.from_dict(rec["acl"])
    return acls
