"""Config names: a base config (see cosmos.CONFIGS / aisearch.CONFIGS) plus optional suffixes:
  -native  AI Search native permission filtering with the persona's token (A3-native, A4-native)
  -noacl   no permission predicate at all: measures the cost of the ACL clause (T-SEC-4).
           Results leak by design and are excluded from the leakage gate H4.
"""
from __future__ import annotations

from ..config import Settings
from . import aisearch, cosmos
from .base import Result

ALL = list(cosmos.CONFIGS) + list(aisearch.CONFIGS)
VECTOR_ONLY = cosmos.VECTOR_ONLY | aisearch.VECTOR_ONLY
EXACT = {cosmos.EXACT, aisearch.EXACT}


def base_name(name: str) -> str:
    return name.removesuffix("-noacl").removesuffix("-native")


def is_noacl(name: str) -> bool:
    return name.endswith("-noacl")


def engine(name: str) -> str:
    return "cosmos" if base_name(name) in cosmos.CONFIGS else "search"


class _NoAcl:
    def __init__(self, inner, name: str):
        self.inner, self.name = inner, name

    def search(self, query_text, vector, principals, k, **kw) -> Result:
        return self.inner.search(query_text, vector, None, k, **kw)


def make(settings: Settings, name: str, max_retries: int = 8):
    noacl = is_noacl(name)
    core = name.removesuffix("-noacl")
    native = core.endswith("-native")
    base = core.removesuffix("-native")
    if native and noacl:
        raise KeyError("-native and -noacl cannot be combined")
    if base in cosmos.CONFIGS and not native:
        r = cosmos.CosmosRetriever(settings, base)
    elif base in aisearch.CONFIGS:
        r = aisearch.SearchRetriever(settings, base, "native" if native else "filter", max_retries=max_retries)
    else:
        raise KeyError(f"unknown config {name}; choose from {ALL} (+ '-native' for AI Search, '-noacl')")
    return _NoAcl(r, name) if noacl else r
