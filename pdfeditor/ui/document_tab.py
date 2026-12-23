"""One open document: sidebar (Pages | Bookmarks tabs) | (find bar + page view)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSplitter, QTabWidget, QVBoxLayout, QWidget

from pdfeditor.core import Document, Event

from .bookmarks import BookmarkPanel
from .page_view import PageView
from .render_service import RenderService
from .search_bar import SearchBar
from .thumbnails import ThumbnailPanel
from .tools import ToolSettings


class DocumentTab(QWidget):
    state_changed = Signal()  # title / dirty / undo state / page count changed

    def __init__(self, doc: Document, tools: ToolSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.service = RenderService(doc)
        self.view = PageView(doc, self.service, tools)
        self.thumbnails = ThumbnailPanel(doc, self.service)
        self.bookmarks = BookmarkPanel(doc, self.view.top_location)
        self.sidebar = QTabWidget()
        self.sidebar.setDocumentMode(True)
        self.sidebar.addTab(self.thumbnails, "Pages")
        self.sidebar.addTab(self.bookmarks, "Bookmarks")
        # Files that ask to open with their bookmarks showing (/PageMode /UseOutlines) do.
        if doc.pdf.get_toc() and doc.pdf.xref_get_key(doc.pdf.pdf_catalog(), "PageMode")[1] == "/UseOutlines":
            self.sidebar.setCurrentWidget(self.bookmarks)
        self.search_bar = SearchBar(doc, self.view)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.search_bar)
        rl.addWidget(self.view, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([210, 1000])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.splitter)

        self.thumbnails.page_activated.connect(self.view.scroll_to_page)
        self.bookmarks.navigate.connect(self._go_to_bookmark)
        self.view.current_page_changed.connect(self.thumbnails.set_current_page)
        self.view.current_page_changed.connect(lambda _i: self.state_changed.emit())
        self.view.zoom_changed.connect(lambda _z: self.state_changed.emit())
        doc.add_listener(self._on_doc_event)

    @property
    def title(self) -> str:
        return ("● " if self.doc.is_dirty else "") + self.doc.display_name

    def selected_pages(self) -> list[int]:
        """Pages selected in the sidebar, or the current page if none."""
        return self.thumbnails.selected_pages() or [self.view.current_page]

    def _go_to_bookmark(self, page: int, y: float) -> None:
        if y < 0:
            self.view.scroll_to_page(page)
        else:
            self.view.scroll_to_point(page, y)

    def add_bookmark(self, at: tuple[int, float] | None = None, title: str | None = None) -> None:
        self.sidebar.setCurrentWidget(self.bookmarks)
        self.bookmarks.add_bookmark(at=at, title=title)

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event in (Event.HISTORY, Event.SAVED, Event.STRUCTURE):
            self.state_changed.emit()

    def close_document(self) -> None:
        self.doc.remove_listener(self._on_doc_event)
        self.search_bar.shutdown()
        self.thumbnails.shutdown()
        self.bookmarks.shutdown()
        self.view.shutdown()
        self.service.shutdown()
        self.doc.close()
