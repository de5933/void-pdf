"""Continuous-scroll page view.

Scene coordinates are PDF points (displayed/rotated page space), so overlays such
as search hits and annotations map 1:1 onto page coordinates. Zoom is a
view transform; pages are rendered at the resulting device resolution.
"""

from __future__ import annotations

import bisect
import math

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QContextMenuEvent, QMouseEvent, QPainter, QPalette, QPen, QTransform, QWheelEvent
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView, QStyleOptionGraphicsItem, QWidget

from pdfeditor.core import Document, Event

from .annotation_controller import AnnotationController
from .render_service import MAX_FULL_PAGE_PIXELS, TILE, RenderService
from .tools import ToolSettings

GAP = 12.0  # points between pages
MARGIN = 12.0
MIN_ZOOM, MAX_ZOOM = 0.25, 8.0

HIT_COLOR = QColor(255, 210, 0, 90)
CURRENT_HIT_COLOR = QColor(255, 120, 0, 140)


class PageItem(QGraphicsItem):
    def __init__(self, view: PageView, index: int) -> None:
        super().__init__()
        self.view = view
        self.index = index
        w, h = view.doc.page_size(index)
        self.size = (w, h)
        # Needed for option.exposedRect, so only visible tiles are requested.
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption)

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, *self.size)

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        w, h = self.size
        rect = QRectF(0, 0, w, h)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(rect, Qt.GlobalColor.white)

        dpr = widget.devicePixelRatioF() if widget else 1.0
        scale = painter.worldTransform().m11() * dpr
        service = self.view.service

        if w * h * scale * scale <= MAX_FULL_PAGE_PIXELS:
            pix = service.get(self.index, scale)
            if pix is None:
                pix = service.fallback(self.index)
            if pix is not None:
                painter.drawPixmap(rect, pix, QRectF(pix.rect()))
        else:
            fb = service.fallback(self.index)
            if fb is not None:
                painter.drawPixmap(rect, fb, QRectF(fb.rect()))
            t = TILE / scale
            exposed = option.exposedRect.intersected(rect)
            for ty in range(int(exposed.top() // t), int(math.ceil(exposed.bottom() / t))):
                for tx in range(int(exposed.left() // t), int(math.ceil(exposed.right() / t))):
                    pix = service.get(self.index, scale, (tx, ty))
                    if pix is not None:
                        target = QRectF(tx * t, ty * t, min(t, w - tx * t), min(t, h - ty * t))
                        painter.drawPixmap(target, pix, QRectF(pix.rect()))

        hits = self.view.search_hits.get(self.index)
        if hits:
            painter.setPen(Qt.PenStyle.NoPen)
            cur_page, cur_i = self.view.current_hit or (-1, -1)
            for i, (x0, y0, x1, y1) in enumerate(hits):
                current = cur_page == self.index and cur_i == i
                painter.setBrush(CURRENT_HIT_COLOR if current else HIT_COLOR)
                painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.controller.paint(painter, self.index)

        painter.setPen(QPen(QColor(0, 0, 0, 60), 0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)


class PageView(QGraphicsView):
    current_page_changed = Signal(int)
    zoom_changed = Signal(float)
    context_menu_requested = Signal(int, QPointF, QPoint)  # page, point on the page, global position

    def __init__(self, doc: Document, service: RenderService, tools: ToolSettings | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.service = service
        self.tools = tools or ToolSettings()
        self.controller = AnnotationController(self, self.tools)
        self._pan_from: QPoint | None = None
        self.search_hits: dict[int, list[tuple[float, float, float, float]]] = {}
        self.current_hit: tuple[int, int] | None = None
        self._zoom = 1.0
        self.fit_mode: str | None = "width"
        self._items: list[PageItem] = []
        self._tops: list[float] = []
        self._index_of: dict[int, int] = {}
        self._current_page = 0

        self.setScene(QGraphicsScene(self))
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self._update_background()
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setAcceptDrops(False)  # let file drops reach the main window
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        # Avoid fit-width oscillating as the scrollbar appears and disappears.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)

        self.viewport().setMouseTracking(True)
        self.tools.changed.connect(self._on_tool_changed)
        service.ready.connect(self._on_page_ready)
        doc.add_listener(self._on_doc_event)
        self.verticalScrollBar().valueChanged.connect(self._update_current_page)
        self._relayout()

    # ---- layout -------------------------------------------------------------------

    def _relayout(self) -> None:
        scene = self.scene()
        scene.clear()
        self._items = []
        self._tops = []
        y = MARGIN
        max_w = 0.0
        for i in range(self.doc.page_count):
            item = PageItem(self, i)
            w, h = item.size
            item.setPos(-w / 2, y)
            scene.addItem(item)
            self._items.append(item)
            self._tops.append(y)
            y += h + GAP
            max_w = max(max_w, w)
        self._index_of = {pid: i for i, pid in enumerate(self.doc.page_ids)}
        scene.setSceneRect(-max_w / 2 - MARGIN, 0, max_w + 2 * MARGIN, y - GAP + MARGIN)

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event is Event.STRUCTURE:
            page = min(self._current_page, self.doc.page_count - 1)
            self.search_hits.clear()
            self.current_hit = None
            self._relayout()
            self._apply_fit()
            self.scroll_to_page(max(page, 0))
        elif event is Event.CONTENT:
            pages = data or []
            if any(self._items[i].size != self.doc.page_size(i) for i in pages):
                page = self._current_page
                self._relayout()  # a rotation changed a page's shape
                self._apply_fit()
                self.scroll_to_page(page)
            else:
                for i in pages:
                    self._items[i].update()

    def _on_page_ready(self, page_id: int) -> None:
        i = self._index_of.get(page_id)
        if i is not None and i < len(self._items):
            self._items[i].update()

    # ---- zoom ---------------------------------------------------------------------

    @property
    def zoom(self) -> float:
        return self._zoom

    def _px_per_pt(self, zoom: float) -> float:
        return zoom * self.logicalDpiX() / 72.0

    def _update_background(self) -> None:
        self.setBackgroundBrush(QBrush(self.palette().color(QPalette.ColorRole.Dark)))

    def changeEvent(self, e: QEvent) -> None:
        # Windows light/dark switch while running: Qt swaps the app palette.
        if e.type() == QEvent.Type.PaletteChange:
            self._update_background()
        super().changeEvent(e)

    def set_zoom(self, zoom: float, anchor: QPoint | None = None, keep_fit: bool = False) -> None:
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        if not keep_fit:
            self.fit_mode = None
        if anchor is None:
            anchor = self.viewport().rect().center()
        scene_pt = self.mapToScene(anchor)
        self._zoom = zoom
        k = self._px_per_pt(zoom)
        self.setTransform(QTransform.fromScale(k, k))
        # Keep the scene point under the anchor fixed.
        delta = self.mapFromScene(scene_pt) - anchor
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + delta.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + delta.y())
        self.zoom_changed.emit(zoom)

    def set_fit(self, mode: str) -> None:
        self.fit_mode = mode
        self._apply_fit()

    def _apply_fit(self) -> None:
        if not self.fit_mode or not self._items:
            return
        vp = self.viewport()
        unit = self._px_per_pt(1.0)
        if self.fit_mode == "page":
            w, h = self._items[self._current_page].size
            zoom = min((vp.width() - 4) / ((w + 2 * MARGIN) * unit),
                       (vp.height() - 4) / ((h + GAP) * unit))
        else:
            widest = max(it.size[0] for it in self._items)
            zoom = (vp.width() - 4) / ((widest + 2 * MARGIN) * unit)
        cur = self._current_page
        self.set_zoom(zoom, keep_fit=True)
        self.scroll_to_page(cur)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_fit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120.0
            if steps:
                self.set_zoom(self._zoom * (1.15**steps), anchor=event.position().toPoint())
            event.accept()
            return
        super().wheelEvent(event)

    # ---- navigation ---------------------------------------------------------------

    @property
    def current_page(self) -> int:
        return self._current_page

    def page_count(self) -> int:
        return len(self._items)

    def scroll_to_page(self, index: int) -> None:
        if not self._items:
            return
        index = max(0, min(index, len(self._items) - 1))
        top = self._tops[index] - GAP / 2
        y = self.mapFromScene(QPointF(0, top)).y()
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + y)
        self._set_current(index)

    def scroll_to_point(self, index: int, y: float) -> None:
        """Scroll so `y` (points from the page top) is at the top of the window."""
        if not self._items:
            return
        index = max(0, min(index, len(self._items) - 1))
        y = max(0.0, min(y, self._items[index].size[1]))
        top = self._tops[index] + y - GAP / 2
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + self.mapFromScene(QPointF(0, top)).y())
        self._set_current(index)

    def top_location(self) -> tuple[int, float]:
        """(page, y in points) at the top of the window: where a new bookmark should go."""
        if not self._tops:
            return 0, 0.0
        top = self.mapToScene(QPoint(0, 0)).y()
        i = max(0, bisect.bisect_right(self._tops, top) - 1)
        if top > self._tops[i] + self._items[i].size[1] and i + 1 < len(self._tops):
            return i + 1, 0.0  # in the gap below a page
        return i, max(0.0, top - self._tops[i])

    def view_state(self) -> dict:
        """Page and zoom, to restore when the file is opened again."""
        return {"page": self._current_page, "zoom": round(self._zoom, 4), "fit": self.fit_mode}

    def restore_view_state(self, state: dict) -> None:
        try:
            page, zoom, fit = int(state.get("page", 0)), float(state.get("zoom", 1.0)), state.get("fit")
        except (TypeError, ValueError):
            return
        if fit in ("width", "page"):
            self._current_page = max(0, min(page, len(self._items) - 1))
            self.set_fit(fit)
        else:
            self.set_zoom(zoom)
        self.scroll_to_page(page)

    def show_rect(self, index: int, rect: tuple[float, float, float, float]) -> None:
        """Scroll so a page-space rect is visible (used for search hits)."""
        item = self._items[index]
        x0, y0, x1, y1 = rect
        r = item.mapRectToScene(QRectF(x0, y0, x1 - x0, y1 - y0))
        self.ensureVisible(r, 80, 120)
        self._set_current(index)

    def _update_current_page(self) -> None:
        if not self._tops:
            return
        center = self.mapToScene(self.viewport().rect().center()).y()
        i = max(0, bisect.bisect_right(self._tops, center) - 1)
        self._set_current(i)

    def _set_current(self, i: int) -> None:
        if i != self._current_page:
            self._current_page = i
            self.current_page_changed.emit(i)

    # ---- mouse --------------------------------------------------------------------

    def page_at(self, scene_pt: QPointF) -> int | None:
        """Index of the page under a scene point, or None (gap/margin)."""
        if not self._tops:
            return None
        i = bisect.bisect_right(self._tops, scene_pt.y()) - 1
        if i < 0:
            return None
        item = self._items[i]
        return i if item.contains(item.mapFromScene(scene_pt)) else None

    def page_point(self, index: int, scene_pt: QPointF, clamp: bool = False) -> QPointF:
        p = self._items[index].mapFromScene(scene_pt)
        if clamp:
            w, h = self._items[index].size
            p = QPointF(min(max(p.x(), 0.0), w), min(max(p.y(), 0.0), h))
        return p

    def _scene_pos(self, event: QMouseEvent) -> QPointF:
        return self.mapToScene(event.position().toPoint())

    def _on_form_editor(self, event) -> bool:
        """Events over an open form-field editor go to the editor (QGraphicsView's default)."""
        return self.controller.is_editor_item(self.itemAt(event.position().toPoint()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._on_form_editor(event):
            super().mousePressEvent(event)
            return
        self.controller.commit_edits()
        self.setFocus()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_from = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        sp = self._scene_pos(event)
        index = self.page_at(sp)
        if index is None:
            if self.tools.tool == "select":
                self.controller.escape()
            return
        self.controller.press(index, self.page_point(index, sp))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pan_from is not None:
            pos = event.position().toPoint()
            delta = pos - self._pan_from
            self._pan_from = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            return
        if not self.controller.dragging and self._on_form_editor(event):
            super().mouseMoveEvent(event)
            return
        sp = self._scene_pos(event)
        if self.controller.dragging:
            self.controller.move(self.page_point(self.controller.drag_page, sp, clamp=True))
            return
        index = self.page_at(sp)
        p = self.page_point(index, sp) if index is not None else None
        self.viewport().setCursor(self.controller.cursor(index, p))
        self.controller.hover(index, p)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_from is not None:
            self._pan_from = None
            self.viewport().unsetCursor()
            return
        if not self.controller.dragging and self._on_form_editor(event):
            super().mouseReleaseEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton and self.controller.dragging:
            sp = self._scene_pos(event)
            self.controller.release(self.page_point(self.controller.drag_page, sp, clamp=True))

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self.controller.is_editor_item(self.itemAt(event.pos())):
            super().contextMenuEvent(event)  # the editor's own Cut/Copy/Paste menu
            return
        sp = self.mapToScene(event.pos())
        index = self.page_at(sp)
        if index is None or self.controller.dragging:
            return
        self.context_menu_requested.emit(index, self.page_point(index, sp), event.globalPos())
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._on_form_editor(event):
            super().mouseDoubleClickEvent(event)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        sp = self._scene_pos(event)
        index = self.page_at(sp)
        if index is not None:
            self.controller.double_click(index, self.page_point(index, sp))

    def _on_tool_changed(self) -> None:
        self.controller.commit_edits()
        if self.tools.tool != "edit":
            self.controller.content.image_sel = None
            self.refresh_overlays()
        arrow = self.tools.tool in ("select", "edit")
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor if arrow else Qt.CursorShape.CrossCursor)

    def keyPressEvent(self, event) -> None:
        if self.controller.editing:
            super().keyPressEvent(event)  # to the form-field or text editor
            return
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.controller.escape()
        elif key == Qt.Key.Key_Home and not event.modifiers():
            self.scroll_to_page(0)
        elif key == Qt.Key.Key_End and not event.modifiers():
            self.scroll_to_page(len(self._items) - 1)
        else:
            super().keyPressEvent(event)

    def refresh_overlays(self) -> None:
        self.viewport().update()

    def shutdown(self) -> None:
        self.controller.shutdown()
        self.doc.remove_listener(self._on_doc_event)
