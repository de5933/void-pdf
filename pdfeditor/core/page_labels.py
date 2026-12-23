"""Page labels: the page "numbers" a PDF shows (i, ii, iii for a preface, then 1, 2, 3...).

A label scheme is a list of ranges, each starting at a page with a numbering style, an
optional prefix and a first number. Labels are kept in the catalog's /PageLabels number
tree; SetPageLabels replaces it, and undo restores the previous value exactly.
"""

from __future__ import annotations

from dataclasses import dataclass

from .commands import Command
from .document import Document

STYLES = {  # PDF style code -> description
    "D": "1, 2, 3",
    "r": "i, ii, iii",
    "R": "I, II, III",
    "a": "a, b, c",
    "A": "A, B, C",
    "": "No number (prefix only)",
}


@dataclass(frozen=True)
class LabelRange:
    start: int  # first page of the range (0-based)
    style: str = "D"  # one of STYLES
    prefix: str = ""
    first: int = 1  # number of the range's first page


def _roman(n: int) -> str:
    out = []
    for value, digits in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
                          (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= value:
            out.append(digits)
            n -= value
    return "".join(out)


def _letters(n: int) -> str:
    """PDF letter numbering: a..z, then aa..zz, aaa.. (the letter repeated)."""
    return chr(ord("a") + (n - 1) % 26) * ((n - 1) // 26 + 1)


def format_number(style: str, n: int) -> str:
    if style == "D":
        return str(n)
    if style in ("r", "R"):
        s = _roman(max(n, 1))
        return s.upper() if style == "R" else s
    if style in ("a", "A"):
        s = _letters(max(n, 1))
        return s.upper() if style == "A" else s
    return ""


def get_label_ranges(doc: Document) -> list[LabelRange]:
    try:
        raw = doc.pdf.get_page_labels()
    except Exception:  # a malformed number tree: treat as no labels
        return []
    out = []
    for r in raw:
        style = r.get("style") or ""
        out.append(LabelRange(int(r.get("startpage", 0)), style if style in STYLES else "D",
                              r.get("prefix") or "", int(r.get("firstpagenum") or 1)))
    return sorted(out, key=lambda r: r.start)


def page_labels(doc: Document, ranges: list[LabelRange] | None = None) -> list[str]:
    """The label of every page; plain 1, 2, 3 for a file without labels."""
    if ranges is None:
        ranges = get_label_ranges(doc)
    n = doc.page_count
    if not ranges:
        return [str(i + 1) for i in range(n)]
    labels = [str(i + 1) for i in range(n)]
    for k, r in enumerate(ranges):
        end = ranges[k + 1].start if k + 1 < len(ranges) else n
        for i in range(max(r.start, 0), min(end, n)):
            labels[i] = r.prefix + format_number(r.style, r.first + i - r.start)
    return labels


def find_label(doc: Document, text: str) -> int | None:
    """Page index for a label typed by the user (or a plain page number)."""
    text = text.strip()
    labels = page_labels(doc)
    if text in labels:
        return labels.index(text)
    low = [s.lower() for s in labels]
    if text.lower() in low:
        return low.index(text.lower())
    if text.isdigit() and 1 <= int(text) <= doc.page_count:
        return int(text) - 1
    return None


class SetPageLabels(Command):
    """Replace the label scheme. An empty list removes labels (plain page numbers)."""

    label = "Set Page Labels"

    def __init__(self, ranges: list[LabelRange]) -> None:
        self.ranges = sorted(ranges, key=lambda r: r.start)
        self._before: tuple[str, str] | None = None
        self._after: tuple[str, str] | None = None

    def do(self, doc: Document) -> None:
        if self.ranges and self.ranges[0].start != 0:
            raise ValueError("The first label range must start at page 1")
        starts = [r.start for r in self.ranges]
        if len(set(starts)) != len(starts):
            raise ValueError("Two label ranges start on the same page")
        if any(r.start >= doc.page_count or r.first < 1 for r in self.ranges):
            raise ValueError("A label range starts after the last page, or below number 1")
        pdf = doc.pdf
        cat = pdf.pdf_catalog()
        self._before = pdf.xref_get_key(cat, "PageLabels")
        if self.ranges:
            pdf.set_page_labels([{"startpage": r.start, "prefix": r.prefix, "style": r.style,
                                  "firstpagenum": r.first} for r in self.ranges])
        else:
            pdf.xref_set_key(cat, "PageLabels", "null")
        self._after = pdf.xref_get_key(cat, "PageLabels")
        doc.notify_labels_changed()

    def _set(self, doc: Document, state: tuple[str, str]) -> None:
        kind, value = state
        doc.pdf.xref_set_key(doc.pdf.pdf_catalog(), "PageLabels", "null" if kind == "null" else value)
        doc.notify_labels_changed()

    def undo(self, doc: Document) -> None:
        self._set(doc, self._before)

    def redo(self, doc: Document) -> None:
        self._set(doc, self._after)
