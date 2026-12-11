"""Replays the query set at production rate (2,000 queries/day concentrated in business hours) or at
an explicit --qps for stress tests.

Open-loop schedule: request n starts at t0 + n/qps. Two latencies are reported:
  service_*  time inside the retriever call (what H7 compares; excludes query embedding)
  e2e_*      from the scheduled start, so time spent queued behind slow requests is included
             (avoids "coordinated omission" hiding saturation)
AI Search requests are sent without client retries so throttling (HTTP 429/503) is counted instead of
being hidden inside back-off sleeps. The Cosmos DB SDK retries 429s internally; its retry count is not
visible here, so watch the RU/s figure against the provisioned throughput.
"""
from __future__ import annotations

import random
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..config import Settings
from ..http import HttpError
from ..retrievers.registry import make
from . import metrics as M
from .data import load_jsonl, load_personas


def run(settings: Settings, *, config: str, queries_path: str, personas_path: str, per_day: int,
        business_hours: float, peak_factor: float, minutes: float, concurrency: int = 32,
        qps: float | None = None, k: int = 10, principals_of=None, embed_fn=None, retriever=None) -> dict:
    if principals_of is None:
        from ..acl.resolver import user_principals as principals_of
    if embed_fn is None:
        from ..embed import embed as embed_fn
    queries = load_jsonl(queries_path)
    personas = load_personas(personas_path)
    principals = {n: sorted(principals_of(p["user_object_id"])) for n, p in personas.items()}
    vectors = embed_fn([q["text"] for q in queries], settings)
    retriever = retriever or make(settings, config, max_retries=0)
    rate = qps or per_day / (business_hours * 3600) * peak_factor
    total = max(1, int(rate * minutes * 60))
    rng = random.Random(11)
    order = [rng.randrange(len(queries)) for _ in range(total)]   # deterministic query mix
    service, e2e, ru = [], [], []
    errors, throttled = 0, 0
    lock = threading.Lock()

    def one(i: int, scheduled: float):
        nonlocal errors, throttled
        q = queries[i]
        try:
            r = retriever.search(q["text"], vectors[i], principals[q["persona"]], k)
        except HttpError as exc:
            with lock:
                errors += 1
                throttled += exc.status in (429, 503)
            return
        except Exception:
            with lock:
                errors += 1
            return
        done = time.perf_counter()
        with lock:
            service.append(r.latency_ms)
            e2e.append((done - scheduled) * 1000)
            ru.append(r.request_units)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        start = time.perf_counter()
        for n, i in enumerate(order):
            scheduled = start + n / rate
            delay = scheduled - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one, i, scheduled)
    elapsed = time.perf_counter() - start
    return {"config": config, "target_qps": round(rate, 3), "achieved_qps": round(total / elapsed, 3),
            "requests": total, "errors": errors, "throttled": throttled,
            "p50_ms": M.percentile(service, 50), "p95_ms": M.percentile(service, 95),
            "p99_ms": M.percentile(service, 99),
            "e2e_p95_ms": M.percentile(e2e, 95), "e2e_p99_ms": M.percentile(e2e, 99),
            "ru_per_query": statistics.mean(ru) if ru else 0,
            "ru_per_second_at_peak": (statistics.mean(ru) * rate) if ru else 0}
