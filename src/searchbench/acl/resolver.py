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
        with self._lock:
            if sid in self._cache:
                return self._cache[sid]
        token = None
        flt = f"onPremisesSecurityIdentifier eq '{sid}'"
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
        res = call("GET", f"{GRAPH}/users/{upn}", GRAPH_SCOPE, params={"$select": "id"}, ok404=True)
        oid = res["id"] if res else None
        with self._lock:
            self._cache[upn] = oid
        return oid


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
