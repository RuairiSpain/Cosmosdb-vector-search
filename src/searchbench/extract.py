"""Text extraction for .docx and .pptx, preserving headings and slide boundaries.

Legacy binary .doc/.ppt files are reported as skipped; convert them upstream (or add a
Document Intelligence pass) and record the count in the run manifest.
"""
from __future__ import annotations

import io
import logging
from typing import Iterable

from .models import Block

log = logging.getLogger(__name__)
SUPPORTED = {"docx", "pptx"}
LEGACY = {"doc", "ppt", "docm", "pptm", "dotx", "potx"}


def extract(extension: str, data: bytes) -> tuple[str, list[Block]]:
    if extension == "docx":
        return _docx(data)
    if extension == "pptx":
        return _pptx(data)
    raise ValueError(f"unsupported extension: {extension}")


# ------------------------------------------------------------------ Word
def _is_heading(style_name: str) -> bool:
    s = (style_name or "").lower()
    return s.startswith(("heading", "título", "titulo", "encabezado")) or s == "title"


def _docx(data: bytes) -> tuple[str, list[Block]]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(data))
    title = (doc.core_properties.title or "").strip()
    blocks: list[Block] = []
    heading, buf = "", []

    def flush():
        text = "\n".join(t for t in buf if t.strip())
        if text.strip():
            blocks.append(Block(locator=f"sección: {heading}" if heading else "sección: (inicio)",
                                heading=heading, text=text))
        buf.clear()

    def body_elements(parent):
        # Content controls (w:sdt, e.g. templates and tables of contents) wrap paragraphs and tables.
        for child in parent.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "sdt":
                for sub in child.iterchildren():
                    if sub.tag.rsplit("}", 1)[-1] == "sdtContent":
                        yield from body_elements(sub)
            else:
                yield tag, child

    for tag, child in body_elements(doc.element.body):
        if tag == "p":
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            if _is_heading(para.style.name if para.style is not None else ""):
                flush()
                heading = text
                if not title:
                    title = text
            else:
                buf.append(text)
        elif tag == "tbl":
            table = Table(child, doc)
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    t = cell.text.strip()
                    if t and (not cells or cells[-1] != t):   # merged cells repeat text
                        cells.append(t)
                if cells:
                    buf.append(" | ".join(cells))
    flush()
    return title, blocks


# ------------------------------------------------------------------ PowerPoint
try:
    from pptx.shapes.group import GroupShape
except ImportError:  # pragma: no cover
    GroupShape = ()


def _shape_text(shape) -> Iterable[str]:
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        t = shape.text_frame.text.strip()
        if t:
            yield t
    if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                yield " | ".join(cells)
    if isinstance(shape, GroupShape):
        for sub in shape.shapes:
            yield from _shape_text(sub)


def _pptx(data: bytes) -> tuple[str, list[Block]]:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    deck_title = (prs.core_properties.title or "").strip()
    blocks: list[Block] = []
    for i, slide in enumerate(prs.slides, start=1):
        slide_title = ""
        if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
            slide_title = slide.shapes.title.text_frame.text.strip()
        parts: list[str] = []
        for shape in slide.shapes:
            for t in _shape_text(shape):
                if t != slide_title:
                    parts.append(t)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ""
            if notes:
                parts.append(f"Notas: {notes}")
        text = "\n".join(parts)
        if slide_title or text:
            blocks.append(Block(locator=f"diapositiva {i}", heading=slide_title, text=text))
        if not deck_title and slide_title:
            deck_title = slide_title
    return deck_title, blocks
