from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable


def stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:32]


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

    @property
    def extension(self) -> str:
        return self.name.rsplit(".", 1)[-1].lower() if "." in self.name else ""


@dataclass
class Block:
    """A logical unit extracted from a file: a slide, or a run of paragraphs under one heading."""
    locator: str           # "slide 4" | "sección: Objetivos"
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
