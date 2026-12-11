"""Monthly cost model for H6 (test plan section 10).

Unit prices are NOT built in: copy eval-data/prices.template.json, fill it from the Azure pricing
calculator / your agreement for the benchmark region, and pass it with --prices. Measured inputs:
  * RU per query      from summary.json (Cosmos DB configs) or a loadtest result
  * Cosmos write RU   from the ingestion stats (cosmos_write_ru), amortised over 12 months
  * index sizes       from `searchbench check` (AI Search storage / vector index size)
Shared costs (embeddings, extraction compute, storage for runs) are identical for both engines and
are reported once, outside the comparison.
"""
from __future__ import annotations

import math


def _need(d: dict, key: str, where: str):
    v = d.get(key)
    if v is None:
        raise ValueError(f"prices file: {where}.{key} is required")
    return v


def cosmos_month(p: dict, *, ru_per_query: float, queries_month: int, peak_qps: float,
                 write_ru_total: float, storage_gb: float) -> dict:
    c = p["cosmos"]
    hours = p.get("hours_per_month", 730)
    query_ru = ru_per_query * queries_month
    ingest_ru_month = write_ru_total / p.get("amortise_months", 12)
    storage = storage_gb * _need(c, "storage_gb_month", "cosmos")
    out = {"query_ru_month": query_ru, "ingest_ru_month_amortised": ingest_ru_month, "storage": storage}
    if c.get("serverless_per_million_ru") is not None:
        out["serverless"] = (query_ru + ingest_ru_month) / 1e6 * c["serverless_per_million_ru"] + storage
    if c.get("autoscale_per_100rus_hour") is not None:
        need = ru_per_query * peak_qps                        # RU/s at peak
        # Smallest autoscale maximum that covers the peak (the service minimum is 1,000 RU/s).
        max_rus = max(c.get("autoscale_min_max_rus", 1000), math.ceil(need / 100) * 100)
        # Autoscale bills the highest RU/s reached each hour, never below 10% of the maximum.
        # Conservative: every hour is billed as a peak hour.
        billed = max(0.1 * max_rus, need)
        out["autoscale_max_rus"] = max_rus
        out["autoscale"] = hours * billed / 100 * c["autoscale_per_100rus_hour"] \
            + ingest_ru_month / 1e6 * c.get("serverless_per_million_ru", 0) + storage
    options = {k: out[k] for k in ("serverless", "autoscale") if k in out}
    if not options:
        raise ValueError("prices file: give cosmos.serverless_per_million_ru and/or cosmos.autoscale_per_100rus_hour")
    out["chosen"] = min(options, key=options.get)
    out["total_month"] = options[out["chosen"]]
    return out


def search_month(p: dict, *, sku: str, replicas: int, storage_gb: float, vector_gb: float,
                 semantic_queries_month: int) -> dict:
    s = p["search"]
    sku_p = _need(s.get("skus", {}), sku, "search.skus")
    part_storage = _need(sku_p, "partition_storage_gb", f"search.skus.{sku}")
    part_vector = _need(sku_p, "partition_vector_gb", f"search.skus.{sku}")
    partitions = max(1, math.ceil(storage_gb / part_storage), math.ceil(vector_gb / part_vector))
    units = replicas * partitions
    base = units * _need(sku_p, "per_unit_month", f"search.skus.{sku}")
    free = s.get("semantic_free_queries_month", 1000)
    semantic = max(0, semantic_queries_month - free) / 1000 * (s.get("semantic_per_1000") or 0)
    return {"sku": sku, "replicas": replicas, "partitions": partitions, "search_units": units,
            "units_cost": base, "semantic": semantic, "total_month": base + semantic}


def compare(p: dict, *, summary: dict, cosmos_cfg: str, search_cfg: str, cosmos_write_ru: float,
            cosmos_storage_gb: float, search_storage_gb: float, search_vector_gb: float,
            sku: str, replicas: int, peak_qps: float) -> dict:
    qm = p.get("queries_per_month", 60000)
    ru = summary[cosmos_cfg]["ru_per_query"] or 0.0
    sem_share = (summary[search_cfg]["semantic_calls"] / summary[search_cfg]["queries"]) if summary[search_cfg]["queries"] else 0
    cos = cosmos_month(p, ru_per_query=ru, queries_month=qm, peak_qps=peak_qps,
                       write_ru_total=cosmos_write_ru, storage_gb=cosmos_storage_gb)
    sea = search_month(p, sku=sku, replicas=replicas, storage_gb=search_storage_gb, vector_gb=search_vector_gb,
                       semantic_queries_month=int(qm * sem_share))
    out = {"currency": p.get("currency", "EUR"), "queries_per_month": qm, "cosmos_config": cosmos_cfg,
           "search_config": search_cfg, "cosmos": cos, "search": sea,
           "saving_share": 1 - cos["total_month"] / sea["total_month"] if sea["total_month"] else None}
    for name, cfg, total in (("cosmos", cosmos_cfg, cos["total_month"]), ("search", search_cfg, sea["total_month"])):
        nd, f1 = summary[cfg].get("nDCG@10"), summary[cfg].get("F1@10")
        out[name]["per_nDCG_point"] = total / (nd * 100) if nd else None
        out[name]["per_F1_point"] = total / (f1 * 100) if f1 else None
    return out
