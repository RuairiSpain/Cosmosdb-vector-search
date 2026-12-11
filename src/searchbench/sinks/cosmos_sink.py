"""Writes chunks to every configured Cosmos DB container (same data, different vector index).

All chunks of a document share the partition key (doc_id), so writes go in transactional batches:
fewer round trips, and a document is never half-replaced if a batch fails.
"""
from __future__ import annotations

import logging
import threading

from azure.cosmos import CosmosClient

from ..config import Settings
from ..identity import credential
from ..models import Acl, Chunk

log = logging.getLogger(__name__)
BATCH = 25   # stays well below the 100-operation / 2 MB transactional batch limits with 1024-d vectors


def chunk_item(c: Chunk) -> dict:
    return {
        "id": c.id, "doc_id": c.doc_id, "source": c.source, "title": c.title, "path": c.path,
        "url": c.url, "locator": c.locator, "ordinal": c.ordinal, "text": c.text,
        "text_norm": c.text_norm, "modified": c.modified,
        "acl_allow": sorted(c.acl.allow), "acl_deny": sorted(c.acl.deny), "vector": c.vector,
    }


class CosmosSink:
    name = "cosmos"

    def __init__(self, settings: Settings):
        self.client = CosmosClient(settings.cosmos_endpoint, credential=credential())
        db = self.client.get_database_client(settings.cosmos_database)
        self.containers = {name: db.get_container_client(name) for name in settings.cosmos_containers}
        self.request_charge = 0.0
        self._lock = threading.Lock()

    def _hook(self, headers, _result):
        with self._lock:
            self.request_charge += float(headers.get("x-ms-request-charge", 0) or 0)

    def _existing(self, container, doc_id: str) -> list[str]:
        return list(container.query_items(
            "SELECT VALUE c.id FROM c WHERE c.doc_id = @d", parameters=[{"name": "@d", "value": doc_id}],
            partition_key=doc_id, response_hook=self._hook))

    def _run(self, container, doc_id: str, ops: list) -> None:
        for i in range(0, len(ops), BATCH):
            container.execute_item_batch(ops[i:i + BATCH], partition_key=doc_id, response_hook=self._hook)

    def replace_document(self, doc_id: str, chunks: list[Chunk]) -> None:
        keep = {c.id for c in chunks}
        for container in self.containers.values():
            ops = [("upsert", (chunk_item(c),)) for c in chunks]
            ops += [("delete", (stale,)) for stale in self._existing(container, doc_id) if stale not in keep]
            self._run(container, doc_id, ops)

    def update_acl(self, doc_id: str, acl: Acl) -> int:
        """Permission-only change: patch the ACL arrays in place (no re-extraction or re-embedding)."""
        n = 0
        patch = [{"op": "set", "path": "/acl_allow", "value": sorted(acl.allow)},
                 {"op": "set", "path": "/acl_deny", "value": sorted(acl.deny)}]
        for container in self.containers.values():
            ids = self._existing(container, doc_id)
            self._run(container, doc_id, [("patch", (i, patch)) for i in ids])
            n = max(n, len(ids))
        return n

    def delete_document(self, doc_id: str) -> None:
        for container in self.containers.values():
            self._run(container, doc_id, [("delete", (i,)) for i in self._existing(container, doc_id)])

    def counts(self) -> dict[str, int]:
        return {name: next(iter(c.query_items("SELECT VALUE COUNT(1) FROM c", enable_cross_partition_query=True)))
                for name, c in self.containers.items()}
