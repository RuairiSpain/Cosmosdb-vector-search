"""Maps source identities (SharePoint principals, Windows SIDs) to Entra object IDs, and expands a
user into the principal set used at query time (user + transitive groups + org:all)."""
from __future__ import annotations

import logging
import threading

from ..config import ORG_ALL, Settings
from ..http import call, paged

log = logging.getLogger(__name__)
GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"

EVERYONE_SIDS = {"S-1-1-0", "S-1-5-11", "S-1-5-32-545"}             # Everyone, Auth Users, Users
IGNORED_SIDS = {"S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-1", "S-1-3-4"}  # system/admin/creator
# Domain-relative RIDs that Entra Connect does not synchronise (well-known groups).
DOMAIN_USERS_RID = "513"
IGNORED_DOMAIN_RIDS = {"500", "512", "516", "518", "519"}  # Administrator, Domain/Enterprise/Schema Admins, DCs


def _domain_rid(sid: str) -> str | None:
    return sid.rsplit("-", 1)[-1] if sid.startswith("S-1-5-21-") else None


class SidResolver:
    """Resolve on-premises SIDs (synced via Entra Connect) to Entra users/groups."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._cache: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def resolve(self, sid: str) -> str | None:
        if sid in EVERYONE_SIDS:
            return ORG_ALL if self.settings.everyone_sid_grants_all else None
        if sid in IGNORED_SIDS:
            return None
        rid = _domain_rid(sid)
        if rid == DOMAIN_USERS_RID:
            return ORG_ALL if self.settings.domain_users_grants_all else None
        if rid in IGNORED_DOMAIN_RIDS:
            return None
        with self._lock:
            if sid in self._cache:
                return self._cache[sid]
        token = None
        flt = f"onPremisesSecurityIdentifier eq '{sid.replace(chr(39), '')}'"
        hdr = {"ConsistencyLevel": "eventual"}
        for kind, prefix in (("users", "u:"), ("groups", "g:")):
            res = call("GET", f"{GRAPH}/{kind}", GRAPH_SCOPE,
                       params={"$filter": flt, "$select": "id", "$count": "true"}, headers=hdr)
            if res.get("value"):
                token = prefix + res["value"][0]["id"]
                break
        with self._lock:
            self._cache[sid] = token
        if token is None:
            log.warning("unresolved SID %s", sid)
        return token


class UpnResolver:
    def __init__(self):
        self._cache: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def resolve(self, upn: str) -> str | None:
        with self._lock:
            if upn in self._cache:
                return self._cache[upn]
        from urllib.parse import quote
        res = call("GET", f"{GRAPH}/users/{quote(upn, safe='@')}", GRAPH_SCOPE, params={"$select": "id"},
                   ok404=True)
        oid = res["id"] if res else None
        with self._lock:
            self._cache[upn] = oid
        return oid


class GroupOwnerResolver:
    """Microsoft 365 group *owners* appear in SharePoint as a claim on the group id with an ``_o``
    suffix. Owners are not a group of their own, so they are expanded to individual users."""

    def __init__(self):
        self._cache: dict[str, set[str] | None] = {}
        self._lock = threading.Lock()

    def owners(self, group_id: str) -> set[str] | None:
        with self._lock:
            if group_id in self._cache:
                return self._cache[group_id]
        out: set[str] | None
        try:
            out = {f"u:{o['id']}" for o in paged(f"{GRAPH}/groups/{group_id}/owners/microsoft.graph.user",
                                                 GRAPH_SCOPE, params={"$select": "id"})}
        except RuntimeError as exc:
            log.warning("owners of group %s not resolved: %s", group_id, exc)
            out = None
        with self._lock:
            self._cache[group_id] = out
        return out


def user_principals(user_object_id: str) -> set[str]:
    """Query-time principal set: the user, every transitive Entra group, and org:all.

    Applied identically to Cosmos DB and to AI Search security filters. (AI Search native
    permission filtering does the same expansion server-side from the user's token.)
    """
    principals = {f"u:{user_object_id}", ORG_ALL}
    url = f"{GRAPH}/users/{user_object_id}/transitiveMemberOf/microsoft.graph.group"
    for g in paged(url, GRAPH_SCOPE, params={"$select": "id", "$top": "999"},
                   headers={"ConsistencyLevel": "eventual"}):
        principals.add(f"g:{g['id']}")
    return principals
