from __future__ import annotations

from ..config import Settings
from . import aisearch, cosmos

ALL = list(cosmos.CONFIGS) + list(aisearch.CONFIGS)


def make(settings: Settings, name: str):
    native = name.endswith("-native")
    base = name.removesuffix("-native")
    if base in cosmos.CONFIGS:
        return cosmos.CosmosRetriever(settings, base)
    if base in aisearch.CONFIGS:
        return aisearch.SearchRetriever(settings, base, "native" if native else "filter")
    raise KeyError(f"unknown config {name}; choose from {ALL} (+ '-native' for AI Search)")
