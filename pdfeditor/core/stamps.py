"""Watermarks, headers/footers and Bates numbering.

Each stamp is drawn on a scratch page the size of the displayed page, then placed on the
real page as a form XObject in its own content stream (show_pdf_page). The XObject gets a
/PdfedStamp key, so RemoveStamps can find and drop exactly what this app added, even in a
file saved and reopened later, without touching the original content.

Header/footer text may contain fields, replaced per page:
    {page} page number   {pages} page count   {label} page label   {date} today's date
    {file} file name     {bates} Bates number (prefix + zero-padded number + suffix)
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Sequence

import pymupdf

from .content import PageEdit, content_xrefs, page_resources, tokenize
from .document import Document

Color = tuple[float, float, float]
POSITIONS = ("tl", "tc", "tr", "bl", "bc", "br")  # top/bottom x left/centre/right
FONTS = {  # (family, bold) -> Base-14 font name
    ("Helvetica", False): "helv", ("Helvetica", True): "hebo",
    ("Times", False): "tiro", ("Times", True): "tibo",
    ("Courier", False): "cour", ("Courier", True): "cobo",
}
STAMP_KEY = "PdfedStamp"
FIELDS = ("{page}", "{pages}", "{label}", "{date}", "{file}", "{bates}")


@dataclass
class TextStyle:
    family: str = "Helvetica"
    bold: bool = False
    size: float = 10.0
    color: Color = (0.0, 0.0, 0.0)
    opacity: float = 1.0

    @property
    def fontname(self) -> str:
        return FONTS.get((self.family, self.bold), "helv")


@dataclass
class HeaderFooter:
    texts: dict[str, str] = field(default_factory=dict)  # position -> template
    style: TextStyle = field(default_factory=TextStyle)
    margin_x: float = 36.0  # points from the left/right edges
    margin_y: float = 28.0  # points from the top/bottom edges to the text
    bates_prefix: str = ""
    bates_suffix: str = ""
    bates_start: int = 1
    bates_digits: int = 6
    date_format: str = "%d/%m/%Y"


@dataclass
class Watermark:
    text: str = "CONFIDENTIAL"
    style: TextStyle = field(default_factory=lambda: TextStyle(size=0, color=(0.75, 0.1, 0.1), opacity=0.25, bold=True))
    angle: float = 45.0  # degrees, anticlockwise as seen on the page
    behind: bool = False  # under the page content (hidden by opaque backgrounds such as scans)


def bates_number(hf: HeaderFooter, n: int) -> str:
    return f"{hf.bates_prefix}{n:0{max(hf.bates_digits, 1)}d}{hf.bates_suffix}"


def expand(template: str, *, page: int, pages: int, label: str, file: str, bates: str, date: str) -> str:
    values = {"page": str(page), "pages": str(pages), "label": label, "file": file, "bates": bates, "date": date}
    return re.sub(r"\{(page|pages|label|file|bates|date)\}", lambda m: values[m.group(1)], template)


def _safe(text: str) -> str:
    """Base-14 fonts cover Latin-1 only: replace anything else with '?'."""
    return "".join(c if ord(c) < 256 else "?" for c in text.replace("\n", " "))


def _width(text: str, style: TextStyle, size: float | None = None) -> float:
    return pymupdf.get_text_length(text, fontname=style.fontname, fontsize=size or style.size)


def _place(page: pymupdf.Page, scratch: pymupdf.Document, kind: str, behind: bool) -> None:
    """Put the scratch page on `page` as a marked form XObject, upright as displayed."""
    pdf = page.parent
    page_resources(pdf, page)
    before = set(_xobjects(pdf, page.xref).values())
    rotation = page.rotation
    if rotation:
        page.set_rotation(0)
    try:
        inner = page.show_pdf_page(page.rect, scratch, 0, overlay=not behind, keep_proportion=False, rotate=rotation)
    finally:
        if rotation:
            page.set_rotation(rotation)
    # show_pdf_page wraps the page it returns in a form of its own: mark what the page uses.
    for xref in set(_xobjects(pdf, page.xref).values()) - before:
        pdf.xref_set_key(xref, STAMP_KEY, f"/{kind}")
    pdf.xref_set_key(inner, STAMP_KEY, f"/{kind}")


def _xobjects(pdf: pymupdf.Document, page_xref: int) -> dict[str, int]:
    """The page's /Resources/XObject entries: name -> xref."""
    kind, value = pdf.xref_get_key(page_xref, "Resources/XObject")
    if kind == "xref":
        value = pdf.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "dict":
        return {}
    return {name: int(x) for name, x in re.findall(r"/([^\s/<>\[\]()]+)\s*(\d+)\s+0\s+R", value)}


def _scratch(page: pymupdf.Page) -> tuple[pymupdf.Document, pymupdf.Page]:
    src = pymupdf.open()
    sp = src.new_page(width=page.rect.width, height=page.rect.height)  # displayed size
    return src, sp


class AddHeaderFooter(PageEdit):
    def __init__(self, page_ids: Sequence[int], spec: HeaderFooter, file_name: str = "",
                 today: _dt.date | None = None) -> None:
        super().__init__(page_ids)
        self.spec, self.file_name = spec, file_name
        self.date = (today or _dt.date.today()).strftime(spec.date_format)
        bates = any("{bates}" in t for t in spec.texts.values())
        self.label = "Add Bates Numbers" if bates else "Add Header/Footer"
        self._order: dict[int, int] = {}

    def do(self, doc: Document) -> None:
        if not any(t.strip() for t in self.spec.texts.values()):
            raise ValueError("Enter some header or footer text")
        # Bates numbers follow page order, whatever order the ids were given in.
        ordered = sorted(self.page_ids, key=doc.index_of)
        self._order = {pid: k for k, pid in enumerate(ordered)}
        super().do(doc)

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        s, st = self.spec, self.spec.style
        n = self._order[doc.page_ids[index]]
        ctx = dict(page=index + 1, pages=doc.page_count, label=doc.page_label(index), file=self.file_name,
                   bates=bates_number(s, s.bates_start + n), date=self.date)
        src, sp = _scratch(page)
        w, h = sp.rect.width, sp.rect.height
        drew = False
        for pos, template in s.texts.items():
            text = _safe(expand(template, **ctx)).strip()
            if not text or pos not in POSITIONS:
                continue
            tw = _width(text, st)
            x = {"l": s.margin_x, "c": (w - tw) / 2, "r": w - s.margin_x - tw}[pos[1]]
            y = s.margin_y + st.size * 0.8 if pos[0] == "t" else h - s.margin_y
            sp.insert_text((x, y), text, fontsize=st.size, fontname=st.fontname, color=st.color,
                           fill_opacity=st.opacity)
            drew = True
        if drew:
            _place(page, src, "HeaderFooter", behind=False)
        src.close()
        return drew


class AddWatermark(PageEdit):
    label = "Add Watermark"

    def __init__(self, page_ids: Sequence[int], spec: Watermark) -> None:
        super().__init__(page_ids)
        self.spec = spec

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        s, st = self.spec, self.spec.style
        text = _safe(s.text).strip()
        if not text:
            raise ValueError("Enter the watermark text")
        src, sp = _scratch(page)
        w, h = sp.rect.width, sp.rect.height
        size = st.size
        if not size:  # fit: about 65% of the page along the chosen angle
            import math

            a = math.radians(s.angle % 180)
            span = min(w / max(abs(math.cos(a)), 1e-6), h / max(abs(math.sin(a)), 1e-6))
            size = max(6.0, 0.65 * span / max(_width(text, st, 1.0), 1e-6))
        tw = _width(text, st, size)
        cx, cy = w / 2, h / 2
        # (PyMuPDF's morph matrix turns anticlockwise as seen on the page.)
        sp.insert_text((cx - tw / 2, cy + size * 0.35), text, fontsize=size, fontname=st.fontname, color=st.color,
                       fill_opacity=st.opacity, morph=(pymupdf.Point(cx, cy), pymupdf.Matrix(s.angle)))
        _place(page, src, "Watermark", behind=s.behind)
        src.close()
        return True


def _stamp_names(pdf: pymupdf.Document, page_xref: int, kinds: set[str] | None) -> set[str]:
    """Resource names of the page's stamp XObjects (of the given kinds, or all)."""
    names = set()
    for name, x in _xobjects(pdf, page_xref).items():
        k, v = pdf.xref_get_key(x, STAMP_KEY)
        if k == "name" and (kinds is None or v.lstrip("/") in kinds):
            names.add(name)
    return names


def page_stamps(doc: Document, index: int) -> list[str]:
    """Kinds of stamp on a page ("HeaderFooter", "Watermark")."""
    pdf = doc.pdf
    xref = pdf.page_xref(index)
    out = []
    xobjects = _xobjects(pdf, xref)
    for name in _stamp_names(pdf, xref, None):
        out.append(pdf.xref_get_key(xobjects[name], STAMP_KEY)[1].lstrip("/"))
    return sorted(out)


class RemoveStamps(PageEdit):
    """Remove the headers/footers and/or watermarks this app added."""

    def __init__(self, page_ids: Sequence[int], kinds: set[str] | None = None) -> None:
        super().__init__(page_ids)
        self.kinds = kinds
        self.label = {frozenset({"Watermark"}): "Remove Watermarks",
                      frozenset({"HeaderFooter"}): "Remove Headers/Footers"}.get(frozenset(kinds or ()),
                                                                                 "Remove Headers, Footers and Watermarks")

    def nothing_message(self) -> str:
        return "There are no headers, footers or watermarks added by this app on those pages"

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        pdf = doc.pdf
        names = _stamp_names(pdf, page.xref, self.kinds)
        if not names:
            return False
        streams = content_xrefs(pdf, page.xref)
        keep = []
        for x in streams:
            words = [t for t in tokenize(pdf.xref_stream(x) or b"") if t.kind in ("name", "op")]
            drawn = {t.text[1:] for t in words if t.kind == "name"}
            ops = {t.text for t in words if t.kind == "op"}
            # A stamp stream is just "q [cm] /Name Do Q".
            if drawn and drawn <= names and ops <= {"q", "Q", "cm", "Do"}:
                continue
            keep.append(x)
        if len(keep) == len(streams):
            return False
        pdf.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in keep) + "]")
        page_resources(pdf, page)
        for name in names:
            pdf.xref_set_key(page.xref, f"Resources/XObject/{name}", "null")
        return True


def has_stamps(doc: Document) -> bool:
    return any(page_stamps(doc, i) for i in range(doc.page_count))


__all__ = ["AddHeaderFooter", "AddWatermark", "HeaderFooter", "RemoveStamps", "TextStyle", "Watermark",
           "bates_number", "expand", "has_stamps", "page_stamps"]
