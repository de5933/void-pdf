"""Lazy page rendering with an LRU pixmap cache.

PyMuPDF does not release the GIL while rendering, so a worker thread would not
help; instead requests are queued and rendered one per event-loop tick, newest
first, so the UI never blocks for more than a single (tile-sized) render.
"""

from __future__ import annotations

import logging
from collections import OrderedDict

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPixmap

from pdfeditor.core import Document, Event

log = logging.getLogger(__name__)

TILE = 512  # device pixels
MAX_FULL_PAGE_PIXELS = 3000 * 3000  # above this, pages are rendered as tiles

# key: (page_id, revision, scale_key, tile) where tile is None or (tx, ty)
Key = tuple[int, int, int, tuple[int, int] | None]


def scale_key(scale: float) -> int:
    return round(scale * 1000)


class RenderService(QObject):
    ready = Signal(int)  # page_id

    HIGH, LOW = 0, 1  # priorities: view vs thumbnails

    def __init__(self, doc: Document, budget_bytes: int = 384 * 1024 * 1024) -> None:
        super().__init__()
        self.doc = doc
        self._cache: OrderedDict[Key, QPixmap] = OrderedDict()
        self._bytes = 0
        self._budget = budget_bytes
        # Pending jobs per priority; most recently requested rendered first.
        self._queues: tuple[OrderedDict, OrderedDict] = (OrderedDict(), OrderedDict())
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._process_one)
        self._index_of: dict[int, int] = {}
        self._rebuild_index()
        doc.add_listener(self._on_doc_event)

    def shutdown(self) -> None:
        self._timer.stop()
        self.doc.remove_listener(self._on_doc_event)
        self._cache.clear()

    # ---- public API ---------------------------------------------------------------

    def get(self, index: int, scale: float, tile: tuple[int, int] | None = None,
            priority: int = HIGH) -> QPixmap | None:
        """Cached pixmap, or None after queueing a render (ready is emitted when done)."""
        pid, rev = self.doc.page_key(index)
        key = (pid, rev, scale_key(scale), tile)
        pix = self._cache.get(key)
        if pix is not None:
            self._cache.move_to_end(key)
            return pix
        q = self._queues[priority]
        q[key] = scale
        q.move_to_end(key, last=False)
        while len(q) > 96:  # stale requests from pages scrolled past; re-requested if needed
            q.popitem()
        if not self._timer.isActive():
            self._timer.start()
        return None

    def fallback(self, index: int) -> QPixmap | None:
        """Best cached full-page pixmap at any scale, preferring the current revision.

        Stale revisions are fine as a placeholder while the fresh render is queued.
        """
        pid, rev = self.doc.page_key(index)
        best, best_rank = None, None
        for (p, r, _s, tile), pix in self._cache.items():
            if p == pid and tile is None:
                rank = (r == rev, pix.width())
                if best_rank is None or rank > best_rank:
                    best, best_rank = pix, rank
        return best

    # ---- internals ----------------------------------------------------------------

    def _process_one(self) -> None:
        for q in self._queues:
            if q:
                key, scale = q.popitem(last=False)
                break
        else:
            self._timer.stop()
            return
        pid, rev, _skey, tile = key
        index = self._index_of.get(pid)
        if index is None or self.doc.page_key(index) != (pid, rev) or key in self._cache:
            return
        clip = None
        if tile is not None:
            tx, ty = tile
            w, h = self.doc.page_size(index)
            t = TILE / scale
            clip = (tx * t, ty * t, min((tx + 1) * t, w), min((ty + 1) * t, h))
        try:
            img = self.doc.render(index, scale, clip=clip)
        except Exception:  # damaged page: show a grey placeholder rather than re-trying forever
            log.exception("Rendering page %d failed", index + 1)
            x0, y0, x1, y1 = clip or (0, 0, *self.doc.page_size(index))
            pix = QPixmap(max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale)))
            pix.fill(QColor(200, 200, 200))
        else:
            qimg = QImage(img.samples, img.width, img.height, img.stride, QImage.Format.Format_RGB888)
            pix = QPixmap.fromImage(qimg)  # copies; img.samples may be freed after this
        self._insert(key, pix)
        self.ready.emit(pid)

    def _insert(self, key: Key, pix: QPixmap) -> None:
        self._cache[key] = pix
        self._bytes += _size(pix)
        while self._bytes > self._budget and len(self._cache) > 1:
            _, old = self._cache.popitem(last=False)
            self._bytes -= _size(old)

    def _rebuild_index(self) -> None:
        self._index_of = {pid: i for i, pid in enumerate(self.doc.page_ids)}

    def _on_doc_event(self, event: Event, data: object) -> None:
        # Old revisions and deleted pages are not purged: they serve as placeholders
        # (see fallback) and age out of the LRU.
        if event is Event.STRUCTURE:
            self._rebuild_index()

def _size(pix: QPixmap) -> int:
    return pix.width() * pix.height() * 4
