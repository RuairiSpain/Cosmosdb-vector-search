"""IR metrics on ranked lists with graded relevance (0-3). Relevant = grade >= threshold."""
from __future__ import annotations

import math
import random


def dedupe(seq: list[str]) -> list[str]:
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def precision_at(ranked: list[str], relevant: set[str], k: int) -> float:
    top = ranked[:k]
    return sum(1 for x in top if x in relevant) / k if k else 0.0


def recall_at(ranked: list[str], relevant: set[str], k: int) -> float | None:
    if not relevant:
        return None   # undefined: excluded from the mean, reported separately
    return sum(1 for x in ranked[:k] if x in relevant) / len(relevant)


def f1_at(ranked: list[str], relevant: set[str], k: int) -> float | None:
    r = recall_at(ranked, relevant, k)
    if r is None:
        return None
    p = precision_at(ranked, relevant, k)
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def ndcg_at(ranked: list[str], grades: dict[str, int], k: int) -> float | None:
    ideal = sorted(grades.values(), reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal) if g > 0)
    if idcg == 0:
        return None
    dcg = sum((2 ** grades.get(x, 0) - 1) / math.log2(i + 2) for i, x in enumerate(ranked[:k]))
    return dcg / idcg


def mrr(ranked: list[str], relevant: set[str]) -> float | None:
    if not relevant:
        return None
    for i, x in enumerate(ranked, start=1):
        if x in relevant:
            return 1.0 / i
    return 0.0


def overlap_at(a: list[str], b: list[str], k: int) -> float:
    """ANN recall proxy: share of the exact top-k that the approximate index also returned."""
    exact = set(b[:k])
    return len(exact & set(a[:k])) / len(exact) if exact else 1.0


def mean(xs) -> float | None:
    vals = [x for x in xs if x is not None]
    return sum(vals) / len(vals) if vals else None


def paired_bootstrap(a: list[float], b: list[float], n: int = 2000, seed: int = 7) -> tuple[float, float, float]:
    """Mean difference (a - b) with a 95% bootstrap CI over queries."""
    diffs = [x - y for x, y in zip(a, b)]
    if not diffs:
        return 0.0, 0.0, 0.0
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(n))
    return sum(diffs) / len(diffs), means[int(0.025 * n)], means[int(0.975 * n)]


def cohen_kappa(a: list[int], b: list[int]) -> float | None:
    """Unweighted Cohen's kappa (the plan's calibration gate)."""
    n = len(a)
    if n == 0:
        return None
    labels = sorted(set(a) | set(b))
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    pe = sum((a.count(l) / n) * (b.count(l) / n) for l in labels)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def weighted_kappa(a: list[int], b: list[int], levels: int = 4) -> float | None:
    """Quadratic-weighted kappa: for ordinal 0-3 grades a 3-vs-2 disagreement costs less than 3-vs-0."""
    n = len(a)
    if n == 0:
        return None
    w = lambda i, j: (i - j) ** 2 / (levels - 1) ** 2
    pa = [a.count(i) / n for i in range(levels)]
    pb = [b.count(i) / n for i in range(levels)]
    obs = sum(w(x, y) for x, y in zip(a, b)) / n
    exp = sum(w(i, j) * pa[i] * pb[j] for i in range(levels) for j in range(levels))
    return 1.0 if exp == 0 else 1 - obs / exp


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100)."""
    if not values:
        return None
    xs = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(xs)))
    return xs[rank - 1]
