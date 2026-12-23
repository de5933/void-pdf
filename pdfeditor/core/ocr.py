"""OCR: give scanned pages an invisible, searchable text layer.

MuPDF has Tesseract built in; it only needs `<lang>.traineddata` files. The work is split
so the slow part can run in worker processes:

1. `render_page` (main thread): the page as an upright pixmap, as plain picklable data.
2. `recognize` (any process): Tesseract on that image, returning a one-page PDF that holds
   only invisible text (the image it was made from is stripped).
3. `AddTextLayer` (undoable command): stamps those text layers onto the pages. The pages
   look exactly the same; their text becomes searchable, selectable and copyable.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import pymupdf

from .commands import Command
from .document import Document

DEFAULT_DPI = 300
_DO_OPERATOR = re.compile(rb"/[^\s/<>\[\]()]+\s+Do\b")


@dataclass(frozen=True)
class PageImage:
    """An upright page render, as plain data so it can be sent to a worker process."""

    width: int
    height: int
    samples: bytes
    dpi: int


def available_languages(tessdata: str | os.PathLike) -> list[str]:
    """Language codes ("eng", "deu", ...) with a traineddata file in `tessdata`."""
    folder = Path(tessdata)
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.traineddata") if p.stem != "osd")


def page_has_text(doc: Document, index: int) -> bool:
    return bool(doc.pdf[index].get_text("text").strip())


def looks_scanned(doc: Document, sample: int = 3) -> bool:
    """True if the first few pages have images but no text (a typical scan)."""
    for i in range(min(sample, doc.page_count)):
        page = doc.pdf[i]
        if page.get_text("text").strip() or not page.get_images():
            return False
    return doc.page_count > 0


def render_page(doc: Document, index: int, dpi: int = DEFAULT_DPI) -> PageImage:
    """Render the page upright (ignoring its /Rotate) so the text layer can be placed in
    unrotated page space, exactly like the page content itself."""
    page = doc.pdf[index]
    zoom = dpi / 72
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom).prerotate(-page.rotation),
                          colorspace=pymupdf.csRGB, alpha=False, annots=False)
    return PageImage(pix.width, pix.height, bytes(pix.samples), dpi)


def render_region(doc: Document, index: int, rect: Sequence[float], dpi: int = DEFAULT_DPI,
                  annots: bool = True) -> tuple[PageImage, tuple[float, float, float, float, int]]:
    """Render part of a page (`rect` in displayed coordinates, e.g. a picture on it) as it
    appears on screen, with annotations so placed images are included. Returns the image and
    where its text layer goes: the area in unrotated page space plus the page rotation
    (see AddTextLayer `regions`)."""
    page = doc.pdf[index]
    clip = pymupdf.Rect(rect) & page.rect
    if clip.is_empty:
        raise ValueError("That area is outside the page.")
    zoom = dpi / 72
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, colorspace=pymupdf.csRGB,
                          alpha=False, annots=annots)
    area = clip * page.derotation_matrix
    return PageImage(pix.width, pix.height, bytes(pix.samples), dpi), (*area, page.rotation)


def recognize(image: PageImage, language: str, tessdata: str) -> bytes | None:
    """Run Tesseract on a page image. Returns a one-page PDF containing only the invisible
    text layer, or None if no text was found. Safe to call in a worker process."""
    import numpy as np

    gray = remove_lines(_grayscale(image), image.dpi)
    # RGB, not grey: MuPDF's OCR silently finds nothing in a greyscale pixmap.
    rgb = np.repeat(gray[:, :, None], 3, axis=2)
    pix = pymupdf.Pixmap(pymupdf.csRGB, image.width, image.height, rgb.tobytes(), False)
    pix.set_dpi(image.dpi, image.dpi)
    ocr = pymupdf.open("pdf", pix.pdfocr_tobytes(compress=True, language=language, tessdata=tessdata))
    try:
        page = ocr[0]
        if not page.get_text("text").strip():
            return None
        # Drop the scanned image Tesseract drew under its text: the original page already
        # shows it, and copying it would double the file size.
        for xref in page.get_contents():
            ocr.update_stream(xref, _DO_OPERATOR.sub(b"", ocr.xref_stream(xref)))
        ocr.xref_set_key(page.xref, "Resources/XObject", "<<>>")
        return ocr.tobytes(garbage=2, deflate=True)
    finally:
        ocr.close()


def _grayscale(image: PageImage):
    import numpy as np

    rgb = np.frombuffer(image.samples, np.uint8).reshape(image.height, image.width, 3)
    return (rgb @ np.array([0.299, 0.587, 0.114])).astype(np.uint8)


def remove_lines(gray, dpi: int):
    """Erase long, thin horizontal and vertical lines (table rules, form boxes, underlines).

    Tesseract's layout analysis treats ruled tables as pictures and skips the text inside
    them entirely, so a scanned invoice would come out blank. Strokes are only erased where
    they are long in one direction and thin in the other, so letters (even large bold
    headings) survive; the page itself is untouched, this is only the image Tesseract sees.
    """
    dark = gray < 160
    long_run = max(int(dpi * 0.3), 20)  # ~0.3 inch: longer than any letter stroke
    thin = max(int(dpi * 0.035), 3)  # ~2.5 pt: thicker strokes are lettering
    horiz = _run_lengths(dark)
    vert = _run_lengths(dark.T).T
    erase = ((horiz >= long_run) & (vert <= thin)) | ((vert >= long_run) & (horiz <= thin))
    if not erase.any():
        return gray
    out = gray.copy()
    out[erase] = 255
    return out


def _run_lengths(mask):
    """For each True pixel, the length of the horizontal run of True pixels containing it."""
    import numpy as np

    h, w = mask.shape
    padded = np.zeros((h, w + 2), np.int8)
    padded[:, 1:-1] = mask
    edges = np.diff(padded, axis=1).ravel()  # grid of h x (w + 1)
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1)
    lengths = ends - starts
    out = np.zeros(h * (w + 1), np.int32)
    if lengths.size:
        offsets = np.arange(lengths.sum()) - np.repeat(np.cumsum(lengths) - lengths, lengths)
        out[np.repeat(starts, lengths) + offsets] = np.repeat(lengths, lengths)
    return out.reshape(h, w + 1)[:, :w]


class AddTextLayer(Command):
    """Overlay OCR text layers (from `recognize`) on pages. Undo restores each page's
    /Contents and /Resources exactly, so the page is byte-for-byte as before.

    A layer covers the whole page, or with `regions` just an area of it (as render_region
    returns), for text recognised in one picture."""

    def __init__(self, layers: dict[int, bytes], language: str = "",
                 regions: dict[int, tuple[float, float, float, float, int]] | None = None) -> None:
        # Keyed by page index at construction; resolved to stable page ids in do().
        self.layers = dict(layers)
        self.regions = dict(regions or {})
        self._by_id: dict[int, tuple[bytes, tuple | None]] | None = None
        self._saved: dict[int, dict[str, tuple[str, str]]] = {}
        n = len(layers)
        self.label = "Recognize Text in Image" if self.regions else f"Recognize Text ({n} page{'s' if n != 1 else ''})"

    def do(self, doc: Document) -> None:
        if self._by_id is None:
            ids = doc.page_ids
            self._by_id = {ids[i]: (data, self.regions.get(i)) for i, data in self.layers.items()}
        changed = []
        self._saved = {}
        for pid, (data, region) in self._by_id.items():
            index = doc.index_of(pid)
            page = doc.pdf[index]
            self._saved[pid] = {k: doc.pdf.xref_get_key(page.xref, k) for k in ("Contents", "Resources")}
            _private_resources(doc.pdf, page)
            layer = pymupdf.open("pdf", data)
            try:
                rotation = page.rotation
                if rotation:
                    page.set_rotation(0)  # place the layer in unrotated page space
                if region:  # recognised upright as displayed: turn it back into page space
                    page.show_pdf_page(pymupdf.Rect(region[:4]), layer, 0, overlay=True,
                                       keep_proportion=False, rotate=region[4])
                else:
                    page.show_pdf_page(page.rect, layer, 0, overlay=True)
                if rotation:
                    page.set_rotation(rotation)
            finally:
                layer.close()
            changed.append(index)
        doc.notify_content_changed(sorted(changed))

    def undo(self, doc: Document) -> None:
        changed = []
        for pid, keys in self._saved.items():
            index = doc.index_of(pid)
            xref = doc.pdf[index].xref
            for key, (kind, value) in keys.items():
                doc.pdf.xref_set_key(xref, key, "null" if kind == "null" else value)
            changed.append(index)
        doc.notify_content_changed(sorted(changed))


def _private_resources(pdf: pymupdf.Document, page: pymupdf.Page) -> None:
    """Give the page its own direct /Resources dict (and /XObject sub-dict).

    show_pdf_page adds the layer to the page's resources in place. Those are often shared
    between pages or inherited from the page tree, and undo could not take the addition
    back out of a shared object, so the page gets a private copy first (undo then just
    restores the original /Resources value).
    """
    kind, value = pdf.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        source = pdf.xref_object(int(value.split()[0]), compressed=True)
    elif kind == "dict":
        source = value
    else:  # inherited from a parent /Pages node (or missing)
        source = _inherited_resources(pdf, page.xref) or "<<>>"
    pdf.xref_set_key(page.xref, "Resources", source)
    kind, value = pdf.xref_get_key(page.xref, "Resources/XObject")
    if kind == "xref":
        pdf.xref_set_key(page.xref, "Resources/XObject", pdf.xref_object(int(value.split()[0]), compressed=True))


def _inherited_resources(pdf: pymupdf.Document, xref: int) -> str | None:
    seen = set()
    while xref not in seen:
        seen.add(xref)
        kind, value = pdf.xref_get_key(xref, "Parent")
        if kind != "xref":
            return None
        xref = int(value.split()[0])
        kind, value = pdf.xref_get_key(xref, "Resources")
        if kind == "xref":
            return pdf.xref_object(int(value.split()[0]), compressed=True)
        if kind == "dict":
            return value
    return None


def pages_to_ocr(doc: Document, indices: Sequence[int], skip_with_text: bool) -> list[int]:
    return [i for i in indices if not (skip_with_text and page_has_text(doc, i))]
