"""SharePoint Online source: enumerate .docx/.pptx via Graph delta, read effective permissions.

Permission mapping (Graph driveItem permissions, which include inherited grants):
  * user / Entra group grants with read, write or owner roles -> u:<id> / g:<id>
  * SharePoint site groups (Owners/Members/Visitors/custom) -> expanded to members via SharePoint REST
  * 'organization' sharing links -> org:all (policy switch ORG_LINKS_GRANT_ALL)
  * 'anonymous' links -> org:all + flag (employees can open them; external users are out of scope)
  * 'Limited Access' only -> ignored (it does not grant read on the file)
  * Microsoft 365 group owners (claim suffix ``_o``) -> expanded to the owner users, never the group

Incremental runs resume from the stored delta link per drive. ``Prefer: deltashowsharingchanges``
makes Graph return items whose permissions changed even when their content did not (needed for the
permission-freshness test H8 / T-SEC-6); ``deltashowremovedasdeleted`` returns deletions.
"""
from __future__ import annotations

import logging
import threading
from typing import Iterator
from urllib.parse import urlparse

from ..acl.resolver import GRAPH, GRAPH_SCOPE, GroupOwnerResolver, UpnResolver
from ..config import ORG_ALL, Settings
from ..http import call, paged
from ..models import Acl, SourceDoc, stable_id

log = logging.getLogger(__name__)
READ_ROLES = {"read", "write", "owner", "sp.full control", "sp.edit", "sp.design", "sp.contribute", "sp.read"}
EVERYONE_CLAIMS = ("spo-grid-all-users", "c:0(.s|true", "c:0-.f|rolemanager|spo-grid-all-users")
DELTA_PREFER = "deltashowremovedasdeleted, deltatraversepermissiongaps, deltashowsharingchanges"
SHARED_CHANGED = "@microsoft.graph.sharedChanged"


class SiteGroupResolver:
    """Expand SharePoint site groups to Entra users/groups using SharePoint REST (app-only token)."""

    def __init__(self, upns: UpnResolver, owners: GroupOwnerResolver | None = None):
        self._cache: dict[tuple[str, str], set[str] | None] = {}
        self._lock = threading.Lock()
        self._upns = upns
        self._owners = owners or GroupOwnerResolver()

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
                tokens = self.claim_to_tokens(u.get("LoginName", ""))
                if tokens is None:
                    log.info("site group %s member not mapped: %s", group_id, u.get("LoginName"))
                else:
                    out |= tokens
        with self._lock:
            self._cache[key] = out
        return out

    def claim_to_tokens(self, login: str) -> set[str] | None:
        """Map a SharePoint claim to principal tokens; None when it cannot be mapped (fail closed)."""
        low = login.lower()
        if any(c in low for c in EVERYONE_CLAIMS):
            return {ORG_ALL}
        if low.startswith("i:0#.f|membership|"):
            oid = self._upns.resolve(login.split("|")[-1])
            return {f"u:{oid}"} if oid else None
        if low.startswith(("c:0t.c|tenant|", "c:0o.c|federateddirectoryclaimprovider|")):
            gid = login.split("|")[-1]
            if gid.lower().endswith("_o"):          # M365 group owners, not its members
                return self._owners.owners(gid[:-2])
            return {f"g:{gid}"}
        if low.startswith("c:0-.f|rolemanager|"):   # other role claims: not expressible
            return None
        return None


class SharePointSource:
    def __init__(self, settings: Settings, state: dict | None = None):
        self.settings = settings
        self.upns = UpnResolver()
        self.site_groups = SiteGroupResolver(self.upns)
        # state["delta"][drive_id] = deltaLink; updated as drives finish enumerating
        self.state = state if state is not None else {}
        self.state.setdefault("delta", {})
        self.full_enumeration = True   # False when any drive resumed from a delta link

    def documents(self, extensions: set[str], incremental: bool = False) -> Iterator[SourceDoc]:
        for site_id in self.settings.sharepoint_site_ids:
            site = call("GET", f"{GRAPH}/sites/{site_id}", GRAPH_SCOPE, params={"$select": "id,webUrl"})
            web_url = site["webUrl"]
            for drive in paged(f"{GRAPH}/sites/{site_id}/drives", GRAPH_SCOPE, params={"$select": "id,name"}):
                yield from self._drive(drive["id"], web_url, extensions, incremental)

    def _drive(self, drive_id: str, web_url: str, extensions: set[str], incremental: bool) -> Iterator[SourceDoc]:
        sel = "id,name,file,folder,deleted,webUrl,size,lastModifiedDateTime,parentReference,cTag"
        start = self.state["delta"].get(drive_id) if incremental else None
        if start:
            self.full_enumeration = False
        url, params = (start, None) if start else (f"{GRAPH}/drives/{drive_id}/root/delta", {"$select": sel})

        def remember(page: dict) -> None:
            if page.get("@odata.deltaLink"):
                self.state["delta"][drive_id] = page["@odata.deltaLink"]

        for item in paged(url, GRAPH_SCOPE, params=params, headers={"Prefer": DELTA_PREFER},
                          on_last_page=remember):
            if "folder" in item and item.get(SHARED_CHANGED) and start:
                # A folder's sharing changed: re-read every file below it.
                yield from self._descendants(drive_id, item["id"], web_url, extensions)
                continue
            if "deleted" in item:
                yield SourceDoc(source="sharepoint", doc_id=stable_id("sharepoint", drive_id, item["id"]),
                                name=item.get("name", ""), path="", url="", modified="", size=0,
                                fetch=lambda: b"", deleted=True,
                                ref={"drive_id": drive_id, "item_id": item["id"]})
                continue
            doc = self._doc(drive_id, web_url, item, extensions)
            if doc:
                yield doc

    def _descendants(self, drive_id: str, folder_id: str, web_url: str, extensions: set[str]) -> Iterator[SourceDoc]:
        sel = "id,name,file,folder,webUrl,size,lastModifiedDateTime,parentReference,cTag"
        for child in paged(f"{GRAPH}/drives/{drive_id}/items/{folder_id}/children", GRAPH_SCOPE,
                           params={"$select": sel}):
            if "folder" in child:
                yield from self._descendants(drive_id, child["id"], web_url, extensions)
            else:
                doc = self._doc(drive_id, web_url, child, extensions)
                if doc:
                    yield doc

    def _doc(self, drive_id: str, web_url: str, item: dict, extensions: set[str]) -> SourceDoc | None:
        if "file" not in item:
            return None
        name = item["name"]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in extensions:
            return None
        item_id = item["id"]
        parent = (item.get("parentReference") or {}).get("path", "")
        return SourceDoc(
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
            version=item.get("cTag") or item.get("lastModifiedDateTime", ""),
            ref={"drive_id": drive_id, "item_id": item_id},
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
        if (ident.get("user") or {}).get("id"):
            acl.allow.add(f"u:{ident['user']['id']}")
        elif (ident.get("group") or {}).get("id"):
            acl.allow.add(f"g:{ident['group']['id']}")
        elif (ident.get("siteGroup") or {}).get("id") is not None:
            members = self.site_groups.members(web_url, str(ident["siteGroup"]["id"]))
            if members is None:
                acl.flags.add("site_group_unresolved")
            else:
                acl.allow |= members
        elif (ident.get("siteUser") or {}).get("loginName"):
            tokens = self.site_groups.claim_to_tokens(ident["siteUser"]["loginName"])
            if tokens:
                acl.allow |= tokens
            else:
                acl.flags.add("site_user_unresolved")
        elif ident.get("application") or ident.get("device"):
            pass                                   # apps and devices are not people
        else:
            acl.flags.add("unknown_identity")
