"""Saved signature images, and flattening signature annotations into page content."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Callable

import pymupdf

from .annotations import IMAGE_PREFIX, SIGNATURE_PREFIX, _annot_by_nm, _annots_array, _write_annots_array
from .commands import Command
from .document import Document


class SignatureStore:
    """PNG files in a folder (on Windows: %APPDATA%\\PDFEditor\\signatures)."""

    def __init__(self, folder: str | os.PathLike) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def list(self) -> list[Path]:
        """Newest first."""
        return sorted(self.folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)

    def add(self, data: bytes) -> Path:
        """Store image bytes (any format PyMuPDF can read) as PNG, keeping transparency."""
        try:
            pix = pymupdf.Pixmap(data)
        except Exception as e:  # PyMuPDF raises various types for unreadable images
            raise ValueError(f"Not a readable image: {e}") from e
        if pix.colorspace is None or pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        path = self.folder / f"signature-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.png"
        path.write_bytes(pix.tobytes("png"))
        return path

    def delete(self, path: str | os.PathLike) -> None:
        path = Path(path)
        if path.parent.resolve() != self.folder.resolve():
            raise ValueError("Not a stored signature")
        path.unlink(missing_ok=True)


def image_size(data: bytes) -> tuple[int, int]:
    pix = pymupdf.Pixmap(data)
    return pix.width, pix.height


def fit_signature(data: bytes, center: tuple[float, float], width: float = 160.0,
                  bounds: tuple[float, float] | None = None) -> tuple[float, float, float, float]:
    """Displayed-coords rect of the given width, keeping the image's aspect, centred on a point."""
    w, h = image_size(data)
    height = width * h / w
    cx, cy = center
    x0, y0 = cx - width / 2, cy - height / 2
    if bounds:  # keep it on the page
        x0 = min(max(x0, 0), max(bounds[0] - width, 0))
        y0 = min(max(y0, 0), max(bounds[1] - height, 0))
    return (x0, y0, x0 + width, y0 + height)


def _is_signature(pdf: pymupdf.Document, xref: int) -> bool:
    """Our signature or placed-image stamps (both flattened by the save option)."""
    kind, value = pdf.xref_get_key(xref, "NM")
    return kind == "string" and value.startswith((SIGNATURE_PREFIX, IMAGE_PREFIX))


def _bake_only(pdf: pymupdf.Document, keep: Callable[[int], bool]) -> int:
    """Burn the annotations for which keep(xref) is true into their pages' content; the
    others stay live. MuPDF's bake() works on every annotation, so the others are taken
    off their pages' /Annots for the duration and put back afterwards."""
    kept: list[tuple[int, list[int]]] = []
    count = 0
    for i in range(pdf.page_count):
        page_xref = pdf.page_xref(i)
        arr = _annots_array(pdf, page_xref)
        if not arr:
            continue
        chosen = [x for x in arr if keep(x)]
        count += len(chosen)
        kept.append((page_xref, [x for x in arr if x not in chosen]))
        _write_annots_array(pdf, page_xref, chosen)
    if count:
        pdf.bake(annots=True, widgets=False)
    for page_xref, others in kept:
        _write_annots_array(pdf, page_xref, others)
    return count


def flatten_signatures(pdf: pymupdf.Document) -> int:
    """Burn signature and placed-image annotations into page content; other annotations
    stay live. Meant for the throwaway copy Document.save() writes, never the live document."""
    return _bake_only(pdf, lambda xref: _is_signature(pdf, xref))


class FlattenAnnotation(Command):
    """Make one annotation part of the page content (e.g. a placed image before its text is
    recognised, so the text can't be separated from it). Undo restores the page's
    /Contents, /Resources and /Annots exactly."""

    label = "Fix Image to Page"

    def __init__(self, page_id: int, nm: str) -> None:
        self.page_id, self.nm = page_id, nm
        self._saved: dict[str, tuple[str, str]] = {}

    def do(self, doc: Document) -> None:
        from .ocr import _private_resources

        index = doc.index_of(self.page_id)
        page = doc.pdf[index]
        target = _annot_by_nm(page, self.nm).xref
        self._saved = {k: doc.pdf.xref_get_key(page.xref, k) for k in ("Contents", "Resources", "Annots")}
        _private_resources(doc.pdf, page)  # bake adds to /Resources in place
        _bake_only(doc.pdf, lambda xref: xref == target)
        doc.pdf.reload_page(page)  # MuPDF caches the page's annotation list
        doc.notify_content_changed([index])

    def undo(self, doc: Document) -> None:
        index = doc.index_of(self.page_id)
        page = doc.pdf[index]
        for key, (kind, value) in self._saved.items():
            doc.pdf.xref_set_key(page.xref, key, "null" if kind == "null" else value)
        doc.pdf.reload_page(page)
        doc.notify_content_changed([index])
