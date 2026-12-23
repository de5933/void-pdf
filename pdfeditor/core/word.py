"""Export to Word (.docx) with pdf2docx, which rebuilds paragraphs, tables and images.

Before converting, a copy of the chosen pages is prepared:
- annotations (highlights, text boxes, drawings, signatures) are baked into the page
  content so they appear in the Word file;
- pages that are scans with an OCR text layer are rebuilt as plain text pages: pdf2docx
  ignores invisible text, so it would otherwise produce just a picture of the page.
"""

from __future__ import annotations

import logging
import os
import re
import statistics
import tempfile
from pathlib import Path
from typing import Callable, Sequence

import pymupdf

Report = Callable[[float], None]


def is_ocr_scan(page: pymupdf.Page) -> bool:
    """A scanned page whose only text is an invisible (OCR) layer."""
    spans = page.get_texttrace()
    return bool(spans) and all(s["type"] == 3 for s in spans) and bool(page.get_images())


def is_scan_without_text(page: pymupdf.Page) -> bool:
    return not page.get_text("text").strip() and bool(page.get_images())


def _ocr_lines(page: pymupdf.Page) -> list[tuple[tuple[float, float], str, float, float]]:
    """(origin, text, font size, width) per text line, words joined with spaces."""
    lines = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            text = " ".join(s["text"].strip() for s in spans)
            x0, y0, x1, y1 = line["bbox"]
            # Skip specks: fragments of erased table rules read as "|" or "_".
            if not text or y1 - y0 < 3 or not any(c.isalnum() for c in text):
                continue
            lines.append((spans[0]["origin"], text, statistics.median(s["size"] for s in spans), x1 - x0))
    return lines


def _rebuild_as_text(pdf: pymupdf.Document, index: int) -> None:
    """Replace an OCR'd scan with a page holding just its recognised text, in a normal
    font at the same positions (the scan image is dropped)."""
    page = pdf[index]
    rotation = page.rotation
    unrotated = page.rect * page.derotation_matrix  # text coords are unrotated
    lines = _ocr_lines(page)
    pdf.delete_page(index)
    new = pdf.new_page(pno=index, width=abs(unrotated.width), height=abs(unrotated.height))
    if lines:
        # OCR font sizes jitter (a lone "1" can measure 7 pt next to 10 pt words), which
        # makes pdf2docx split table rows; snap sizes near the page's typical size to it.
        typical = statistics.median(size for _o, _t, size, _w in lines)
        for origin, text, size, width in lines:
            if 0.7 * typical <= size <= 1.3 * typical:
                size = typical
            size = round(size, 1)
            natural = pymupdf.get_text_length(text, "helv", size)
            if len(text) > 3 and natural > width * 1.15:  # keep long lines inside their column
                size = max(4.0, size * width * 1.15 / natural)
            new.insert_text(origin, text, fontsize=size, fontname="helv")
    if rotation:
        new.set_rotation(rotation)


def prepare_for_word(pdf: pymupdf.Document, pages: Sequence[int], include_annotations: bool = True) -> bytes:
    """The chosen pages as a PDF that converts well (see module docstring)."""
    copy = pymupdf.open("pdf", pdf.tobytes(garbage=0))
    try:
        copy.select(list(pages))
        if include_annotations:
            copy.bake(annots=True, widgets=True)
        else:  # pdf2docx picks up annotation text otherwise
            for page in copy:
                while page.first_annot is not None:
                    page.delete_annot(page.first_annot)
        for i in range(copy.page_count):
            if is_ocr_scan(copy[i]):
                _rebuild_as_text(copy, i)
        return copy.tobytes(garbage=2, deflate=True)
    finally:
        copy.close()


class _ProgressHandler(logging.Handler):
    """pdf2docx logs "(i/n) Page i" while parsing, then again while creating pages."""

    PAGE = re.compile(r"\((\d+)/(\d+)\)")

    def __init__(self, report: Report) -> None:
        super().__init__(logging.INFO)
        self.report = report
        self.phase = 0  # 0 parsing, 1 creating

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if "Creating pages" in msg:
            self.phase = 1
        m = self.PAGE.search(msg)
        if m:
            done, total = int(m.group(1)), int(m.group(2))
            self.report((self.phase + done / total) / 2)


def pdf_to_docx(pdf_bytes: bytes, out_path: str | os.PathLike, report: Report | None = None) -> Path:
    """Convert a prepared PDF (see prepare_for_word) to .docx at `out_path`. Writes a temp
    file first, then moves it into place. Slow for long documents: run in a worker."""
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # pdf2docx imports the deprecated `fitz` name
        from pdf2docx import Converter

    handler = _ProgressHandler(report) if report else None
    target = Path(out_path).resolve()
    fd, tmp = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".docx", dir=target.parent)
    os.close(fd)
    previous_level = logging.getLogger().level
    try:
        logging.getLogger().setLevel(logging.INFO if handler else logging.WARNING)
        if handler:
            logging.getLogger().addHandler(handler)
        converter = Converter(stream=pdf_bytes)
        try:
            converter.convert(tmp)
        finally:
            converter.close()
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    finally:
        if handler:
            logging.getLogger().removeHandler(handler)
        logging.getLogger().setLevel(previous_level)
    if report:
        report(1.0)
    return target
