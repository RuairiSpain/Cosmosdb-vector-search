import math

from searchbench.evaluation import metrics as M


def test_precision_recall_f1():
    ranked = ["a", "x", "b", "y", "z"]
    rel = {"a", "b", "c"}
    assert M.precision_at(ranked, rel, 5) == 2 / 5
    assert M.recall_at(ranked, rel, 5) == 2 / 3
    p, r = 2 / 5, 2 / 3
    assert math.isclose(M.f1_at(ranked, rel, 5), 2 * p * r / (p + r))
    assert M.recall_at(ranked, set(), 5) is None


def test_ndcg_mrr():
    grades = {"a": 3, "b": 2}
    assert math.isclose(M.ndcg_at(["a", "b"], grades, 10), 1.0)
    assert M.ndcg_at(["b", "a"], grades, 10) < 1.0
    assert M.mrr(["x", "b"], {"b"}) == 0.5


def test_bootstrap_and_kappa():
    d, lo, hi = M.paired_bootstrap([0.5] * 50, [0.4] * 50)
    assert math.isclose(d, 0.1) and lo <= d <= hi
    assert M.cohen_kappa([0, 1, 2, 3], [0, 1, 2, 3]) == 1.0
    assert M.overlap_at(["a", "b"], ["a", "c"], 2) == 0.5
