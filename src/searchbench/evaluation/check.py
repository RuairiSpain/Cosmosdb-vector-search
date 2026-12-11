"""Engine parity check (week 2 exit criterion: both engines hold identical chunk counts) and index
size statistics used by the cost model."""
from __future__ import annotations

from ..config import Settings
from ..http import call
from ..sinks.search_sink import SEARCH_SCOPE


def check(settings: Settings, records: dict[str, dict]) -> dict:
    from ..sinks.cosmos_sink import CosmosSink
    from ..sinks.search_sink import SearchSink
    expected = sum(r.get("chunks", 0) or 0 for r in records.values()
                   if r.get("status") in ("indexed", "acl_updated", "unchanged") or r.get("stale_in_index"))
    cosmos = CosmosSink(settings).counts()
    search_sink = SearchSink(settings)
    search = search_sink.counts()
    stats = {}
    for name in search_sink.indexes:
        s = call("GET", f"{search_sink.base}/indexes('{name}')/search.stats", SEARCH_SCOPE, params=search_sink.params)
        stats[name] = {"storage_gb": round(s.get("storageSize", 0) / 1e9, 3),
                       "vector_gb": round(s.get("vectorIndexSize", 0) / 1e9, 3)}
    counts = {**{f"cosmos:{k}": v for k, v in cosmos.items()}, **{f"search:{k}": v for k, v in search.items()}}
    return {"manifest_chunks": expected, "counts": counts,
            "identical": len(set(counts.values())) == 1 and expected in counts.values(),
            "search_index_stats": stats}
