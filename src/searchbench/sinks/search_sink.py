"""Creates Azure AI Search indexes (one per vector-compression variant) and pushes chunks.

ACLs are pushed two ways on every document so both query modes can be tested on one index:
  * acl_allow / acl_deny  - string fields for security filters (same semantics as Cosmos DB)
  * user_ids / group_ids  - native permission-filter fields (push ACL ingestion, GA in 2026-10-01)
"""
from __future__ import annotations

import logging

from ..config import ORG_ALL, Settings
from ..http import call
from ..models import Chunk

log = logging.getLogger(__name__)
SEARCH_SCOPE = "https://search.azure.com/.default"
ANALYZER = "es.microsoft"


def _compression(variant: str) -> list[dict]:
    rescoring = {"enableRescoring": True, "defaultOversampling": 4,
                 "rescoreStorageMethod": "preserveOriginals"}
    if variant == "sq":
        return [{"name": "sq", "kind": "scalarQuantization",
                 "scalarQuantizationParameters": {"quantizedDataType": "int8"}, "rescoringOptions": rescoring}]
    if variant == "bq":
        return [{"name": "bq", "kind": "binaryQuantization", "rescoringOptions": rescoring}]
    return []


def index_definition(name: str, variant: str, dims: int, native_acl: bool) -> dict:
    fields = [
        {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
        {"name": "doc_id", "type": "Edm.String", "filterable": True},
        {"name": "source", "type": "Edm.String", "filterable": True, "facetable": True},
        {"name": "title", "type": "Edm.String", "searchable": True, "analyzer": ANALYZER},
        {"name": "locator", "type": "Edm.String"},
        {"name": "path", "type": "Edm.String", "filterable": True},
        {"name": "url", "type": "Edm.String"},
        {"name": "text", "type": "Edm.String", "searchable": True, "analyzer": ANALYZER},
        {"name": "modified", "type": "Edm.String", "filterable": True, "sortable": True},
        {"name": "acl_allow", "type": "Collection(Edm.String)", "filterable": True, "retrievable": False},
        {"name": "acl_deny", "type": "Collection(Edm.String)", "filterable": True, "retrievable": False},
        {"name": "vector", "type": "Collection(Edm.Single)", "searchable": True, "retrievable": False,
         "stored": False, "dimensions": dims, "vectorSearchProfile": "profile"},
    ]
    index: dict = {
        "name": name,
        "fields": fields,
        "similarity": {"@odata.type": "#Microsoft.Azure.Search.BM25Similarity"},
        "vectorSearch": {
            "algorithms": [
                {"name": "hnsw", "kind": "hnsw",
                 "hnswParameters": {"m": 4, "efConstruction": 400, "efSearch": 500, "metric": "cosine"}},
                {"name": "eknn", "kind": "exhaustiveKnn", "exhaustiveKnnParameters": {"metric": "cosine"}},
            ],
            "compressions": _compression(variant),
            "profiles": [{"name": "profile", "algorithm": "hnsw",
                          **({"compression": _compression(variant)[0]["name"]} if _compression(variant) else {})}],
        },
        "semantic": {
            "defaultConfiguration": "sem",
            "configurations": [{"name": "sem", "prioritizedFields": {
                "titleField": {"fieldName": "title"},
                "prioritizedContentFields": [{"fieldName": "text"}]}}],
        },
    }
    if native_acl:
        fields += [
            {"name": "user_ids", "type": "Collection(Edm.String)", "filterable": True, "retrievable": False,
             "permissionFilter": "userIds"},
            {"name": "group_ids", "type": "Collection(Edm.String)", "filterable": True, "retrievable": False,
             "permissionFilter": "groupIds"},
        ]
        index["permissionFilterOption"] = "enabled"
    return index


def native_acl_fields(c: Chunk) -> dict:
    """Native permission filters are allow-only. Deny entries and org-wide grants cannot be expressed,
    so such documents get an empty allow list in native mode (fail closed) and are flagged."""
    expressible = not c.acl.deny and ORG_ALL not in c.acl.allow
    users = [p[2:] for p in c.acl.allow if p.startswith("u:")] if expressible else []
    groups = [p[2:] for p in c.acl.allow if p.startswith("g:")] if expressible else []
    return {"user_ids": users, "group_ids": groups}


class SearchSink:
    def __init__(self, settings: Settings):
        self.s = settings
        self.base = settings.search_endpoint.rstrip("/")
        self.params = {"api-version": settings.search_api_version}
        self.indexes = [f"{settings.search_index_prefix}-{v}" for v in settings.search_variants]

    def ensure_indexes(self) -> None:
        for variant, name in zip(self.s.search_variants, self.indexes):
            body = index_definition(name, variant, self.s.vector_dimensions, self.s.search_native_acl)
            call("PUT", f"{self.base}/indexes('{name}')", SEARCH_SCOPE, params=self.params, json=body,
                 headers={"Prefer": "return=minimal"})
            log.info("index ready: %s", name)

    def replace_document(self, doc_id: str, chunks: list[Chunk]) -> None:
        keep = {c.id for c in chunks}
        for name in self.indexes:
            found = call("POST", f"{self.base}/indexes('{name}')/docs/search.post.search", SEARCH_SCOPE,
                         params=self.params,
                         json={"search": "*", "filter": f"doc_id eq '{doc_id}'", "select": "id", "top": 1000})
            actions = [{"@search.action": "delete", "id": d["id"]}
                       for d in found.get("value", []) if d["id"] not in keep]
            for c in chunks:
                doc = {"@search.action": "mergeOrUpload", "id": c.id, "doc_id": c.doc_id, "source": c.source,
                       "title": c.title, "locator": c.locator, "path": c.path, "url": c.url, "text": c.text,
                       "modified": c.modified, "acl_allow": sorted(c.acl.allow), "acl_deny": sorted(c.acl.deny),
                       "vector": c.vector}
                if self.s.search_native_acl:
                    doc.update(native_acl_fields(c))
                actions.append(doc)
            for i in range(0, len(actions), 200):
                res = call("POST", f"{self.base}/indexes('{name}')/docs/search.index", SEARCH_SCOPE,
                           params=self.params, json={"value": actions[i:i + 200]})
                failed = [r for r in res.get("value", []) if not r.get("status")]
                if failed:
                    raise RuntimeError(f"{len(failed)} documents failed in {name}: {failed[:3]}")
