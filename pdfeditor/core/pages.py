"""Page-level commands: reorder, rotate, delete, insert, plus extract (non-mutating).

Commands keep Document's page-id list in step with the PDF so that render caches
and later commands (e.g. annotations) can refer to pages by stable id.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

import pymupdf

from .commands import Command
from .document import Document
from .forms import DetachedFields, detach_page_fields, reattach_page_fields


def _normalise(indices: Sequence[int], count: int) -> list[int]:
    out = sorted(set(indices))
    if not out:
        raise ValueError("No pages given")
    if out[0] < 0 or out[-1] >= count:
        raise IndexError(f"Page index out of range (document has {count} pages)")
    return out


class MovePages(Command):
    """Move pages (any selection, kept in their relative order) to before `dest`.

    `dest` is an index into the document as it is before the move (0..page_count).
    """

    def __init__(self, indices: Sequence[int], dest: int) -> None:
        self.indices = list(indices)
        self.dest = dest
        self.order: list[int] | None = None
        n = len(self.indices)
        self.label = "Move Page" if n == 1 else f"Move {n} Pages"

    def do(self, doc: Document) -> None:
        count = doc.page_count
        moving = _normalise(self.indices, count)
        if not 0 <= self.dest <= count:
            raise IndexError("Destination out of range")
        moving_set = set(moving)
        before = [i for i in range(self.dest) if i not in moving_set]
        after = [i for i in range(self.dest, count) if i not in moving_set]
        self.order = before + moving + after
        self._apply(doc, self.order)

    def undo(self, doc: Document) -> None:
        assert self.order is not None
        inverse = [0] * len(self.order)
        for new_pos, old in enumerate(self.order):
            inverse[old] = new_pos
        self._apply(doc, inverse)

    @staticmethod
    def _apply(doc: Document, order: list[int]) -> None:
        ids = doc.page_ids
        # select() keeps page objects (xrefs), so links, outline and annots follow.
        doc.pdf.select(order)
        doc.notify_structure_changed([ids[i] for i in order])

    @property
    def new_positions(self) -> list[int]:
        """Where the moved pages ended up (valid after do())."""
        assert self.order is not None
        moved = set(_normalise(self.indices, len(self.order)))
        return [pos for pos, old in enumerate(self.order) if old in moved]


class RotatePages(Command):
    def __init__(self, indices: Sequence[int], delta: int) -> None:
        if delta % 90:
            raise ValueError("Rotation must be a multiple of 90")
        self.indices = list(indices)
        self.delta = delta
        self.old: dict[int, int] = {}
        self.label = "Rotate Left" if delta % 360 == 270 else "Rotate Right" if delta % 360 == 90 else "Rotate"

    def do(self, doc: Document) -> None:
        pages = _normalise(self.indices, doc.page_count)
        self.old = {}
        for i in pages:
            page = doc.pdf[i]
            self.old[i] = page.rotation
            page.set_rotation((page.rotation + self.delta) % 360)
        doc.notify_content_changed(pages)

    def undo(self, doc: Document) -> None:
        for i, rot in self.old.items():
            doc.pdf[i].set_rotation(rot)
        doc.notify_content_changed(list(self.old))


class DeletePages(Command):
    def __init__(self, indices: Sequence[int]) -> None:
        self.indices = list(indices)
        self.saved: pymupdf.Document | None = None
        self.saved_ids: list[int] = []
        self.toc: list | None = None
        self.fields: DetachedFields | None = None
        n = len(set(self.indices))
        self.label = "Delete Page" if n == 1 else f"Delete {n} Pages"

    def do(self, doc: Document) -> None:
        pages = _normalise(self.indices, doc.page_count)
        if len(pages) == doc.page_count:
            raise ValueError("Cannot delete every page of a document")
        self.indices = pages
        ids = doc.page_ids
        # Keep copies of the pages (with annotations) so undo can put them back.
        self.saved = pymupdf.open()
        for i in pages:
            self.saved.insert_pdf(doc.pdf, from_page=i, to_page=i)
        self.saved_ids = [ids[i] for i in pages]
        self.toc = doc.pdf.get_toc(simple=False)
        self.fields = detach_page_fields(doc.pdf, pages)
        doc.pdf.delete_pages(pages)
        gone = set(pages)
        doc.notify_structure_changed([pid for i, pid in enumerate(ids) if i not in gone])

    def undo(self, doc: Document) -> None:
        assert self.saved is not None
        ids = doc.page_ids
        for k, i in enumerate(self.indices):  # ascending, so each index is final
            doc.pdf.insert_pdf(self.saved, from_page=k, to_page=k, start_at=i)
            ids.insert(i, self.saved_ids[k])
        reattach_page_fields(doc.pdf, self.fields, self.indices)
        if self.toc is not None:
            doc.pdf.set_toc(self.toc)
        doc.notify_structure_changed(ids)


class _InsertBase(Command):
    """Shared undo for commands that insert a contiguous run of pages at `at`."""

    at: int
    count: int
    ids: list[int]

    def _record(self, doc: Document) -> None:
        if not self.ids:
            self.ids = [doc.new_page_id() for _ in range(self.count)]
        ids = doc.page_ids
        ids[self.at : self.at] = self.ids
        doc.notify_structure_changed(ids)

    def undo(self, doc: Document) -> None:
        doc.pdf.delete_pages(list(range(self.at, self.at + self.count)))
        ids = doc.page_ids
        del ids[self.at : self.at + self.count]
        doc.notify_structure_changed(ids)


class InsertBlankPage(_InsertBase):
    label = "Insert Blank Page"

    def __init__(self, at: int, width: float = 612, height: float = 792) -> None:
        self.at, self.width, self.height = at, width, height
        self.count = 1
        self.ids = []

    def do(self, doc: Document) -> None:
        if not 0 <= self.at <= doc.page_count:
            raise IndexError("Insert position out of range")
        doc.pdf.new_page(pno=self.at, width=self.width, height=self.height)
        self._record(doc)


class InsertPages(_InsertBase):
    """Insert pages from another PDF (held in memory, so redo works after the file changes)."""

    def __init__(self, at: int, source: pymupdf.Document, pages: Sequence[int] | None = None,
                 name: str = "") -> None:
        self.at = at
        # Copy the chosen pages into a private document we own.
        self.source = pymupdf.open()
        chosen = list(range(source.page_count)) if pages is None else list(pages)
        if not chosen:
            raise ValueError("No pages to insert")
        for i in chosen:
            self.source.insert_pdf(source, from_page=i, to_page=i)
        self.count = len(chosen)
        self.ids = []
        self.label = f"Insert {self.count} Page{'s' if self.count > 1 else ''}" + (f" from {name}" if name else "")

    def do(self, doc: Document) -> None:
        if not 0 <= self.at <= doc.page_count:
            raise IndexError("Insert position out of range")
        doc.pdf.insert_pdf(self.source, start_at=self.at)
        self._record(doc)


def extract_pages(doc: Document, indices: Sequence[int], out_path: str | os.PathLike) -> Path:
    """Write the given pages (in document order) to a new PDF. Does not modify `doc`."""
    pages = _normalise(indices, doc.page_count)
    out = pymupdf.open()
    # Insert contiguous runs in one call each; much faster for large selections.
    run_start = prev = pages[0]
    for i in pages[1:] + [None]:
        if i is None or i != prev + 1:
            out.insert_pdf(doc.pdf, from_page=run_start, to_page=prev)
            run_start = i
        prev = i if i is not None else prev
    return save_new(out, out_path)


def save_new(pdf: pymupdf.Document, out_path: str | os.PathLike) -> Path:
    """Save a freshly built document via a temp file + atomic replace, then close it."""
    target = Path(out_path).resolve()
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        pdf.save(tmp, garbage=2, deflate=True)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        pdf.close()
    return target
