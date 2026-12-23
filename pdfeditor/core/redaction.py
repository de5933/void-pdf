"""Redaction: mark areas (Redact annotations), review them, then apply.

Marks are ordinary Redact annotations, so they can be moved, resized and deleted like any
other annotation before they are applied. Applying removes everything under the marks for
good: text, the covered parts of images (blacked out pixels) and vector graphics, plus any
annotation, link or form field that overlaps a mark (their text could otherwise leak what
was redacted). The areas are filled black. ApplyRedactions is a PageEdit, so it can be
undone until the file is saved and closed.
"""

from __future__ import annotations

from typing import Sequence

import pymupdf

from .annotations import AddAnnotation, AnnotSpec
from .commands import MacroCommand
from .content import PageEdit
from .document import Document

RectT = tuple[float, float, float, float]


def redaction_counts(doc: Document) -> dict[int, int]:
    """Page index -> number of redaction marks, for pages that have any."""
    out = {}
    for i in range(doc.page_count):
        page = doc.pdf[i]
        n = sum(1 for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT]))
        if n:
            out[i] = n
    return out


def mark_areas(doc: Document, areas: Sequence[tuple[int, RectT]], label: str = "Mark for Redaction") -> MacroCommand:
    """One undo step adding a redaction mark for each (page index, displayed rect)."""
    ids = doc.page_ids
    cmds = [AddAnnotation(ids[i], AnnotSpec("redact", rect=tuple(r))) for i, r in areas]
    return MacroCommand(label, cmds)


def search_areas(doc: Document, text: str, pages: Sequence[int] | None = None) -> list[tuple[int, RectT]]:
    """Every occurrence of `text` (displayed rects), for 'mark all for redaction'."""
    out = []
    for i in pages if pages is not None else range(doc.page_count):
        out += [(i, r) for r in doc.search_page(i, text)]
    return out


def _overlaps(a: pymupdf.Rect, areas: list[pymupdf.Rect]) -> bool:
    return any(not (a & r).is_empty for r in areas)


class ApplyRedactions(PageEdit):
    label = "Apply Redactions"
    catalog_keys = ("AcroForm/Fields",)  # form fields under a mark are deleted

    def __init__(self, page_ids: Sequence[int]) -> None:
        super().__init__(page_ids)

    def nothing_message(self) -> str:
        return "There are no redaction marks to apply"

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        areas = [pymupdf.Rect(a.rect) for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]
        if not areas:
            return False
        # Other annotations, links and form fields over a marked area go too.
        for a in list(page.annots()):
            if a.type[0] != pymupdf.PDF_ANNOT_REDACT and _overlaps(a.rect, areas):
                page.delete_annot(a)
        for link in page.get_links():
            if _overlaps(pymupdf.Rect(link["from"]) * page.derotation_matrix, areas):
                page.delete_link(link)
        for w in list(page.widgets()):
            if _overlaps(w.rect, areas):
                page.delete_widget(w)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        return True
