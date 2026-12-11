"""Azure Files (SMB) source: enumerate files, read NTFS security descriptors, map SIDs to Entra.

Uses OAuth with backup semantics (token_intent="backup") so the job can read every file and
its SDDL. Security descriptors are cached by permission key: most files share a few descriptors.

There is no change feed for SMB shares, so every run walks the tree. The content version is the
last-write time + size; an ACL change shows up as a new permission key, which is cheap to detect.
"""
from __future__ import annotations

import logging
import threading
from typing import Iterator

from azure.storage.fileshare import ShareServiceClient

from ..acl.resolver import SidResolver
from ..acl.sddl import read_principals
from ..config import FAIL_CLOSED, Settings
from ..identity import credential
from ..models import Acl, SourceDoc, stable_id

log = logging.getLogger(__name__)


def _iso(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else (value or "")


class AzureFilesSource:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.account_url = f"https://{settings.files_account}.file.core.windows.net"
        self.service = ShareServiceClient(self.account_url, credential=credential(), token_intent="backup")
        self.sids = SidResolver(settings)
        self._acl_cache: dict[tuple[str, str], Acl] = {}
        self._lock = threading.Lock()
        self.full_enumeration = True   # every run walks the whole share

    def documents(self, extensions: set[str], incremental: bool = False) -> Iterator[SourceDoc]:
        for share_name in self.settings.files_shares:
            share = self.service.get_share_client(share_name)
            yield from self._walk(share, "", extensions)

    def _walk(self, share, path: str, extensions: set[str]) -> Iterator[SourceDoc]:
        directory = share.get_directory_client(path)
        for entry in directory.list_directories_and_files(include=["timestamps", "PermissionKey", "Attributes"]):
            child = f"{path}/{entry['name']}" if path else entry["name"]
            if entry["is_directory"]:
                yield from self._walk(share, child, extensions)
                continue
            ext = entry["name"].rsplit(".", 1)[-1].lower() if "." in entry["name"] else ""
            if ext not in extensions:
                continue
            fc = share.get_file_client(child)
            written = entry.get("last_write_time") or entry.get("last_modified")
            yield SourceDoc(
                source="azurefiles",
                doc_id=stable_id("azurefiles", self.settings.files_account, share.share_name, child),
                name=entry["name"],
                path=f"/{share.share_name}/{child}",
                url=f"{self.account_url}/{share.share_name}/{child}",
                modified=_iso(written),
                size=int(entry.get("size") or 0),
                version=f"{_iso(written)}|{int(entry.get('size') or 0)}",
                ref={"account": self.settings.files_account, "share": share.share_name, "path": child},
                fetch=lambda f=fc: f.download_file().readall(),
                acl_loader=lambda f=fc, s=share, k=entry.get("permission_key"): self._acl(s, f, k),
            )

    def _acl(self, share, file_client, key: str | None = None) -> Acl:
        if not key:
            key = file_client.get_file_properties().permission_key
        cache_key = (share.share_name, key)
        with self._lock:
            if cache_key in self._acl_cache:
                return self._acl_cache[cache_key]
        sddl = share.get_permission_for_share(key)
        acl = self._from_sddl(sddl)
        with self._lock:
            self._acl_cache[cache_key] = acl
        return acl

    def _from_sddl(self, sddl: str) -> Acl:
        allow_sids, deny_sids, flags = read_principals(sddl)
        acl = Acl(flags=set(flags))
        for sid in allow_sids:
            token = self.sids.resolve(sid)
            if token:
                acl.allow.add(token)
            elif sid.startswith("S-1-5-21-"):
                acl.flags.add("unresolved_allow_sid")       # fail closed: grant not applied
        for sid in deny_sids:
            token = self.sids.resolve(sid)
            if token:
                acl.deny.add(token)
            else:
                acl.deny.add(FAIL_CLOSED)                     # unknown deny hides the doc from everyone
                acl.flags.add("unresolved_deny_sid")
        if not acl.allow:
            acl.flags.add("no_readers_resolved")
        return acl
