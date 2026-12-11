from searchbench.acl import resolver
from searchbench.config import ORG_ALL, Settings
from searchbench.sources.sharepoint import SharePointSource, SiteGroupResolver


def test_domain_users_and_admin_rids_need_no_lookup(monkeypatch):
    monkeypatch.setattr(resolver, "call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no Graph call")))
    r = resolver.SidResolver(Settings())
    assert r.resolve("S-1-5-21-1-2-3-513") == ORG_ALL      # Domain Users is never synced to Entra
    assert r.resolve("S-1-5-21-1-2-3-512") is None         # Domain Admins ignored like BUILTIN\\Administrators
    assert r.resolve("S-1-1-0") == ORG_ALL


class _Owners:
    def owners(self, gid):
        assert gid == "abc"
        return {"u:owner1"}


class _Upns:
    def resolve(self, upn):
        return {"ana@contoso.com": "oid-ana"}.get(upn)


def test_m365_owner_claim_maps_to_owners_not_members():
    g = SiteGroupResolver(_Upns(), _Owners())
    assert g.claim_to_tokens("c:0o.c|federateddirectoryclaimprovider|abc_o") == {"u:owner1"}
    assert g.claim_to_tokens("c:0o.c|federateddirectoryclaimprovider|abc") == {"g:abc"}
    assert g.claim_to_tokens("i:0#.f|membership|ana@contoso.com") == {"u:oid-ana"}
    assert g.claim_to_tokens("i:0#.f|membership|ghost@contoso.com") is None
    assert g.claim_to_tokens("c:0-.f|rolemanager|spo-grid-all-users/tenant") == {ORG_ALL}


def test_sharepoint_permissions_mapping(monkeypatch):
    perms = [
        {"roles": ["read"], "grantedToV2": {"user": {"id": "u1"}}},
        {"roles": ["write"], "grantedToV2": {"group": {"id": "g1"}}},
        {"roles": ["read"], "link": {"scope": "organization"}},
        {"roles": ["owner"], "grantedToV2": {"siteUser": {"loginName": "c:0o.c|federateddirectoryclaimprovider|abc_o"}}},
        {"roles": ["read"], "grantedToV2": {"somethingNew": {"id": "x"}}},
    ]
    from searchbench.sources import sharepoint
    monkeypatch.setattr(sharepoint, "paged", lambda *a, **k: iter(perms))
    src = SharePointSource(Settings())
    src.site_groups = SiteGroupResolver(_Upns(), _Owners())
    acl = src.permissions("d", "i", "https://contoso.sharepoint.com/sites/x")
    assert acl.allow == {"u:u1", "g:g1", ORG_ALL, "u:owner1"}
    assert {"org_link", "unknown_identity"} <= acl.flags
