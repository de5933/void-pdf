"""Find bar. Searches incrementally (a slice of pages per event-loop tick) so
large documents stay responsive while results stream in."""

from __future__ import annotations

import bisect
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QToolButton, QWidget

from pdfeditor.core import Document, Event

from .page_view import PageView


class SearchBar(QWidget):
    def __init__(self, doc: Document, view: PageView, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.view = view
        self._hits: list[tuple[int, int]] = []  # (page, index within page), in page order
        self._pos = -1
        self._next_page = 0
        self._jumped = False
        self._text = ""

        self.edit = QLineEdit(placeholderText="Find in document")
        self.edit.setClearButtonEnabled(True)
        self.edit.setMinimumWidth(260)
        self.status = QLabel()
        prev_btn = QToolButton(text="▲", toolTip="Previous (Shift+Enter)", autoRaise=True)
        next_btn = QToolButton(text="▼", toolTip="Next (Enter)", autoRaise=True)
        close_btn = QToolButton(text="✕", toolTip="Close (Esc)", autoRaise=True)
        prev_btn.clicked.connect(self.find_previous)
        next_btn.clicked.connect(self.find_next)
        close_btn.clicked.connect(self.close_bar)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        for w in (self.edit, prev_btn, next_btn, self.status):
            layout.addWidget(w)
        layout.addStretch(1)
        layout.addWidget(close_btn)

        self._debounce = QTimer(self, singleShot=True, interval=250)
        self._debounce.timeout.connect(self._restart)
        self.edit.textChanged.connect(lambda _t: self._debounce.start())
        self.edit.installEventFilter(self)

        self._scan = QTimer(self, interval=0)
        self._scan.timeout.connect(self._scan_some)
        doc.add_listener(self._on_doc_event)
        self.hide()

    # ---- public -------------------------------------------------------------------

    def open_bar(self) -> None:
        self.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def close_bar(self) -> None:
        self._scan.stop()
        self.view.search_hits.clear()
        self.view.current_hit = None
        self.view.refresh_overlays()
        self._text = ""
        self.hide()
        self.view.setFocus()

    def find_next(self) -> None:
        self._step(+1)

    def find_previous(self) -> None:
        self._step(-1)

    # ---- internals ----------------------------------------------------------------

    def eventFilter(self, obj, event) -> bool:
        if obj is self.edit and isinstance(event, QKeyEvent) and event.type() == QKeyEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if self._debounce.isActive() or self.edit.text().strip() != self._text:
                    self._debounce.stop()
                    self._restart()
                elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.find_previous()
                else:
                    self.find_next()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.close_bar()
                return True
        return super().eventFilter(obj, event)

    def _restart(self) -> None:
        self._scan.stop()
        self._text = self.edit.text().strip()
        self._hits = []
        self._pos = -1
        self._next_page = 0
        self._jumped = False
        self.view.search_hits.clear()
        self.view.current_hit = None
        self.view.refresh_overlays()
        if self._text:
            self._scan.start()
        self._update_status()

    def _scan_some(self) -> None:
        deadline = time.perf_counter() + 0.025
        n = self.doc.page_count
        while self._next_page < n and time.perf_counter() < deadline:
            page = self._next_page
            rects = self.doc.search_page(page, self._text)
            if rects:
                self.view.search_hits[page] = rects
                self._hits.extend((page, i) for i in range(len(rects)))
                self.view.refresh_overlays()
                if not self._jumped and page >= self.view.current_page:
                    self._jumped = True
                    self._goto(len(self._hits) - len(rects))
            self._next_page += 1
        if self._next_page >= n:
            self._scan.stop()
            if not self._jumped and self._hits:
                self._jumped = True
                self._goto(0)  # all hits are before the current page: wrap
        self._update_status()

    def _step(self, direction: int) -> None:
        if not self._hits:
            return
        if self._pos < 0:
            # Nothing selected yet: pick relative to the current page.
            cur = self.view.current_page
            i = bisect.bisect_left(self._hits, (cur, 0))
            self._goto(i % len(self._hits) if direction > 0 else (i - 1) % len(self._hits))
        else:
            self._goto((self._pos + direction) % len(self._hits))

    def _goto(self, pos: int) -> None:
        self._pos = pos
        page, i = self._hits[pos]
        self.view.current_hit = (page, i)
        self.view.show_rect(page, self.view.search_hits[page][i])
        self.view.refresh_overlays()
        self._update_status()

    def _update_status(self) -> None:
        if not self._text:
            self.status.setText("")
        elif self._scan.isActive():
            self.status.setText(f"Searching… {len(self._hits)} found")
        elif not self._hits:
            self.status.setText("No matches")
        elif self._pos < 0:
            self.status.setText(f"{len(self._hits)} matches")
        else:
            self.status.setText(f"{self._pos + 1} of {len(self._hits)}")

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event in (Event.STRUCTURE, Event.CONTENT) and self._text:
            self._restart()

    def shutdown(self) -> None:
        self._scan.stop()
        self.doc.remove_listener(self._on_doc_event)
