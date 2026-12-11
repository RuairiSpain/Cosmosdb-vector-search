from searchbench.models import Acl
from searchbench.retrievers.aisearch import CONFIGS as A, build_body
from searchbench.retrievers.cosmos import CONFIGS as C, build_query
from searchbench.sinks.search_sink import index_definition, native_acl_fields


def test_cosmos_hybrid_query_has_acl_and_rrf():
    q, params = build_query(C["C3"], 10, "política de vacaciones", [0.1, 0.2], ["u:1", "g:2", "org:all"])
    assert "ORDER BY RANK RRF(VectorDistance(c.vector, @qv), FullTextScore(c.text_norm, @t0, @t1))" in q
    assert "EXISTS(SELECT VALUE a FROM a IN c.acl_allow WHERE a IN (@p0, @p1, @p2))" in q
    assert "NOT EXISTS(SELECT VALUE d FROM d IN c.acl_deny" in q
    assert {"name": "@t0", "value": "politica"} in params


def test_cosmos_exact_and_fulltext():
    q, _ = build_query(C["C0"], 5, "x", [0.1], None)
    assert "VectorDistance(c.vector, @qv, true)" in q and "WHERE" not in q
    q, params = build_query(C["C1"], 5, "plan PRJ-2291", [0.1], None)
    assert "ORDER BY RANK FullTextScore(c.text" in q and all(p["name"] != "@qv" for p in params)


def test_search_body_semantic_hybrid():
    b = build_body(A["A4"], 10, "hola", [0.1], ["u:1", "g:2"])
    assert b["queryType"] == "semantic" and b["vectorQueries"][0]["k"] == 50
    assert "acl_allow/any(p: search.in(p, 'u:1,g:2', ','))" in b["filter"]


def test_index_definition_native_acl():
    idx = index_definition("chunks-bq", "bq", 1024, True)
    assert idx["permissionFilterOption"] == "enabled"
    assert idx["vectorSearch"]["profiles"][0]["compression"] == "bq"
    names = {f["name"]: f for f in idx["fields"]}
    assert names["group_ids"]["permissionFilter"] == "groupIds"


def test_native_acl_fail_closed():
    assert native_acl_fields(Acl({"g:1"}, {"u:9"})) == {"user_ids": [], "group_ids": []}
    assert native_acl_fields(Acl({"g:1", "org:all"})) == {"user_ids": [], "group_ids": []}
    assert native_acl_fields(Acl({"g:1", "u:2"})) == {"user_ids": ["2"], "group_ids": ["1"]}


def test_cosmos_empty_terms():
    assert build_query(C["C1b"], 5, "¿de la?", [0.1], None) is None          # only stopwords
    q, _ = build_query(C["C3"], 5, "¿de la?", [0.1], None)                  # hybrid -> vector leg
    assert "RRF" not in q and "ORDER BY VectorDistance(c.vector, @qv)" in q


def test_cosmos_rerank_selects_text_and_quantized_vector():
    q, _ = build_query(C["C4"], 50, "política", [0.1], ["u:1"])
    assert "c.text FROM c" in q
    assert C["C2q"]["container"] == "chunks_qflat"


def test_search_exhaustive_fields_and_registry():
    from searchbench.retrievers import registry
    b = build_body(A["A0"], 10, "x", [0.1], None)
    assert b["vectorQueries"][0]["exhaustive"] is True and "search" not in b
    assert build_body(A["A1"], 10, "x", [0.1], None)["searchFields"] == "text"
    assert registry.VECTOR_ONLY == {"A2", "A2bq", "C2", "C2q"}
    assert registry.engine("A3-native") == "search" and registry.is_noacl("C3-noacl")
