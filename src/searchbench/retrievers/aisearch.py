"""Azure AI Search retrieval configurations.

A0  exact vector (exhaustive kNN on the HNSW index)   alternative ground truth for ANN overlap
A1  BM25, es.microsoft                                 A2 vector (HNSW)   A2bq vector (binary quantised)
A3  hybrid RRF (baseline)                              A4 hybrid + semantic ranker (50 into the ranker)
A5  hybrid on the binary-quantised index (cost variant)

ACL modes:
  * "filter" - security filter on acl_allow/acl_deny, identical semantics to Cosmos DB (primary arm)
  * "native" - native permission filtering using the persona's own Entra token
    (x-ms-query-source-authorization header); used for the secondary native-ACL arm.
"""
from __future__ import annotations

import time

from ..config import Settings
from ..http import call
from ..sinks.search_sink import SEARCH_SCOPE
from .base import Hit, Result

CONFIGS = {
    "A0": {"variant": "hnsw", "keyword": False, "vector": True, "semantic": False, "exhaustive": True},
    "A1": {"variant": "hnsw", "keyword": True, "vector": False, "semantic": False},
    "A2": {"variant": "hnsw", "keyword": False, "vector": True, "semantic": False},
    "A2bq": {"variant": "bq", "keyword": False, "vector": True, "semantic": False},
    "A3": {"variant": "hnsw", "keyword": True, "vector": True, "semantic": False},
    "A4": {"variant": "hnsw", "keyword": True, "vector": True, "semantic": True},
    "A5": {"variant": "bq", "keyword": True, "vector": True, "semantic": False},
}
EXACT = "A0"
VECTOR_ONLY = {n for n, c in CONFIGS.items() if c["vector"] and not c["keyword"] and not c.get("exhaustive")}
SEMANTIC_DEPTH = 50


def acl_filter(principals: list[str]) -> str:
    csv = ",".join(p.replace("'", "''") for p in principals)
    return (f"acl_allow/any(p: search.in(p, '{csv}', ',')) and "
            f"not acl_deny/any(p: search.in(p, '{csv}', ','))")


def build_body(cfg: dict, k: int, query_text: str, vector: list[float], principals: list[str] | None,
               search_fields: str = "text") -> dict:
    # The semantic ranker re-ranks the top 50 of the fused list, so A4 always retrieves 50.
    top = max(k, SEMANTIC_DEPTH) if cfg["semantic"] else k
    body: dict = {"top": top, "select": "id,doc_id", "count": False}
    if cfg["keyword"]:
        body.update({"search": query_text, "searchFields": search_fields, "queryType": "simple",
                     "searchMode": "any"})
    if cfg["vector"]:
        vq = {"kind": "vector", "vector": vector, "fields": "vector", "k": top}
        if cfg.get("exhaustive"):
            vq["exhaustive"] = True
        body["vectorQueries"] = [vq]
        body["vectorFilterMode"] = "preFilter"
    if cfg["semantic"]:
        body.update({"queryType": "semantic", "semanticConfiguration": "sem"})
    if principals:
        body["filter"] = acl_filter(principals)
    return body


class SearchRetriever:
    def __init__(self, settings: Settings, config: str, acl_mode: str = "filter", max_retries: int = 8):
        self.name = config if acl_mode == "filter" else f"{config}-native"
        self.cfg = CONFIGS[config]
        self.acl_mode = acl_mode
        self.search_fields = settings.search_fields
        self.max_retries = max_retries
        self.url = (f"{settings.search_endpoint.rstrip('/')}/indexes('{settings.search_index_prefix}-"
                    f"{self.cfg['variant']}')/docs/search.post.search")
        self.params = {"api-version": settings.search_api_version}

    def search(self, query_text: str, vector: list[float], principals: list[str] | None, k: int,
               user_token: str | None = None, **_ignored) -> Result:
        headers = {}
        if self.acl_mode == "native":
            if not user_token:
                raise ValueError("native ACL mode needs the persona's Entra token")
            headers["x-ms-query-source-authorization"] = user_token
            principals = None
        body = build_body(self.cfg, k, query_text, vector, principals, self.search_fields)
        t0 = time.perf_counter()
        res = call("POST", self.url, SEARCH_SCOPE, params=self.params, json=body, headers=headers,
                   max_retries=self.max_retries)
        ms = (time.perf_counter() - t0) * 1000
        hits = [Hit(d["id"], d["doc_id"], d.get("@search.rerankerScore", d.get("@search.score")))
                for d in res.get("value", [])[:k]]
        return Result(hits=hits, latency_ms=ms, semantic_calls=1 if self.cfg["semantic"] else 0)
