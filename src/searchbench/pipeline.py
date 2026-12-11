"""Shared ingestion: one extraction, one chunking, one embedding pass -> both engines.

Modes
  full         enumerate everything, (re)index every supported file
  incremental  resume from the previous manifest (+ SharePoint delta links):
                 content unchanged + ACL unchanged -> skipped
                 content unchanged + ACL changed   -> ACL patched in both engines (no re-embedding)
                 content changed                   -> re-extracted, re-embedded, replaced
                 deleted at source                 -> deleted from both engines
  dry_run      read sources, ACLs and (unless acl_only) content; write nothing to the engines

The manifest written at the end is always COMPLETE (previous records merged with this run's changes),
because evaluation uses it as the permission oracle for leakage.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone

from .chunking import chunk_document
from .config import Settings
from .extract import LEGACY, SUPPORTED, extract
from .models import SourceDoc

log = logging.getLogger(__name__)
INDEXED = {"indexed", "acl_updated", "unchanged"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sampled(doc_id: str, rate: float) -> bool:
    return rate >= 1.0 or (int(doc_id[:8], 16) / 0xFFFFFFFF) < rate


def load_manifest_records(path: str) -> dict[str, dict]:
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {r["doc_id"]: r for r in (json.loads(line) for line in f if line.strip())}


def _make_source(settings: Settings, source: str, state: dict):
    if source == "sharepoint":
        from .sources.sharepoint import SharePointSource
        return SharePointSource(settings, state)
    if source == "azurefiles":
        from .sources.azurefiles import AzureFilesSource
        return AzureFilesSource(settings)
    raise ValueError(source)


def ingest(settings: Settings, source: str, *, sample_rate: float = 1.0, manifest_path: str,
           dry_run: bool = False, limit: int | None = None, incremental: bool = False,
           previous: dict[str, dict] | None = None, state: dict | None = None,
           acl_only: bool = False, sinks: list | None = None, src=None) -> Counter:
    """``previous``/``state`` come from the last run (see cli). ``sinks``/``src`` are injectable for tests."""
    previous = previous or {}
    state = state if state is not None else {}
    src = src or _make_source(settings, source, state)
    if sinks is None:
        sinks = []
        if not dry_run:
            from .sinks.cosmos_sink import CosmosSink
            from .sinks.search_sink import SearchSink
            search = SearchSink(settings)
            search.ensure_indexes()
            sinks = [CosmosSink(settings), search]

    stats: Counter = Counter()
    t_start = time.time()
    seen: set[str] = set()
    records: dict[str, dict] = dict(previous)
    lock = threading.Lock()

    def process(doc: SourceDoc) -> dict:
        prev = previous.get(doc.doc_id)
        if doc.deleted:
            if not dry_run:
                for sink in sinks:
                    sink.delete_document(doc.doc_id)
            return {"doc_id": doc.doc_id, "source": doc.source, "status": "deleted", "indexed_at": _now()}
        acl = doc.load_acl()
        record = {"doc_id": doc.doc_id, "source": doc.source, "path": doc.path, "url": doc.url,
                  "modified": doc.modified, "size": doc.size, "version": doc.version, "ref": doc.ref,
                  "acl": acl.to_dict(), "native_expressible": acl.native_expressible}
        if doc.extension in LEGACY:
            return {**record, "status": "skipped_legacy_format"}
        if acl_only:
            return {**record, "status": "acl_profiled"}
        same_content = (incremental and prev is not None and prev.get("status") in INDEXED
                        and prev.get("version") == doc.version and bool(doc.version))
        if same_content:
            keep = {k: prev[k] for k in ("chunks", "bytes", "text_chars", "indexed_at") if k in prev}
            from .models import Acl
            if Acl.from_dict(prev.get("acl", {})).same_grants(acl):
                return {**record, **keep, "status": "unchanged"}
            if not dry_run:
                for sink in sinks:
                    sink.update_acl(doc.doc_id, acl)
            return {**record, **keep, "status": "acl_updated", "indexed_at": _now(),
                    "acl_changed_from": prev.get("acl")}
        data = doc.fetch()
        title, blocks = extract(doc.extension, data)
        chunks = chunk_document(doc_id=doc.doc_id, source=doc.source, name=doc.name, path=doc.path,
                                url=doc.url, modified=doc.modified, title=title, blocks=blocks, acl=acl,
                                kind=doc.extension, max_tokens=settings.chunk_tokens,
                                overlap=settings.chunk_overlap)
        if not chunks:
            if not dry_run and prev and prev.get("chunks"):
                for sink in sinks:
                    sink.delete_document(doc.doc_id)
            return {**record, "status": "empty", "bytes": len(data)}
        status = "dry_run_ok" if dry_run else "indexed"
        if not dry_run:
            from .embed import embed
            vectors = embed([c.text for c in chunks], settings)
            for c, v in zip(chunks, vectors):
                c.vector = v
            for sink in sinks:
                sink.replace_document(doc.doc_id, chunks)
        return {**record, "status": status, "chunks": len(chunks), "bytes": len(data),
                "text_chars": sum(len(c.text) for c in chunks), "indexed_at": _now()}

    def collect(fut, doc: SourceDoc) -> None:
        try:
            rec = fut.result()
        except Exception as exc:  # keep going; failures are counted and listed
            log.exception("failed %s", doc.path or doc.doc_id)
            rec = {**(previous.get(doc.doc_id) or {}), "doc_id": doc.doc_id, "source": doc.source,
                   "path": doc.path, "status": "error", "error": str(exc)[:300]}
            if previous.get(doc.doc_id, {}).get("status") in INDEXED:
                # the engines still hold the previous version: keep its ACL in the oracle
                rec["stale_in_index"] = True
        with lock:
            stats[rec["status"]] += 1
            stats["chunks"] += rec.get("chunks", 0) if rec["status"] in ("indexed", "dry_run_ok") else 0
            stats["bytes"] += rec.get("bytes", 0) if rec["status"] in ("indexed", "dry_run_ok", "empty") else 0
            stats["text_chars"] += rec.get("text_chars", 0) if rec["status"] in ("indexed", "dry_run_ok") else 0
            for f in rec.get("acl", {}).get("flags", []):
                stats[f"acl_flag:{f}"] += 1
            if rec.get("acl") and not rec.get("native_expressible", True):
                stats["native_acl_inexpressible"] += 1
            if rec["status"] == "deleted":
                records.pop(rec["doc_id"], None)
            else:
                records[rec["doc_id"]] = rec

    max_inflight = settings.workers * 4    # bounded queue: enumeration never runs far ahead
    with ThreadPoolExecutor(max_workers=settings.workers) as pool:
        inflight: dict = {}
        n = 0
        for doc in src.documents(SUPPORTED | LEGACY, incremental=incremental):
            seen.add(doc.doc_id)
            if not doc.deleted and not _sampled(doc.doc_id, sample_rate):
                continue
            if limit and n >= limit:
                break
            n += 1
            inflight[pool.submit(process, doc)] = doc
            if len(inflight) >= max_inflight:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in done:
                    collect(fut, inflight.pop(fut))
        for fut in list(inflight):
            collect(fut, inflight.pop(fut))

    # A full walk that did not see a previously indexed file means it was deleted at source.
    if previous and getattr(src, "full_enumeration", True) and not limit and not acl_only:
        for doc_id, rec in list(previous.items()):
            if doc_id not in seen and rec.get("source") == source and _sampled(doc_id, sample_rate):
                if not dry_run:
                    for sink in sinks:
                        sink.delete_document(doc_id)
                records.pop(doc_id, None)
                stats["deleted"] += 1

    with open(manifest_path, "w", encoding="utf-8") as manifest:
        for rec in records.values():
            manifest.write(json.dumps(rec, ensure_ascii=False) + "\n")
    stats["manifest_records"] = len(records)
    stats["seconds"] = int(time.time() - t_start)
    for sink in sinks:
        if hasattr(sink, "request_charge"):
            stats["cosmos_write_ru"] = int(sink.request_charge)
    return stats
