"""Writes chunks to every configured Cosmos DB container (same data, different vector index)."""
from __future__ import annotations

import logging
import threading

from azure.cosmos import CosmosClient

from ..config import Settings
from ..identity import credential
from ..models import Chunk

log = logging.getLogger(__name__)


def chunk_item(c: Chunk) -> dict:
    return {
        "id": c.id, "doc_id": c.doc_id, "source": c.source, "title": c.title, "path": c.path,
        "url": c.url, "locator": c.locator, "ordinal": c.ordinal, "text": c.text,
        "text_norm": c.text_norm, "modified": c.modified,
        "acl_allow": sorted(c.acl.allow), "acl_deny": sorted(c.acl.deny), "vector": c.vector,
    }


class CosmosSink:
    def __init__(self, settings: Settings):
        self.client = CosmosClient(settings.cosmos_endpoint, credential=credential())
        db = self.client.get_database_client(settings.cosmos_database)
        self.containers = {name: db.get_container_client(name) for name in settings.cosmos_containers}
        self.request_charge = 0.0
        self._lock = threading.Lock()

    def _hook(self, headers, _result):
        with self._lock:
            self.request_charge += float(headers.get("x-ms-request-charge", 0) or 0)

    def replace_document(self, doc_id: str, chunks: list[Chunk]) -> None:
        keep = {c.id for c in chunks}
        for container in self.containers.values():
            existing = container.query_items(
                "SELECT VALUE c.id FROM c WHERE c.doc_id = @d", parameters=[{"name": "@d", "value": doc_id}],
                partition_key=doc_id, response_hook=self._hook)
            for stale in [i for i in existing if i not in keep]:
                container.delete_item(stale, partition_key=doc_id, response_hook=self._hook)
            for c in chunks:
                container.upsert_item(chunk_item(c), response_hook=self._hook)
