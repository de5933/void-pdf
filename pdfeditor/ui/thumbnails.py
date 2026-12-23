"""Page thumbnail sidebar. Thumbnails render lazily: only visible rows ask for pixmaps."""

from __future__ import annotations

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QDragEnterEvent, QDragMoveEvent, QDropEvent, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget

from pdfeditor.core import Document, Event
from pdfeditor.core.office import is_openable

from .render_service import RenderService

THUMB_W, THUMB_H = 130, 170
CELL_W, CELL_H = THUMB_W + 24, THUMB_H + 34
PAGES_MIME = "application/x-pdfeditor-pages"


class ThumbnailModel(QAbstractListModel):
    def __init__(self, doc: Document, service: RenderService, dpr: float) -> None:
        super().__init__()
        self.doc = doc
        self.service = service
        self.dpr = dpr
        self._index_of: dict[int, int] = {}
        self._placeholders: dict[tuple[int, int], QPixmap] = {}
        self._reindex()
        service.ready.connect(self._on_ready)
        doc.add_listener(self._on_doc_event)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self.doc.page_count

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled

    def mimeTypes(self) -> list[str]:
        return [PAGES_MIME]

    def mimeData(self, indexes) -> QMimeData:
        md = QMimeData()
        rows = sorted({i.row() for i in indexes})
        md.setData(PAGES_MIME, QByteArray(",".join(map(str, rows)).encode()))
        return md

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if role == Qt.ItemDataRole.DisplayRole:
            return self.doc.page_label(row)
        if role == Qt.ItemDataRole.ToolTipRole:
            label = self.doc.page_label(row)
            return f"Page {row + 1}" if label == str(row + 1) else f"{label} (page {row + 1})"
        if role == Qt.ItemDataRole.DecorationRole:
            w, h = self.doc.page_size(row)
            scale = min(THUMB_W / w, THUMB_H / h) * self.dpr
            pix = self.service.get(row, scale, priority=RenderService.LOW)
            if pix is None:
                pix = self._placeholder(round(w * scale), round(h * scale))
            pix = QPixmap(pix)  # shallow copy so the DPR tweak doesn't touch the cache
            pix.setDevicePixelRatio(self.dpr)
            return pix
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter
        return None

    def _placeholder(self, w: int, h: int) -> QPixmap:
        pix = self._placeholders.get((w, h))
        if pix is None:
            pix = QPixmap(max(w, 1), max(h, 1))
            pix.fill(QColor("white"))
            self._placeholders[(w, h)] = pix
        return pix

    def _reindex(self) -> None:
        self._index_of = {pid: i for i, pid in enumerate(self.doc.page_ids)}

    def _on_ready(self, page_id: int) -> None:
        row = self._index_of.get(page_id)
        if row is not None:
            idx = self.index(row)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event is Event.STRUCTURE:
            self.beginResetModel()
            self._reindex()
            self.endResetModel()
        elif event is Event.CONTENT:
            for row in data or []:
                idx = self.index(row)
                self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])
        elif event is Event.LABELS and self.rowCount():
            self.dataChanged.emit(self.index(0), self.index(self.rowCount() - 1), [Qt.ItemDataRole.DisplayRole])

    def shutdown(self) -> None:
        self.doc.remove_listener(self._on_doc_event)


class ThumbnailDelegate(QStyledItemDelegate):
    """Thumbnail centred in its cell, page number underneath, selection as a frame."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(CELL_W, CELL_H)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = option.palette
        cell = QRectF(option.rect).adjusted(4, 3, -4, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            hl = QColor(pal.color(QPalette.ColorRole.Highlight))
            hl.setAlpha(70)
            painter.setPen(QPen(pal.color(QPalette.ColorRole.Highlight), 2))
            painter.setBrush(hl)
            painter.drawRoundedRect(cell, 6, 6)

        pix: QPixmap = index.data(Qt.ItemDataRole.DecorationRole)
        if pix is not None:
            dpr = pix.devicePixelRatio()
            pw, ph = pix.width() / dpr, pix.height() / dpr
            area = QRectF(cell.left(), cell.top() + 6, cell.width(), THUMB_H)
            target = QRectF(area.center().x() - pw / 2, area.center().y() - ph / 2, pw, ph)
            painter.drawPixmap(target, pix, QRectF(pix.rect()))
            painter.setPen(QPen(QColor(0, 0, 0, 90), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(target)

        painter.setPen(pal.color(QPalette.ColorRole.Text))
        text_rect = QRectF(cell.left(), cell.bottom() - 22, cell.width(), 20)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, index.data(Qt.ItemDataRole.DisplayRole))
        painter.restore()


class ThumbnailPanel(QListView):
    """Sidebar list. Dragging thumbnails reorders pages; dropping PDF files inserts them.

    It never changes the document itself: it emits signals and the main window runs
    the corresponding commands.
    """

    page_activated = Signal(int)
    pages_dropped = Signal(list, int)  # page indices, destination index (before move)
    files_dropped = Signal(list, int)  # pdf paths, insert position

    def __init__(self, doc: Document, service: RenderService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.setUniformItemSizes(True)
        self.setItemDelegate(ThumbnailDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMinimumWidth(CELL_W + 24)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self._drop_row: int | None = None
        self._model = ThumbnailModel(doc, service, self.devicePixelRatioF())
        self.setModel(self._model)
        self._syncing = False
        self.clicked.connect(lambda idx: self.page_activated.emit(idx.row()))
        self.selectionModel().currentChanged.connect(self._on_current_changed)

    def _on_current_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if current.isValid() and not self._syncing:
            self.page_activated.emit(current.row())

    def set_current_page(self, row: int) -> None:
        """Follow the main view without echoing back a page_activated."""
        if row < 0 or row >= self._model.rowCount():
            return
        idx = self._model.index(row)
        if self.currentIndex() == idx:
            return
        # Don't throw away a deliberate multi-selection just because the view scrolled.
        multi = len(self.selectionModel().selectedIndexes()) > 1
        flag = QItemSelectionModel.SelectionFlag.NoUpdate if multi else QItemSelectionModel.SelectionFlag.ClearAndSelect
        self._syncing = True
        try:
            self.selectionModel().setCurrentIndex(idx, flag)
            self.scrollTo(idx)
        finally:
            self._syncing = False

    def selected_pages(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedIndexes())

    def select_pages(self, rows: list[int]) -> None:
        """Select rows (e.g. after a command) and make the first one current."""
        rows = [r for r in rows if 0 <= r < self._model.rowCount()]
        if not rows:
            return
        sel = QItemSelection()
        for r in rows:
            sel.select(self._model.index(r), self._model.index(r))
        self._syncing = True
        try:
            self.selectionModel().setCurrentIndex(self._model.index(rows[0]), QItemSelectionModel.SelectionFlag.NoUpdate)
            self.selectionModel().select(sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            self.scrollTo(self._model.index(rows[0]))
        finally:
            self._syncing = False

    # ---- drag and drop ------------------------------------------------------------

    @staticmethod
    def _pdf_urls(event) -> list[str]:
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [u.toLocalFile() for u in md.urls() if u.isLocalFile() and is_openable(u.toLocalFile())]

    def _accepts(self, event) -> bool:
        return (event.source() is self and event.mimeData().hasFormat(PAGES_MIME)) or bool(self._pdf_urls(event))

    def _row_at(self, pos: QPoint) -> int:
        """Insertion row for a drop at viewport position `pos`."""
        idx = self.indexAt(pos)
        if not idx.isValid():
            n = self._model.rowCount()
            if n and pos.y() < self.visualRect(self._model.index(0)).top():
                return 0
            return n
        rect = self.visualRect(idx)
        return idx.row() + (1 if pos.y() > rect.center().y() else 0)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._accepts(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if not self._accepts(event):
            event.ignore()
            return
        pos = event.position().toPoint()
        self._drop_row = self._row_at(pos)
        # Auto-scroll near the edges.
        margin, bar = 40, self.verticalScrollBar()
        if pos.y() < margin:
            bar.setValue(bar.value() - 20)
        elif pos.y() > self.viewport().height() - margin:
            bar.setValue(bar.value() + 20)
        self.viewport().update()
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def dragLeaveEvent(self, event) -> None:
        self._drop_row = None
        self.viewport().update()

    def dropEvent(self, event: QDropEvent) -> None:
        row = self._row_at(event.position().toPoint())
        self._drop_row = None
        self.viewport().update()
        if event.source() is self and event.mimeData().hasFormat(PAGES_MIME):
            raw = bytes(event.mimeData().data(PAGES_MIME)).decode()
            pages = [int(x) for x in raw.split(",") if x]
            # Deferred: the command resets the model, which must not happen inside the drag.
            QTimer.singleShot(0, lambda: self.pages_dropped.emit(pages, row))
        else:
            files = self._pdf_urls(event)
            QTimer.singleShot(0, lambda: self.files_dropped.emit(files, row))
        # CopyAction stops Qt from trying to remove the dragged rows from the model.
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._drop_row is None:
            return
        n = self._model.rowCount()
        if n == 0:
            return
        if self._drop_row < n:
            y = self.visualRect(self._model.index(self._drop_row)).top()
        else:
            y = self.visualRect(self._model.index(n - 1)).bottom()
        painter = QPainter(self.viewport())
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 3))
        painter.drawLine(8, y, self.viewport().width() - 8, y)
        painter.end()

    def shutdown(self) -> None:
        self._model.shutdown()
