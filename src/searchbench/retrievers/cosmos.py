"""Cosmos DB retrieval configurations with permission trimming in the WHERE clause.

ARRAY_CONTAINS_ANY does not use the index, so the ACL predicate is written as EXISTS ... IN,
which can. The RU cost of that predicate is itself a test item (see test plan, T-SEC-4).

C0  exact vector (brute force)            ground truth for ANN overlap
C1  FullTextScore on raw text (es-ES)     C1b on the normalised field
C2  vector, DiskANN                       C2q vector, quantizedFlat (ANN quality of the C5 index)
C3  hybrid RRF                            C3w weighted RRF [2, 1]
C4  C3 + Cosmos DB semantic re-ranker (preview; needs Entra auth and a supported region)
C5  hybrid on quantizedFlat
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
    "C2q": {"container": "chunks_qflat", "mode": "vector"},
    "C3": {"container": "chunks_diskann", "mode": "hybrid", "field": "text_norm", "norm": True},
    "C3w": {"container": "chunks_diskann", "mode": "hybrid", "field": "text_norm", "norm": True, "weights": [2, 1]},
    "C4": {"container": "chunks_diskann", "mode": "hybrid", "field": "text_norm", "norm": True,
           "rerank": True, "rerank_depth": 50},
    "C5": {"container": "chunks_qflat", "mode": "hybrid", "field": "text_norm", "norm": True},
}
EXACT = "C0"
VECTOR_ONLY = {n for n, c in CONFIGS.items() if c["mode"] == "vector"}


def acl_clause(principals: list[str], params: list[dict]) -> str:
    names = []
    for i, p in enumerate(principals):
        names.append(f"@p{i}")
        params.append({"name": f"@p{i}", "value": p})
    in_list = ", ".join(names)
    return (f"EXISTS(SELECT VALUE a FROM a IN c.acl_allow WHERE a IN ({in_list})) AND "
            f"NOT EXISTS(SELECT VALUE d FROM d IN c.acl_deny WHERE d IN ({in_list}))")


def build_query(cfg: dict, k: int, query_text: str, vector: list[float],
                principals: list[str] | None) -> tuple[str, list[dict]] | None:
    """Returns None when the query cannot be expressed (full-text mode with no usable terms)."""
    params: list[dict] = [{"name": "@k", "value": k}, {"name": "@qv", "value": vector}]
    where = f"WHERE {acl_clause(principals, params)}" if principals else ""
    mode = cfg["mode"]
    extra = ", c.text" if cfg.get("rerank") else ""
    fts = None
    if mode in ("fulltext", "hybrid"):
        terms = query_terms(query_text, normalised=cfg["norm"])
        if terms:
            tnames = []
            for i, t in enumerate(terms):
                tnames.append(f"@t{i}")
                params.append({"name": f"@t{i}", "value": t})
            fts = f"FullTextScore(c.{cfg['field']}, {', '.join(tnames)})"
        elif mode == "fulltext":
            return None          # only stopwords/punctuation: a keyword engine returns nothing
        else:
            mode = "vector"      # hybrid degrades to its vector leg
    select = f"SELECT TOP @k c.id, c.doc_id{extra} FROM c"
    if mode == "exact":
        q = f"SELECT TOP @k c.id, c.doc_id, VectorDistance(c.vector, @qv, true) AS s FROM c {where} " \
            f"ORDER BY VectorDistance(c.vector, @qv, true)"
    elif mode == "vector":
        q = f"SELECT TOP @k c.id, c.doc_id{extra}, VectorDistance(c.vector, @qv) AS s FROM c {where} " \
            f"ORDER BY VectorDistance(c.vector, @qv)"
    elif mode == "fulltext":
        params = [p for p in params if p["name"] != "@qv"]
        q = f"{select} {where} ORDER BY RANK {fts}"
    elif mode == "hybrid":
        weights = f", [{', '.join(map(str, cfg['weights']))}]" if cfg.get("weights") else ""
        q = f"{select} {where} ORDER BY RANK RRF(VectorDistance(c.vector, @qv), {fts}{weights})"
    else:
        raise ValueError(mode)
    return " ".join(q.split()), params


class CosmosRetriever:
    def __init__(self, settings: Settings, config: str):
        self.name = config
        self.cfg = CONFIGS[config]
        client = CosmosClient(settings.cosmos_endpoint, credential=credential())
        self.container = client.get_database_client(settings.cosmos_database) \
            .get_container_client(self.cfg["container"])

    def search(self, query_text: str, vector: list[float], principals: list[str] | None, k: int,
               **_ignored) -> Result:
        depth = max(k, self.cfg.get("rerank_depth", k)) if self.cfg.get("rerank") else k
        built = build_query(self.cfg, depth, query_text, vector, principals)
        if built is None:
            return Result(hits=[], latency_ms=0.0, extra={"empty_query": True})
        q, params = built
        charge = [0.0]

        def hook(headers, _):
            charge[0] += float(headers.get("x-ms-request-charge", 0) or 0)

        t0 = time.perf_counter()
        rows = list(self.container.query_items(q, parameters=params, enable_cross_partition_query=True,
                                               max_item_count=depth, response_hook=hook))
        reranks = 0
        if self.cfg.get("rerank") and rows:
            rows = self._rerank(query_text, rows, k)
            reranks = 1
        ms = (time.perf_counter() - t0) * 1000
        hits = [Hit(r["id"], r["doc_id"], r.get("s")) for r in rows[:k]]
        return Result(hits=hits, latency_ms=ms, request_units=charge[0], semantic_calls=reranks)

    def _rerank(self, query_text: str, rows: list[dict], k: int) -> list[dict]:
        rerank = getattr(self.container, "semantic_rerank", None)
        if rerank is None:
            raise RuntimeError("C4 needs an azure-cosmos version with Container.semantic_rerank (preview)")
        res = rerank(context=query_text, documents=[r.get("text", "") for r in rows],
                     options={"return_documents": False, "top_k": k, "sort": True})
        out = []
        for item in res.get("Scores") or res.get("scores") or res.get("results") or []:
            idx = item.get("index")
            if idx is not None and 0 <= idx < len(rows):
                out.append({**rows[idx], "s": item.get("relevance_score", item.get("score"))})
        if not out:   # preview API: fail loudly rather than score C4 as "no results"
            raise RuntimeError(f"unexpected semantic_rerank response shape: keys={list(res)}")
        return out
