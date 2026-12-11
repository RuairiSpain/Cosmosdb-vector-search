"""Heading-aware chunking (Word) and slide-per-chunk (PowerPoint), shared by both engines."""
from __future__ import annotations

import logging
import os
import re
from functools import lru_cache

from .models import Acl, Block, Chunk, chunk_id
from .textnorm import normalise

log = logging.getLogger(__name__)
_SENT = re.compile(r"(?<=[\.\!\?\;:])\s+|\n+")


@lru_cache(maxsize=1)
def _encoder():
    """cl100k_base is the tokenizer of text-embedding-3-*. The Docker image pre-downloads it.

    A silent fallback would change chunk boundaries between runs and break the freeze rule, so the
    approximate counter is only used when SEARCHBENCH_APPROX_TOKENS=1 (unit tests)."""
    try:
        import tiktoken
        return tiktoken.get_encoding("cl100k_base")
    except Exception as exc:
        if os.getenv("SEARCHBENCH_APPROX_TOKENS") == "1":
            log.warning("tiktoken unavailable (%s); using len/4 approximation", exc)
            return None
        raise RuntimeError("tiktoken cl100k_base is required (set SEARCHBENCH_APPROX_TOKENS=1 only "
                           "for tests)") from exc


def tokenizer_name() -> str:
    return "cl100k_base" if _encoder() else "approx_len/4"


def count_tokens(text: str) -> int:
    enc = _encoder()
    return len(enc.encode(text)) if enc else max(1, len(text) // 4)


def _split_long(text: str, max_tokens: int, overlap: int) -> list[str]:
    sentences = [s for s in _SENT.split(text) if s and s.strip()]
    out, cur, cur_tokens = [], [], 0
    for s in sentences:
        t = count_tokens(s)
        if t > max_tokens:  # pathological sentence (e.g. a giant table row): hard wrap by words
            if cur:  # flush what came before so the output stays in document order
                out.append(" ".join(cur))
                cur, cur_tokens = [], 0
            words = s.split()
            step = max(1, int(len(words) * max_tokens / t))
            for i in range(0, len(words), step):
                out.append(" ".join(words[i:i + step]))
            continue
        if cur and cur_tokens + t > max_tokens:
            out.append(" ".join(cur))
            # carry overlap from the tail of the previous chunk
            tail, tail_tokens = [], 0
            for prev in reversed(cur):
                tail_tokens += count_tokens(prev)
                if tail_tokens > overlap:
                    break
                tail.insert(0, prev)
            cur, cur_tokens = tail, sum(count_tokens(x) for x in tail)
        cur.append(s)
        cur_tokens += t
    if cur:
        out.append(" ".join(cur))
    return out


def chunk_document(*, doc_id: str, source: str, name: str, path: str, url: str, modified: str,
                   title: str, blocks: list[Block], acl: Acl, kind: str,
                   max_tokens: int = 512, overlap: int = 64) -> list[Chunk]:
    title = title or name
    pieces: list[tuple[str, str, str]] = []  # (locator, heading, text)
    if kind == "pptx":
        for b in blocks:   # one slide = one chunk unless the slide is very long
            body = f"{b.heading}\n{b.text}".strip()
            parts = _split_long(body, max_tokens, overlap) if count_tokens(body) > max_tokens else [body]
            pieces += [(b.locator, b.heading, p) for p in parts]
    else:
        buf_loc, buf_head, buf = None, "", []
        for b in blocks:   # merge small sections under the same heading path up to max_tokens
            if count_tokens(b.text) > max_tokens:
                if buf:
                    pieces.append((buf_loc, buf_head, "\n".join(buf)))
                    buf, buf_loc = [], None
                pieces += [(b.locator, b.heading, p) for p in _split_long(b.text, max_tokens, overlap)]
                continue
            candidate = "\n".join(buf + [b.text])
            if buf and count_tokens(candidate) > max_tokens:
                pieces.append((buf_loc, buf_head, "\n".join(buf)))
                buf, buf_loc = [], None
            if buf_loc is None:
                buf_loc, buf_head = b.locator, b.heading
            buf.append(f"{b.heading}\n{b.text}" if b.heading and b.heading != buf_head else b.text)
        if buf:
            pieces.append((buf_loc, buf_head, "\n".join(buf)))

    chunks = []
    for i, (locator, heading, text) in enumerate(pieces):
        # Context header is embedded AND indexed identically in both engines.
        header = f"Documento: {title}" + (f" | {heading}" if heading else "")
        full = f"{header}\n{text}".strip()
        chunks.append(Chunk(
            id=chunk_id(doc_id, i), doc_id=doc_id, source=source, title=title, path=path, url=url,
            locator=locator, ordinal=i, text=full, text_norm=normalise(full), modified=modified, acl=acl))
    return chunks
