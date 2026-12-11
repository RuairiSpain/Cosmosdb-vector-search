"""Shared ingestion: one extraction, one chunking, one embedding pass -> both engines."""
from __future__ import annotations

import json
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from .chunking import chunk_document
from .config import Settings
from .embed import embed
from .extract import LEGACY, SUPPORTED, extract
from .models import SourceDoc

log = logging.getLogger(__name__)


def _sampled(doc_id: str, rate: float) -> bool:
    return rate >= 1.0 or (int(doc_id[:8], 16) / 0xFFFFFFFF) < rate


def ingest(settings: Settings, source: str, *, sample_rate: float = 1.0, manifest_path: str,
           dry_run: bool = False, limit: int | None = None) -> Counter:
    if source == "sharepoint":
        from .sources.sharepoint import SharePointSource
        src = SharePointSource(settings)
    elif source == "azurefiles":
        from .sources.azurefiles import AzureFilesSource
        src = AzureFilesSource(settings)
    else:
        raise ValueError(source)

    sinks = []
    if not dry_run:
        from .sinks.cosmos_sink import CosmosSink
        from .sinks.search_sink import SearchSink
        search = SearchSink(settings)
        search.ensure_indexes()
        sinks = [CosmosSink(settings), search]

    stats: Counter = Counter()
    t_start = time.time()

    def process(doc: SourceDoc) -> dict:
        acl = doc.acl_loader() if doc.acl_loader else doc.acl
        record = {"doc_id": doc.doc_id, "source": doc.source, "path": doc.path, "url": doc.url,
                  "modified": doc.modified, "size": doc.size, "acl": acl.to_dict()}
        if doc.extension in LEGACY:
            return {**record, "status": "skipped_legacy_format"}
        data = doc.fetch()
        title, blocks = extract(doc.extension, data)
        chunks = chunk_document(doc_id=doc.doc_id, source=doc.source, name=doc.name, path=doc.path,
                                url=doc.url, modified=doc.modified, title=title, blocks=blocks, acl=acl,
                                kind=doc.extension, max_tokens=settings.chunk_tokens,
                                overlap=settings.chunk_overlap)
        if not chunks:
            return {**record, "status": "empty"}
        if not dry_run:
            vectors = embed([c.text for c in chunks], settings)
            for c, v in zip(chunks, vectors):
                c.vector = v
            for sink in sinks:
                sink.replace_document(doc.doc_id, chunks)
        return {**record, "status": "indexed", "chunks": len(chunks), "bytes": len(data),
                "text_chars": sum(len(c.text) for c in chunks)}

    with open(manifest_path, "w", encoding="utf-8") as manifest, \
            ThreadPoolExecutor(max_workers=settings.workers) as pool:
        futures = {}
        for n, doc in enumerate(src.documents(SUPPORTED | LEGACY)):
            if limit and n >= limit:
                break
            if not _sampled(doc.doc_id, sample_rate):
                continue
            futures[pool.submit(process, doc)] = doc
        for fut in as_completed(futures):
            doc = futures[fut]
            try:
                rec = fut.result()
            except Exception as exc:  # keep going; failures are counted and listed
                log.exception("failed %s", doc.path)
                rec = {"doc_id": doc.doc_id, "source": doc.source, "path": doc.path, "status": "error",
                       "error": str(exc)[:300]}
            stats[rec["status"]] += 1
            stats["chunks"] += rec.get("chunks", 0)
            stats["bytes"] += rec.get("bytes", 0)
            stats["text_chars"] += rec.get("text_chars", 0)
            for f in rec.get("acl", {}).get("flags", []):
                stats[f"acl_flag:{f}"] += 1
            manifest.write(json.dumps(rec, ensure_ascii=False) + "\n")
    stats["seconds"] = int(time.time() - t_start)
    for sink in sinks:
        if hasattr(sink, "request_charge"):
            stats["cosmos_write_ru"] = int(sink.request_charge)
    return stats
