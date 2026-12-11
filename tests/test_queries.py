from searchbench.models import Acl
from searchbench.retrievers.aisearch import CONFIGS as A, build_body
from searchbench.retrievers.cosmos import CONFIGS as C, build_query
from searchbench.sinks.search_sink import index_definition, native_acl_fields
from searchbench.models import Chunk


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
    c = Chunk("d-00000", "d", "azurefiles", "t", "p", "u", "l", 0, "x", "x", "", Acl({"g:1"}, {"u:9"}))
    assert native_acl_fields(c) == {"user_ids": [], "group_ids": []}
    c.acl = Acl({"g:1", "u:2"})
    assert native_acl_fields(c) == {"user_ids": ["2"], "group_ids": ["1"]}
