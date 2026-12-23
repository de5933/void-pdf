"""Bookmarks (the PDF outline): reading them, and replacing them as one undoable edit.

Bookmarks are handled as PyMuPDF "toc" lists, `[level, title, page, dest]`: level
starts at 1, page is 1-based (-1 when the bookmark doesn't go to a page in this file,
e.g. a web link), and dest is the detail dict from get_toc(simple=False), kept as it is
so a bookmark's exact target, colour and style survive editing other bookmarks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

from .commands import Command
from .document import Document


@dataclass
class Bookmark:
    title: str
    page: int  # 0-based; -1 if it doesn't go to a page in this document
    dest: dict = field(default_factory=dict)  # PyMuPDF destination details
    children: list[Bookmark] = field(default_factory=list)

    @property
    def y(self) -> float | None:
        """Vertical position on the page it goes to, if it says."""
        to = self.dest.get("to")
        return float(to.y) if to is not None and self.dest.get("kind") == pymupdf.LINK_GOTO else None


def new_bookmark(title: str, page: int, y: float = 0.0) -> Bookmark:
    return Bookmark(title, page, {"kind": pymupdf.LINK_GOTO, "page": page, "to": pymupdf.Point(0, max(0.0, y))})


def read_bookmarks(doc: Document) -> list[Bookmark]:
    """The outline as a tree."""
    roots: list[Bookmark] = []
    stack: list[tuple[int, list[Bookmark]]] = [(0, roots)]
    for level, title, page, *rest in doc.pdf.get_toc(simple=False):
        bm = Bookmark(title, page - 1 if page > 0 else -1, dict(rest[0]) if rest else {})
        while stack[-1][0] >= level:
            stack.pop()
        stack[-1][1].append(bm)
        stack.append((level, bm.children))
    return roots


def to_toc(bookmarks: list[Bookmark]) -> list[list]:
    """The tree as a PyMuPDF toc list."""
    toc: list[list] = []

    def walk(items: list[Bookmark], level: int) -> None:
        for bm in items:
            dest = {k: v for k, v in bm.dest.items() if k != "xref"}  # xref is the old outline object
            if bm.page >= 0 and dest.get("kind", pymupdf.LINK_GOTO) == pymupdf.LINK_GOTO:
                dest.update(kind=pymupdf.LINK_GOTO, page=bm.page)
                dest.setdefault("to", pymupdf.Point(0, 0))
            toc.append([level, bm.title, bm.page + 1 if bm.page >= 0 else -1, dest])
            walk(bm.children, level + 1)

    walk(bookmarks, 1)
    return toc


class SetBookmarks(Command):
    """Replace the whole outline (simplest exact undo: bookmark lists are small)."""

    def __init__(self, bookmarks: list[Bookmark], label: str = "Edit Bookmarks") -> None:
        self.after = to_toc(bookmarks)
        self.before: list | None = None
        self.label = label

    def do(self, doc: Document) -> None:
        self.before = doc.pdf.get_toc(simple=False)
        for entry in self.before:  # stale outline-object numbers
            if len(entry) > 3:
                entry[3].pop("xref", None)
        doc.pdf.set_toc(self.after)

    def undo(self, doc: Document) -> None:
        doc.pdf.set_toc(self.before)

    def redo(self, doc: Document) -> None:
        doc.pdf.set_toc(self.after)
