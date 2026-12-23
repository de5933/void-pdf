"""Document: wraps a pymupdf.Document and owns its undo history.

No Qt in here. The UI subscribes to change events via add_listener().
"""

from __future__ import annotations

import itertools
import os
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Callable, Iterator

import pymupdf

from .commands import Command, UndoStack


class DocumentError(Exception):
    pass


class PasswordRequired(DocumentError):
    pass


class Event(Enum):
    CONTENT = auto()  # data: list of page indices whose rendering changed
    STRUCTURE = auto()  # pages inserted/removed/reordered; data: None
    HISTORY = auto()  # undo stack or clean state changed; data: None
    SAVED = auto()  # data: Path
    LABELS = auto()  # page labels changed; data: None


Listener = Callable[[Event, object], None]


@dataclass(frozen=True)
class RenderedImage:
    """Raw RGB(A) pixels from a page render. Qt-agnostic."""

    width: int
    height: int
    stride: int
    alpha: bool
    samples: bytes


_page_id_counter = itertools.count(1)


class Document:
    def __init__(self, pdf: pymupdf.Document, path: Path | None = None, modified: bool = False,
                 name_hint: str | None = None) -> None:
        if not pdf.is_pdf:
            raise DocumentError("Not a PDF document")
        self.pdf = pdf
        self.path = path
        self.name_hint = name_hint  # display/save-as name for documents never saved
        self.history = UndoStack()
        self.history.on_change = lambda: self._emit(Event.HISTORY, None)
        self._listeners: list[Listener] = []
        # Stable identity for each page, kept in page order. Lets caches survive reorders.
        self._page_ids: list[int] = [next(_page_id_counter) for _ in range(pdf.page_count)]
        self._revisions: dict[int, int] = {}
        self._sizes: list[tuple[float, float] | None] = [None] * pdf.page_count
        # Save options that re-apply the file's encryption (see _encryption_from).
        self.encryption: dict | None = None
        self.repaired = False  # MuPDF had to repair a damaged file while opening it
        self._labels: list[str] | None = None
        if modified:
            self.history.set_unclean()

    # ---- construction -------------------------------------------------------------

    @classmethod
    def open(cls, path: str | os.PathLike, password: str | None = None) -> Document:
        path = Path(path)
        # Load into memory so no OS file handle is held: lets save() replace the
        # original atomically on Windows.
        data = path.read_bytes()
        try:
            pdf = pymupdf.open(stream=data, filetype="pdf")
        except Exception as e:  # pymupdf raises a variety of types for corrupt input
            raise DocumentError(f"Cannot open {path.name}: {e}") from e
        if pdf.needs_pass:
            if password is None or not pdf.authenticate(password):
                pdf.close()
                raise PasswordRequired(path.name)
        if pdf.page_count == 0:
            pdf.close()
            raise DocumentError(f"Cannot open {path.name}: it has no readable pages")
        doc = cls(pdf, path)
        doc.encryption = _encryption_from(pdf, password)
        doc.repaired = bool(pdf.is_repaired)
        return doc

    @classmethod
    def new(cls) -> Document:
        pdf = pymupdf.open()
        return cls(pdf, None)

    def close(self) -> None:
        self._listeners.clear()
        self.pdf.close()

    # ---- events -------------------------------------------------------------------

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, event: Event, data: object) -> None:
        for fn in list(self._listeners):
            fn(event, data)

    # Called by commands after they mutate self.pdf.

    def notify_content_changed(self, indices: list[int]) -> None:
        for i in indices:
            pid = self._page_ids[i]
            self._revisions[pid] = self._revisions.get(pid, 0) + 1
            self._sizes[i] = None
        self._emit(Event.CONTENT, list(indices))

    def notify_structure_changed(self, page_ids: list[int]) -> None:
        """Commands pass the new page-id order (reusing ids of surviving pages)."""
        assert len(page_ids) == self.pdf.page_count
        self._page_ids = page_ids
        self._sizes = [None] * len(page_ids)
        self._labels = None
        self._emit(Event.STRUCTURE, None)

    def notify_labels_changed(self) -> None:
        self._labels = None
        self._emit(Event.LABELS, None)

    def page_label(self, index: int) -> str:
        """The page's label ("iii", "A-2"); its number when the file has no labels."""
        if self._labels is None or len(self._labels) != self.page_count:
            from .page_labels import page_labels

            self._labels = page_labels(self)
        return self._labels[index]

    @property
    def has_labels(self) -> bool:
        return self.page_count > 0 and any(self.page_label(i) != str(i + 1) for i in range(self.page_count))

    @staticmethod
    def new_page_id() -> int:
        return next(_page_id_counter)

    # ---- editing ------------------------------------------------------------------

    def execute(self, cmd: Command) -> None:
        self.history.push(cmd, self)

    def undo(self) -> bool:
        return self.history.undo(self)

    def redo(self) -> bool:
        return self.history.redo(self)

    @property
    def is_dirty(self) -> bool:
        return not self.history.is_clean

    # ---- queries ------------------------------------------------------------------

    @property
    def page_count(self) -> int:
        return self.pdf.page_count

    @property
    def page_ids(self) -> list[int]:
        return list(self._page_ids)

    @property
    def display_name(self) -> str:
        return self.path.name if self.path else (self.name_hint or "Untitled.pdf")

    def index_of(self, page_id: int) -> int:
        """Current index of a page by its stable id (ValueError if deleted)."""
        return self._page_ids.index(page_id)

    def page_key(self, index: int) -> tuple[int, int]:
        """(page_id, revision): changes whenever the page's rendering would change."""
        pid = self._page_ids[index]
        return pid, self._revisions.get(pid, 0)

    def page_size(self, index: int) -> tuple[float, float]:
        """Displayed (rotated) page size in points."""
        size = self._sizes[index]
        if size is None:
            r = self.pdf[index].rect
            size = self._sizes[index] = (r.width, r.height)
        return size

    def render(
        self,
        index: int,
        scale: float,
        clip: tuple[float, float, float, float] | None = None,
        annots: bool = True,
    ) -> RenderedImage:
        """Render a page (or a clip of it, in displayed page coords) at `scale` px/pt."""
        page = self.pdf[index]
        # get_pixmap's clip is already in displayed (rotated) coordinates.
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale),
            alpha=False,
            annots=annots,
            clip=pymupdf.Rect(clip) if clip is not None else None,
        )
        return RenderedImage(pix.width, pix.height, pix.stride, bool(pix.alpha), pix.samples)

    def search_page(self, index: int, text: str) -> list[tuple[float, float, float, float]]:
        """Hits for `text` on one page, as rects in displayed page coordinates."""
        page = self.pdf[index]
        m = page.rotation_matrix
        return [tuple(r * m) for r in page.search_for(text)]

    def iter_search(self, text: str, start: int = 0) -> Iterator[tuple[int, list]]:
        """Yield (page_index, hits) for every page, starting at `start` and wrapping."""
        n = self.page_count
        for k in range(n):
            i = (start + k) % n
            yield i, self.search_page(i, text)

    # ---- saving -------------------------------------------------------------------

    def save(self, path: str | os.PathLike | None = None, flatten_signatures: bool = False,
             flatten_forms: bool = False) -> Path:
        """Write to a temp file next to the target, then atomically replace the target.

        With flatten_signatures, signature annotations are burnt into the page content
        of the saved file; the open document keeps them as movable annotations.
        With flatten_forms, form fields are burnt in the same way (the saved file is no
        longer fillable; the open document stays fillable).
        """
        target = Path(path) if path is not None else self.path
        if target is None:
            raise DocumentError("No file name given")
        target = self._write(target, flatten_signatures, flatten_forms)
        self.path = target
        self.history.set_clean()
        self._emit(Event.SAVED, target)
        return target

    def save_copy(self, path: str | os.PathLike, flatten_signatures: bool = False,
                  flatten_forms: bool = False) -> Path:
        """Write a copy; the open document keeps its file name and unsaved state."""
        return self._write(Path(path), flatten_signatures, flatten_forms)

    def _write(self, target: Path, flatten_signatures: bool, flatten_forms: bool) -> Path:
        target = target.resolve()
        fd, tmp = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".tmp", dir=target.parent)
        os.close(fd)
        if target.exists():  # mkstemp makes the file owner-only; keep the original's mode
            shutil.copymode(target, tmp)
        try:
            # Garbage collection during save renumbers objects *in the live document*,
            # which would invalidate xrefs held by undo history (e.g. detached annotations).
            # So serialise as-is and compact a throwaway clone instead.
            clone = pymupdf.open("pdf", self.pdf.tobytes(garbage=0))
            try:
                if flatten_signatures:
                    from .signatures import flatten_signatures as flatten

                    flatten(clone)
                if flatten_forms:
                    from .forms import flatten_forms as flatten_fields

                    flatten_fields(clone)
                # garbage=3 (dedupe objects) is quadratic: 19 s vs 0.07 s on 1000 pages.
                clone.save(tmp, garbage=2, deflate=True, **(self.encryption or {}))
            finally:
                clone.close()
            _replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return target


_ENCRYPTION_METHODS = [  # (text in metadata["encryption"], pymupdf method)
    ("256-bit AES", pymupdf.PDF_ENCRYPT_AES_256),
    ("128-bit AES", pymupdf.PDF_ENCRYPT_AES_128),
    ("128-bit RC4", pymupdf.PDF_ENCRYPT_RC4_128),
    ("40-bit RC4", pymupdf.PDF_ENCRYPT_RC4_40),
]


def _encryption_from(pdf: pymupdf.Document, password: str | None) -> dict | None:
    """Save options that keep an encrypted file encrypted (tobytes() drops encryption).

    A file opened with a password stays protected by that password. A file with only
    owner restrictions (no open password) keeps its restrictions; its owner password
    is unknown, so a random one replaces it.
    """
    info = (pdf.metadata or {}).get("encryption") or ""
    if not info:
        return None
    method = next((m for text, m in _ENCRYPTION_METHODS if text in info), pymupdf.PDF_ENCRYPT_AES_256)
    if password:
        return {"encryption": method, "user_pw": password, "owner_pw": password,
                "permissions": pdf.permissions}
    return {"encryption": method, "owner_pw": secrets.token_urlsafe(24), "permissions": pdf.permissions}


def _replace(src: str, dst: Path) -> None:
    """os.replace, retrying briefly: on Windows a virus scanner or the search indexer
    can hold the target open for a moment."""
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.2)
