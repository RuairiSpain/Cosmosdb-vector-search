"""Azure AI Search retrieval configurations A1-A5.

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
    "A1": {"variant": "hnsw", "keyword": True, "vector": False, "semantic": False},
    "A2": {"variant": "hnsw", "keyword": False, "vector": True, "semantic": False},
    "A3": {"variant": "hnsw", "keyword": True, "vector": True, "semantic": False},
    "A4": {"variant": "hnsw", "keyword": True, "vector": True, "semantic": True},
    "A5": {"variant": "bq", "keyword": True, "vector": True, "semantic": False},
}


def acl_filter(principals: list[str]) -> str:
    csv = ",".join(p.replace("'", "''") for p in principals)
    return (f"acl_allow/any(p: search.in(p, '{csv}', ',')) and "
            f"not acl_deny/any(p: search.in(p, '{csv}', ','))")


def build_body(cfg: dict, k: int, query_text: str, vector: list[float], principals: list[str] | None) -> dict:
    body: dict = {"top": k, "select": "id,doc_id", "count": False}
    if cfg["keyword"]:
        body.update({"search": query_text, "searchFields": "title,text", "queryType": "simple",
                     "searchMode": "any"})
    if cfg["vector"]:
        body["vectorQueries"] = [{"kind": "vector", "vector": vector, "fields": "vector",
                                  "k": 50 if cfg["semantic"] else k}]
        body["vectorFilterMode"] = "preFilter"
    if cfg["semantic"]:
        body.update({"queryType": "semantic", "semanticConfiguration": "sem"})
    if principals:
        body["filter"] = acl_filter(principals)
    return body


class SearchRetriever:
    def __init__(self, settings: Settings, config: str, acl_mode: str = "filter"):
        self.name = config if acl_mode == "filter" else f"{config}-native"
        self.cfg = CONFIGS[config]
        self.acl_mode = acl_mode
        self.url = (f"{settings.search_endpoint.rstrip('/')}/indexes('{settings.search_index_prefix}-"
                    f"{self.cfg['variant']}')/docs/search.post.search")
        self.params = {"api-version": settings.search_api_version}

    def search(self, query_text: str, vector: list[float], principals: list[str] | None, k: int,
               user_token: str | None = None) -> Result:
        headers = {}
        if self.acl_mode == "native":
            if not user_token:
                raise ValueError("native ACL mode needs the persona's Entra token")
            headers["x-ms-query-source-authorization"] = user_token
            principals = None
        body = build_body(self.cfg, k, query_text, vector, principals)
        t0 = time.perf_counter()
        res = call("POST", self.url, SEARCH_SCOPE, params=self.params, json=body, headers=headers)
        ms = (time.perf_counter() - t0) * 1000
        hits = [Hit(d["id"], d["doc_id"], d.get("@search.rerankerScore", d.get("@search.score")))
                for d in res.get("value", [])[:k]]
        return Result(hits=hits, latency_ms=ms, semantic_calls=1 if self.cfg["semantic"] else 0)
