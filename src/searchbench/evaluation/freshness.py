"""Permission-freshness probe (T-SEC-6, hypothesis H8).

Procedure: change a permission at the source (remove a group from a folder, add a DENY ACE on a
share), note the time, let the scheduled incremental ingestion run, and start this probe. It asks
each engine directly whether the document is visible to the persona -- a lookup by doc_id with the
same permission predicate the retrievers use, so ranking cannot hide the result -- until the answer
matches the expectation, and reports minutes since the change.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from ..config import Settings
from ..http import call
from ..retrievers import aisearch, cosmos, registry
from ..sinks.search_sink import SEARCH_SCOPE


def _visible_cosmos(settings: Settings, container: str, doc_id: str, principals: list[str]) -> bool:
    from azure.cosmos import CosmosClient
    from ..identity import credential
    c = CosmosClient(settings.cosmos_endpoint, credential=credential()) \
        .get_database_client(settings.cosmos_database).get_container_client(container)
    params = [{"name": "@d", "value": doc_id}]
    q = f"SELECT TOP 1 c.id FROM c WHERE c.doc_id = @d AND {cosmos.acl_clause(principals, params)}"
    return bool(list(c.query_items(q, parameters=params, partition_key=doc_id)))


def _visible_search(settings: Settings, variant: str, doc_id: str, principals: list[str]) -> bool:
    url = f"{settings.search_endpoint.rstrip('/')}/indexes('{settings.search_index_prefix}-{variant}')/docs/search.post.search"
    body = {"search": "*", "top": 1, "select": "id",
            "filter": f"doc_id eq '{doc_id}' and {aisearch.acl_filter(principals)}"}
    res = call("POST", url, SEARCH_SCOPE, params={"api-version": settings.search_api_version}, json=body)
    return bool(res.get("value"))


def probe(settings: Settings, *, doc_id: str, principals: list[str], expect: str, changed_at: str,
          configs: list[str], interval_s: int = 60, timeout_min: float = 180) -> dict:
    want_visible = expect == "visible"
    t_change = datetime.fromisoformat(changed_at.replace("Z", "+00:00"))
    results: dict[str, dict] = {}
    deadline = time.time() + timeout_min * 60
    while time.time() < deadline and len(results) < len(configs):
        for cfg in configs:
            if cfg in results:
                continue
            base = registry.base_name(cfg)
            if base in cosmos.CONFIGS:
                vis = _visible_cosmos(settings, cosmos.CONFIGS[base]["container"], doc_id, principals)
            else:
                vis = _visible_search(settings, aisearch.CONFIGS[base]["variant"], doc_id, principals)
            if vis == want_visible:
                now = datetime.now(timezone.utc)
                results[cfg] = {"observed_at": now.isoformat(timespec="seconds"),
                                "minutes": round((now - t_change).total_seconds() / 60, 1)}
        if len(results) < len(configs):
            time.sleep(interval_s)
    for cfg in configs:
        results.setdefault(cfg, {"observed_at": None, "minutes": None, "timed_out": True})
    return {"doc_id": doc_id, "expect": expect, "changed_at": changed_at, "results": results}
