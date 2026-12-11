"""Cosmos DB retrieval configurations C0-C5 with permission trimming in the WHERE clause.

ARRAY_CONTAINS_ANY does not use the index, so the ACL predicate is written as EXISTS ... IN,
which can. The RU cost of that predicate is itself a test item (see test plan, T-SEC-4).
"""
from __future__ import annotations

import time

from azure.cosmos import CosmosClient

from ..config import Settings
from ..identity import credential
from ..textnorm import query_terms
from .base import Hit, Result

CONFIGS = {
    "C0": {"container": "chunks_diskann", "mode": "exact"},
    "C1": {"container": "chunks_diskann", "mode": "fulltext", "field": "text", "norm": False},
    "C1b": {"container": "chunks_diskann", "mode": "fulltext", "field": "text_norm", "norm": True},
    "C2": {"container": "chunks_diskann", "mode": "vector"},
    "C3": {"container": "chunks_diskann", "mode": "hybrid", "field": "text_norm", "norm": True},
    "C3w": {"container": "chunks_diskann", "mode": "hybrid", "field": "text_norm", "norm": True, "weights": [2, 1]},
    "C5": {"container": "chunks_qflat", "mode": "hybrid", "field": "text_norm", "norm": True},
}


def acl_clause(principals: list[str], params: list[dict]) -> str:
    names = []
    for i, p in enumerate(principals):
        names.append(f"@p{i}")
        params.append({"name": f"@p{i}", "value": p})
    in_list = ", ".join(names)
    return (f"EXISTS(SELECT VALUE a FROM a IN c.acl_allow WHERE a IN ({in_list})) AND "
            f"NOT EXISTS(SELECT VALUE d FROM d IN c.acl_deny WHERE d IN ({in_list}))")


def build_query(cfg: dict, k: int, query_text: str, vector: list[float],
                principals: list[str] | None) -> tuple[str, list[dict]]:
    params: list[dict] = [{"name": "@k", "value": k}, {"name": "@qv", "value": vector}]
    where = f"WHERE {acl_clause(principals, params)}" if principals else ""
    mode = cfg["mode"]
    if mode in ("fulltext", "hybrid"):
        terms = query_terms(query_text, normalised=cfg["norm"]) or ["*"]
        tnames = []
        for i, t in enumerate(terms):
            tnames.append(f"@t{i}")
            params.append({"name": f"@t{i}", "value": t})
        fts = f"FullTextScore(c.{cfg['field']}, {', '.join(tnames)})"
    select = "SELECT TOP @k c.id, c.doc_id FROM c"
    if mode == "exact":
        q = f"SELECT TOP @k c.id, c.doc_id, VectorDistance(c.vector, @qv, true) AS s FROM c {where} " \
            f"ORDER BY VectorDistance(c.vector, @qv, true)"
    elif mode == "vector":
        q = f"SELECT TOP @k c.id, c.doc_id, VectorDistance(c.vector, @qv) AS s FROM c {where} " \
            f"ORDER BY VectorDistance(c.vector, @qv)"
    elif mode == "fulltext":
        params = [p for p in params if p["name"] != "@qv"]
        q = f"{select} {where} ORDER BY RANK {fts}"
    elif mode == "hybrid":
        weights = f", [{', '.join(map(str, cfg['weights']))}]" if cfg.get("weights") else ""
        q = f"{select} {where} ORDER BY RANK RRF(VectorDistance(c.vector, @qv), {fts}{weights})"
    else:
        raise ValueError(mode)
    return q, params


class CosmosRetriever:
    def __init__(self, settings: Settings, config: str):
        self.name = config
        self.cfg = CONFIGS[config]
        client = CosmosClient(settings.cosmos_endpoint, credential=credential())
        self.container = client.get_database_client(settings.cosmos_database) \
            .get_container_client(self.cfg["container"])

    def search(self, query_text: str, vector: list[float], principals: list[str] | None, k: int) -> Result:
        q, params = build_query(self.cfg, k, query_text, vector, principals)
        charge = [0.0]

        def hook(headers, _):
            charge[0] += float(headers.get("x-ms-request-charge", 0) or 0)

        t0 = time.perf_counter()
        rows = list(self.container.query_items(q, parameters=params, enable_cross_partition_query=True,
                                               max_item_count=k, response_hook=hook))
        ms = (time.perf_counter() - t0) * 1000
        hits = [Hit(r["id"], r["doc_id"], r.get("s")) for r in rows[:k]]
        return Result(hits=hits, latency_ms=ms, request_units=charge[0])
