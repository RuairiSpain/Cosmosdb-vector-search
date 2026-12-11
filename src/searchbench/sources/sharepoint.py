"""SharePoint Online source: enumerate .docx/.pptx via Graph delta, read effective permissions.

Permission mapping (Graph driveItem permissions, which include inherited grants):
  * user / Entra group grants with read, write or owner roles -> u:<id> / g:<id>
  * SharePoint site groups (Owners/Members/Visitors/custom) -> expanded to members via SharePoint REST
  * 'organization' sharing links -> org:all (policy switch ORG_LINKS_GRANT_ALL)
  * 'anonymous' links -> org:all + flag (employees can open them; external users are out of scope)
  * 'Limited Access' only -> ignored (it does not grant read on the file)
"""
from __future__ import annotations

import logging
import threading
from typing import Iterator
from urllib.parse import urlparse

from ..acl.resolver import GRAPH, GRAPH_SCOPE, UpnResolver
from ..config import ORG_ALL, Settings
from ..http import call, paged
from ..models import Acl, SourceDoc, stable_id

log = logging.getLogger(__name__)
READ_ROLES = {"read", "write", "owner", "sp.full control", "sp.edit", "sp.design", "sp.contribute", "sp.read"}
EVERYONE_CLAIMS = ("spo-grid-all-users", "c:0(.s|true", "c:0-.f|rolemanager|spo-grid-all-users")


class SiteGroupResolver:
    """Expand SharePoint site groups to Entra users/groups using SharePoint REST (app-only token)."""

    def __init__(self, upns: UpnResolver):
        self._cache: dict[tuple[str, str], set[str] | None] = {}
        self._lock = threading.Lock()
        self._upns = upns

    def members(self, web_url: str, group_id: str) -> set[str] | None:
        key = (web_url, group_id)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        host = urlparse(web_url).netloc
        scope = f"https://{host}/.default"
        url = f"{web_url}/_api/web/sitegroups/getbyid({group_id})/users"
        try:
            res = call("GET", url, scope, headers={"Accept": "application/json;odata=nometadata"})
        except RuntimeError as exc:
            log.warning("site group %s on %s not expanded: %s", group_id, web_url, exc)
            res = None
        out: set[str] | None = None
        if res is not None:
            out = set()
            for u in res.get("value", []):
                token = self._claim_to_token(u.get("LoginName", ""))
                if token:
                    out.add(token)
        with self._lock:
            self._cache[key] = out
        return out

    def _claim_to_token(self, login: str) -> str | None:
        low = login.lower()
        if any(c in low for c in EVERYONE_CLAIMS):
            return ORG_ALL
        if low.startswith("i:0#.f|membership|"):
            oid = self._upns.resolve(login.split("|")[-1])
            return f"u:{oid}" if oid else None
        if low.startswith(("c:0t.c|tenant|", "c:0o.c|federateddirectoryclaimprovider|")):
            gid = login.split("|")[-1].removesuffix("_o")
            return f"g:{gid}"
        return None


class SharePointSource:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.upns = UpnResolver()
        self.site_groups = SiteGroupResolver(self.upns)

    def documents(self, extensions: set[str]) -> Iterator[SourceDoc]:
        for site_id in self.settings.sharepoint_site_ids:
            site = call("GET", f"{GRAPH}/sites/{site_id}", GRAPH_SCOPE, params={"$select": "id,webUrl"})
            web_url = site["webUrl"]
            for drive in paged(f"{GRAPH}/sites/{site_id}/drives", GRAPH_SCOPE, params={"$select": "id,name"}):
                yield from self._drive(drive["id"], web_url, extensions)

    def _drive(self, drive_id: str, web_url: str, extensions: set[str]) -> Iterator[SourceDoc]:
        sel = "id,name,file,deleted,webUrl,size,lastModifiedDateTime,parentReference"
        for item in paged(f"{GRAPH}/drives/{drive_id}/root/delta", GRAPH_SCOPE, params={"$select": sel}):
            if "file" not in item or "deleted" in item:
                continue
            name = item["name"]
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in extensions:
                continue
            item_id = item["id"]
            parent = (item.get("parentReference") or {}).get("path", "")
            yield SourceDoc(
                source="sharepoint",
                doc_id=stable_id("sharepoint", drive_id, item_id),
                name=name,
                path=f"{parent}/{name}",
                url=item.get("webUrl", ""),
                modified=item.get("lastModifiedDateTime", ""),
                size=int(item.get("size", 0)),
                fetch=lambda d=drive_id, i=item_id: call(
                    "GET", f"{GRAPH}/drives/{d}/items/{i}/content", GRAPH_SCOPE, raw=True).content,
                acl_loader=lambda d=drive_id, i=item_id, w=web_url: self.permissions(d, i, w),
            )

    def permissions(self, drive_id: str, item_id: str, web_url: str) -> Acl:
        acl = Acl()
        for p in paged(f"{GRAPH}/drives/{drive_id}/items/{item_id}/permissions", GRAPH_SCOPE):
            roles = {r.lower() for r in p.get("roles", [])}
            if not roles & READ_ROLES:
                continue
            link = p.get("link") or {}
            scope = (link.get("scope") or "").lower()
            if scope == "organization":
                if self.settings.org_wide_links_grant_all:
                    acl.allow.add(ORG_ALL)
                acl.flags.add("org_link")
            elif scope == "anonymous":
                acl.allow.add(ORG_ALL)
                acl.flags.add("anonymous_link")
            identities = [p.get("grantedToV2")] + list(p.get("grantedToIdentitiesV2") or [])
            for ident in filter(None, identities):
                self._add_identity(ident, acl, web_url)
        if not acl.allow:
            acl.flags.add("no_readers_resolved")   # fail closed: nobody sees it
        return acl

    def _add_identity(self, ident: dict, acl: Acl, web_url: str) -> None:
        if ident.get("user", {}).get("id"):
            acl.allow.add(f"u:{ident['user']['id']}")
        elif ident.get("group", {}).get("id"):
            acl.allow.add(f"g:{ident['group']['id']}")
        elif ident.get("siteGroup", {}).get("id"):
            members = self.site_groups.members(web_url, str(ident["siteGroup"]["id"]))
            if members is None:
                acl.flags.add("site_group_unresolved")
            else:
                acl.allow |= members
        elif ident.get("siteUser", {}).get("loginName"):
            token = self.site_groups._claim_to_token(ident["siteUser"]["loginName"])
            if token:
                acl.allow.add(token)
            else:
                acl.flags.add("site_user_unresolved")
