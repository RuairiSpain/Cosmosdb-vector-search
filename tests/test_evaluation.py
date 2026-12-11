import json

from searchbench.config import Settings
from searchbench.evaluation import hypotheses as H
from searchbench.evaluation import metrics as M
from searchbench.evaluation.cost import compare
from searchbench.evaluation.data import load_qrels
from searchbench.evaluation.pooling import kappa, merge
from searchbench.evaluation.profile import profile
from searchbench.evaluation.run import evaluate
from searchbench.retrievers.base import Hit, Result

PUBLIC, SECRET = "a" * 32, "b" * 32


class FakeRetriever:
    """Returns the secret doc first unless an ACL predicate excludes it (or it ignores ACLs)."""

    def __init__(self, name, leak=False):
        self.name, self.leak = name, leak

    def search(self, text, vector, principals, k, **kw):
        ids = [f"{SECRET}-00000", f"{PUBLIC}-00000", f"{PUBLIC}-00001"]
        if principals and not self.leak and "g:secret" not in principals:
            ids = ids[1:]
        return Result([Hit(i, i.rsplit("-", 1)[0]) for i in ids[:k]], latency_ms=12.0, request_units=5.0)


def _files(tmp_path):
    (tmp_path / "q.jsonl").write_text("\n".join(json.dumps(q) for q in [
        {"qid": "q1", "persona": "minimo", "category": "natural", "text": "política"},
        {"qid": "q2", "persona": "minimo", "category": "exact", "text": "PRJ-1"}]), encoding="utf-8")
    (tmp_path / "qrels.tsv").write_text(f"q1\t{PUBLIC}-00000\t3\nq1\t{SECRET}-00000\t3\nq2\t{PUBLIC}-00001\t2\n")
    (tmp_path / "p.json").write_text(json.dumps([{"name": "minimo", "user_object_id": "u5"}]))
    (tmp_path / "m.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"doc_id": PUBLIC, "status": "indexed", "acl": {"allow": ["org:all"]}, "native_expressible": False},
        {"doc_id": SECRET, "status": "indexed", "acl": {"allow": ["g:secret"]}, "native_expressible": True}]))


def test_evaluate_end_to_end(tmp_path):
    _files(tmp_path)
    make = lambda s, name, **kw: FakeRetriever(name, leak=name == "C1")
    out = tmp_path / "out"
    summary = evaluate(Settings(), queries_path=str(tmp_path / "q.jsonl"), qrels_path=str(tmp_path / "qrels.tsv"),
                       personas_path=str(tmp_path / "p.json"), manifest_paths=[str(tmp_path / "m.jsonl")],
                       configs=["C2", "C3", "A3", "C1"], out_dir=str(out), make=make,
                       principals_of=lambda oid: {f"u:{oid}", "org:all"},
                       embed_fn=lambda texts, s: [[0.0]] * len(texts))
    assert summary["C3"]["leaked_results"] == 0 and summary["C1"]["leaked_results"] == 2
    assert summary["C2"]["ann_overlap@10"] == 1.0 and summary["C3"]["ann_overlap@10"] is None
    assert summary["_personas"]["minimo"]["restrictive"] is False
    assert summary["C3"]["vs_A3"]["nDCG@10"]["n"] == 2
    assert len((out / "hits.jsonl").read_text().splitlines()) == 8
    rows = [json.loads(l) for l in (out / "per_query.jsonl").read_text().splitlines()]
    # q1: the secret chunk is trimmed from the persona's achievable set, so ranking PUBLIC first is perfect
    assert next(r for r in rows if r["config"] == "C3" and r["qid"] == "q1")["nDCG@10"] == 1.0
    h = H.evaluate_all(rows)
    assert h["H1"]["pass"] is True and h["H4"]["pass"] is False      # C1 leaked
    assert h["H7"]["pass"] is None and "|" in H.markdown(h)


def test_h3_and_h7():
    rows = []
    for qid, a1, c1, c1b in (("q1", 0.6, 0.4, 0.59), ("q2", 0.5, 0.3, 0.49)):
        for cfg, v in (("A1", a1), ("C1", c1), ("C1b", c1b)):
            rows.append({"config": cfg, "qid": qid, "category": "exact", "P@10": v, "engine": "x", "acl_applied": True})
    assert H.h3(rows)["pass"] is True
    lt = [{"config": "C3", "p95_ms": 120, "errors": 0}, {"config": "A3", "p95_ms": 620, "errors": 0}]
    assert H.h7(lt)["pass"] is False


def test_metrics_extra():
    assert M.percentile([1, 2, 3, 4], 95) == 4 and M.percentile([], 50) is None
    assert M.cohen_kappa([], []) is None
    assert M.weighted_kappa([3, 2, 0], [3, 2, 0]) == 1.0
    assert M.weighted_kappa([3, 3, 0, 0], [2, 3, 0, 1]) > M.cohen_kappa([3, 3, 0, 0], [2, 3, 0, 1])


def test_kappa_gate_and_merge(tmp_path):
    human = tmp_path / "pool.tsv"
    human.write_text("qid\tquery\tchunk_id\ttext\tgrade\n" +
                     "".join(f"q{i}\tx\tc{i}\tt\t{i % 4}\n" for i in range(120)) + "q999\tx\tc\tt\t\n")
    llm = tmp_path / "llm.tsv"
    llm.write_text("".join(f"q{i}\tc{i}\t{i % 4}\n" for i in range(130)))
    assert len(load_qrels(str(human))) == 120          # empty grade skipped
    g = kappa(str(human), str(llm))
    assert g["gate_pass"] and g["pairs"] == 120
    res = merge(str(human), str(llm), str(tmp_path / "qrels.tsv"))
    assert res["total"] == 130 and res["llm_only"] == 10


def test_cost_model():
    prices = {"queries_per_month": 60000,
              "cosmos": {"storage_gb_month": 0.25, "serverless_per_million_ru": 0.25, "autoscale_per_100rus_hour": 0.012},
              "search": {"semantic_per_1000": 1.0, "skus": {"standard": {
                  "per_unit_month": 250.0, "partition_storage_gb": 160, "partition_vector_gb": 35}}}}
    summary = {"C3": {"ru_per_query": 100.0, "nDCG@10": 0.5, "F1@10": 0.4},
               "A3": {"semantic_calls": 0, "queries": 10, "nDCG@10": 0.5, "F1@10": 0.4}}
    c = compare(prices, summary=summary, cosmos_cfg="C3", search_cfg="A3", cosmos_write_ru=1.2e9,
                cosmos_storage_gb=100, search_storage_gb=120, search_vector_gb=50, sku="standard",
                replicas=2, peak_qps=0.17)
    assert c["search"]["partitions"] == 2 and c["search"]["total_month"] == 1000.0
    assert c["cosmos"]["autoscale_max_rus"] == 1000
    assert 0 < c["saving_share"] < 1


def test_profile():
    recs = {"a": {"status": "indexed", "path": "/x.docx", "size": 100, "text_chars": 7,
                  "acl": {"allow": ["g:1"], "flags": ["unresolved_allow_sid"]}, "native_expressible": True},
            "b": {"status": "skipped_legacy_format", "path": "/y.doc", "size": 50, "acl": {"allow": ["org:all"]}}}
    p = profile(recs, {"x": {"g:1", "org:all"}, "y": {"org:all"}})
    assert p["problem_flag_share"] == 0.5 and not p["exit_criterion_flags_lt_2pct"]
    assert p["personas"]["y"]["share"] == 0.0 and p["personas"]["x"]["share"] == 1.0


def test_loadtest_counts_and_percentiles(tmp_path):
    from searchbench.evaluation.loadtest import run
    _files(tmp_path)
    res = run(Settings(), config="C3", queries_path=str(tmp_path / "q.jsonl"), personas_path=str(tmp_path / "p.json"),
              per_day=0, business_hours=1, peak_factor=1, minutes=0.05, qps=40,
              principals_of=lambda oid: {"org:all"}, embed_fn=lambda t, s: [[0.0]] * len(t),
              retriever=FakeRetriever("C3"))
    assert res["requests"] == 120 and res["errors"] == 0 and res["p95_ms"] == 12.0 and res["e2e_p95_ms"] is not None
