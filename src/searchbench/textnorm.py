"""Spanish text normalisation used for the Cosmos DB ``text_norm`` field (config C1b) and query terms.

Cosmos DB full-text search for es-ES is in preview without stopword removal, so we index a second
field with accents folded and stopwords removed, and send normalised terms to FullTextScore.
"""
from __future__ import annotations

import re
import unicodedata

SPANISH_STOPWORDS = frozenset("""
a al algo algunas algunos ante antes como con contra cual cuales cuando de del desde donde dos e el
ella ellas ellos en entre era eran es esa esas ese eso esos esta estaba estado estan estar este esto
estos fue fueron ha habia han hasta hay la las le les lo los mas me mi mis mucho muy nada ni no nos
nosotros o os otra otras otro otros para pero poco por porque que quien quienes se sea segun ser si
sin sobre son su sus tambien tanto te tiene tienen todo todos tu tus un una unas uno unos y ya yo
cual cuál qué cómo dónde cuándo quién
""".split())

_TOKEN = re.compile(r"[\w\-/\.]+", re.UNICODE)


def fold(text: str) -> str:
    """Lowercase and strip diacritics (ñ is kept as n, matching the analyser behaviour we test)."""
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    return [t.strip(".-/") for t in _TOKEN.findall(text) if t.strip(".-/")]


def normalise(text: str) -> str:
    return " ".join(t for t in tokens(fold(text)) if t not in SPANISH_STOPWORDS and len(t) > 1)


def query_terms(text: str, *, normalised: bool, limit: int = 24) -> list[str]:
    """Terms for Cosmos DB FullTextScore. Raw mode keeps every token (mirrors a naive client)."""
    if normalised:
        terms = normalise(text).split()
    else:
        terms = [t.lower() for t in tokens(text)]
    seen: list[str] = []
    for t in terms:
        if t not in seen:
            seen.append(t)
    return seen[:limit]
