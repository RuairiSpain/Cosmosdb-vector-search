"""Replays the query set at production rate (2,000 queries/day concentrated in business hours)."""
from __future__ import annotations

import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

from ..acl.resolver import user_principals
from ..config import Settings
from ..embed import embed
from ..retrievers.registry import make
from .data import load_jsonl, load_personas


def run(settings: Settings, *, config: str, queries_path: str, personas_path: str, per_day: int,
        business_hours: float, peak_factor: float, minutes: float, concurrency: int = 16) -> dict:
    queries = load_jsonl(queries_path)
    personas = load_personas(personas_path)
    principals = {n: sorted(user_principals(p["user_object_id"])) for n, p in personas.items()}
    vectors = embed([q["text"] for q in queries], settings)
    retriever = make(settings, config)
    qps = per_day / (business_hours * 3600) * peak_factor
    total = max(1, int(qps * minutes * 60))
    lat, ru, errors = [], [], 0
    rng = random.Random(11)

    def one(_):
        i = rng.randrange(len(queries))
        q = queries[i]
        return retriever.search(q["text"], vectors[i], principals[q["persona"]], 10)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = []
        start = time.time()
        for n in range(total):
            delay = start + n / qps - time.time()
            if delay > 0:
                time.sleep(delay)
            futures.append(pool.submit(one, n))
        for f in futures:
            try:
                r = f.result()
                lat.append(r.latency_ms)
                ru.append(r.request_units)
            except Exception:
                errors += 1
    lat.sort()
    return {"config": config, "target_qps": round(qps, 3), "requests": total, "errors": errors,
            "p50_ms": statistics.median(lat) if lat else None,
            "p95_ms": lat[int(0.95 * (len(lat) - 1))] if lat else None,
            "p99_ms": lat[int(0.99 * (len(lat) - 1))] if lat else None,
            "ru_per_query": statistics.mean(ru) if ru else 0,
            "ru_per_second_at_peak": (statistics.mean(ru) * qps) if ru else 0}
