from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable

from .config import ORG_ALL


def stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:32]


def chunk_id(doc_id: str, ordinal: int) -> str:
    return f"{doc_id}-{ordinal:05d}"


def doc_of_chunk(chunk_id_or_label: str) -> str:
    """Document id for a chunk id (``<doc_id>-00012``) or a doc-level label (``doc:<doc_id>``)."""
    if chunk_id_or_label.startswith("doc:"):
        return chunk_id_or_label[4:]
    return chunk_id_or_label.rsplit("-", 1)[0]


@dataclass
class Acl:
    """Effective read permissions for one document, as principal tokens.

    Tokens: ``u:<entra-object-id>``, ``g:<entra-group-id>`` and ``org:all`` (every employee).
    ``deny`` wins over ``allow``. ``flags`` records anything the model could not express.
    """
    allow: set[str] = field(default_factory=set)
    deny: set[str] = field(default_factory=set)
    flags: set[str] = field(default_factory=set)

    def visible_to(self, principals: set[str]) -> bool:
        return bool(self.allow & principals) and not (self.deny & principals)

    @property
    def native_expressible(self) -> bool:
        """AI Search native permission filters are allow-only lists of users and groups."""
        return not self.deny and ORG_ALL not in self.allow and bool(self.allow)

    def same_grants(self, other: "Acl") -> bool:
        return self.allow == other.allow and self.deny == other.deny

    def to_dict(self) -> dict:
        return {"allow": sorted(self.allow), "deny": sorted(self.deny), "flags": sorted(self.flags)}

    @classmethod
    def from_dict(cls, d: dict) -> "Acl":
        return cls(set(d.get("allow", [])), set(d.get("deny", [])), set(d.get("flags", [])))


@dataclass
class SourceDoc:
    source: str            # "sharepoint" | "azurefiles"
    doc_id: str
    name: str
    path: str
    url: str
    modified: str          # ISO-8601
    size: int
    fetch: Callable[[], bytes]
    acl: Acl | None = None
    acl_loader: Callable[[], Acl] | None = None
    # Content version (SharePoint cTag, Azure Files last-write time): unchanged -> no re-embedding.
    version: str = ""
    # Location in the source, used by the independent access audit (T-SEC-2/3).
    ref: dict = field(default_factory=dict)
    deleted: bool = False  # tombstone from an incremental enumeration

    @property
    def extension(self) -> str:
        return self.name.rsplit(".", 1)[-1].lower() if "." in self.name else ""

    def load_acl(self) -> Acl:
        return self.acl_loader() if self.acl_loader else (self.acl or Acl(flags={"no_acl_loaded"}))


@dataclass
class Block:
    """A logical unit extracted from a file: a slide, or a run of paragraphs under one heading."""
    locator: str           # "diapositiva 4" | "sección: Objetivos"
    heading: str
    text: str


@dataclass
class Chunk:
    id: str
    doc_id: str
    source: str
    title: str
    path: str
    url: str
    locator: str
    ordinal: int
    text: str
    text_norm: str
    modified: str
    acl: Acl
    vector: list[float] | None = None
