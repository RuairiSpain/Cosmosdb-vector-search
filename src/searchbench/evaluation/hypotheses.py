"""Pass/fail evaluation of hypotheses H1-H8 (test plan section 2) from run outputs.

Metrics are 0..1 internally; the plan's thresholds are in points (x100).

H1 note: the plan says "difference <= 3 points and the 95% CI includes -3". Read literally, a noisier
experiment (wider CI) would pass more easily. This module applies the standard non-inferiority test
(lower CI bound of Cosmos - AI Search >= -3 points) and also reports the literal reading.
"""
from __future__ import annotations

from collections import defaultdict

from . import metrics as M
from ..retrievers import registry

PT = 0.01  # one point


def _rows(rows: list[dict], cfg: str, cats: set[str] | None = None) -> list[dict]:
    return [r for r in rows if r["config"] == cfg and (cats is None or r["category"] in cats)]


def _paired(a: list[dict], b: list[dict], metric: str) -> dict:
    base = {r["qid"]: r.get(metric) for r in b}
    pairs = [(r[metric], base[r["qid"]]) for r in a if r.get(metric) is not None and base.get(r["qid"]) is not None]
    d, lo, hi = M.paired_bootstrap([x for x, _ in pairs], [y for _, y in pairs])
    return {"diff_pts": round(d / PT, 2), "ci95_pts": [round(lo / PT, 2), round(hi / PT, 2)], "n": len(pairs)}


def _result(status: bool | None, evidence: dict, note: str = "") -> dict:
    return {"pass": status, "evidence": evidence, **({"note": note} if note else {})}


def h1(rows, cosmos="C3", search="A3", margin=3.0) -> dict:
    if not _rows(rows, cosmos) or not _rows(rows, search):
        return _result(None, {}, f"needs {cosmos} and {search}")
    ev = {m: _paired(_rows(rows, cosmos), _rows(rows, search), m) for m in ("nDCG@10", "F1@10")}
    ok = all(e["n"] > 0 and e["ci95_pts"][0] >= -margin for e in ev.values())
    literal = all(e["n"] > 0 and e["diff_pts"] >= -margin and e["ci95_pts"][0] <= -margin <= e["ci95_pts"][1]
                  for e in ev.values())
    return _result(ok, {**ev, "plan_literal_pass": literal},
                   "non-inferiority: lower CI bound of (Cosmos - AI Search) >= -3 points on nDCG@10 and F1@10")


def _cosmos_cfgs(rows) -> list[str]:
    return sorted({r["config"] for r in rows if r["engine"] == "cosmos" and r["acl_applied"]
                   and r["config"] not in registry.EXACT})


def h2(rows, search="A4", cats=("natural", "paraphrase"), margin=5.0) -> dict:
    cats = set(cats)
    cand = _cosmos_cfgs(rows)
    if not _rows(rows, search) or not cand:
        return _result(None, {}, f"needs {search} and at least one Cosmos DB config")
    best = max(cand, key=lambda c: M.mean(r["nDCG@10"] for r in _rows(rows, c, cats)) or -1)
    ev = _paired(_rows(rows, search, cats), _rows(rows, best, cats), "nDCG@10")
    ok = ev["n"] > 0 and ev["diff_pts"] >= margin and ev["ci95_pts"][0] > 0
    return _result(ok, {"best_cosmos": best, f"{search}_minus_best": ev})


def h3(rows, cats=("exact", "typo")) -> dict:
    cats = set(cats)
    need = ["A1", "C1", "C1b"]
    if any(not _rows(rows, c, cats) for c in need):
        return _result(None, {}, "needs A1, C1 and C1b with exact/typo queries")
    gap_raw = _paired(_rows(rows, "A1", cats), _rows(rows, "C1", cats), "P@10")
    gap_norm = _paired(_rows(rows, "A1", cats), _rows(rows, "C1b", cats), "P@10")
    ok = gap_raw["diff_pts"] >= 5 and gap_norm["diff_pts"] <= 2
    return _result(ok, {"A1_minus_C1": gap_raw, "A1_minus_C1b": gap_norm})


def h4(rows, audit: dict | None = None) -> dict:
    by_engine: dict[str, dict] = defaultdict(lambda: {"leaked_results": 0, "configs": 0})
    for r in rows:
        if r["acl_applied"]:
            e = by_engine[r["engine"]]
            e["leaked_results"] += r["leaked"]
    for e in by_engine:
        by_engine[e]["configs"] = len({r["config"] for r in rows if r["engine"] == e and r["acl_applied"]})
    ev = {k: dict(v) for k, v in by_engine.items()}
    ok = all(v["leaked_results"] == 0 for v in ev.values()) and len(ev) == 2
    if audit:
        ev["independent_audit_mismatches"] = audit.get("leaks", {}).get("mismatches")
        ok = ok and audit.get("leaks", {}).get("mismatches") == 0
    else:
        ev["independent_audit"] = "not run (T-SEC-2)"
    return _result(ok if len(ev) else None, ev, "hard gate: any leak fails the engine")


def h5(rows, max_loss=5.0) -> dict:
    ev, ok = {}, True
    for cfg in sorted({r["config"] for r in rows if r["config"] in registry.VECTOR_ONLY}):
        rs = [r for r in _rows(rows, cfg) if r.get("restrictive_persona")]
        restricted = M.mean(r.get("ann_overlap@10") for r in rs)
        unrestricted = M.mean(r.get("ann_overlap@10_unrestricted") for r in rs)
        if restricted is None or unrestricted is None:
            ev[cfg] = {"n": len(rs), "note": "no restrictive-persona overlap data"}
            continue
        loss = (unrestricted - restricted) / PT
        ev[cfg] = {"n": len(rs), "overlap_restricted": round(restricted, 4),
                   "overlap_unrestricted": round(unrestricted, 4), "loss_pts": round(loss, 2),
                   "R@50_restricted": M.mean(r.get("R@50") for r in rs)}
        ok = ok and loss <= max_loss
    measured = [v for v in ev.values() if "loss_pts" in v]
    return _result(ok if measured else None, ev,
                   "" if measured else "needs a restrictive persona (< 5% of the corpus) and vector-only configs")


def h6(cost: dict | None, h1_result: dict) -> dict:
    if not cost:
        return _result(None, {}, "run `searchbench cost` first")
    saving = cost.get("saving_share")
    ok = saving is not None and saving >= 0.40 and h1_result.get("pass") is True
    return _result(ok, {"saving_share": saving, "cosmos_month": cost.get("cosmos", {}).get("total_month"),
                        "search_month": cost.get("search", {}).get("total_month"),
                        "requires_H1": h1_result.get("pass")})


def h7(loadtests: list[dict], limit_ms=500.0) -> dict:
    if not loadtests:
        return _result(None, {}, "run `searchbench loadtest` for one config per engine")
    ev = {lt["config"]: {"p95_ms": lt.get("p95_ms"), "errors": lt.get("errors"), "throttled": lt.get("throttled")}
          for lt in loadtests}
    engines = {registry.engine(c) for c in ev}
    ok = len(engines) == 2 and all(v["p95_ms"] is not None and v["p95_ms"] < limit_ms and v["errors"] == 0
                                   for v in ev.values())
    return _result(ok, ev)


def h8(freshness: list[dict], limit_min=60.0) -> dict:
    if not freshness:
        return _result(None, {}, "run `searchbench probe` after a permission change (T-SEC-6)")
    ev: dict = {}
    for f in freshness:
        for cfg, r in f.get("results", {}).items():
            ev.setdefault(cfg, []).append(r.get("minutes"))
    engines = {registry.engine(c) for c in ev}
    ok = len(engines) == 2 and all(m is not None and m < limit_min for ms in ev.values() for m in ms)
    return _result(ok, ev)


def evaluate_all(rows, *, audit=None, cost=None, loadtests=None, freshness=None) -> dict:
    r1 = h1(rows)
    return {"H1": r1, "H2": h2(rows), "H3": h3(rows), "H4": h4(rows, audit), "H5": h5(rows),
            "H6": h6(cost, r1), "H7": h7(loadtests or []), "H8": h8(freshness or [])}


def markdown(results: dict) -> str:
    mark = {True: "PASS", False: "FAIL", None: "NOT RUN"}
    lines = ["| Hypothesis | Result | Evidence |", "|---|---|---|"]
    for h, r in results.items():
        ev = "; ".join(f"{k}: {v}" for k, v in r["evidence"].items()) or r.get("note", "")
        lines.append(f"| {h} | {mark[r['pass']]} | {ev.replace('|', '/')} |")
    return "\n".join(lines)
