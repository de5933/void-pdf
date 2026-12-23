"""The Edit Content tool: change the text and pictures that are part of the page.

Hovering outlines the text block or picture under the pointer. Click a text block to edit it
in place (Enter starts a new line, Ctrl+Enter or clicking elsewhere applies, Esc cancels);
the new text is reflowed in the block with a matching font. Click a picture to select it:
drag to move, drag a handle to resize (the shape is kept), Del deletes it, and the right-click
menu replaces it. Every change is one undoable command from core.content_edit.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QFrame, QGraphicsProxyWidget, QPlainTextEdit

from pdfeditor.core import Event
from pdfeditor.core.content_edit import (
    DeleteImage,
    ImageUse,
    ReplaceImage,
    ReplaceTextBlock,
    TextBlock,
    TransformImage,
    image_uses,
    text_blocks,
)

if TYPE_CHECKING:
    from .annotation_controller import AnnotationController
    from .page_view import PageView

OUTLINE = QColor(0, 120, 215)
EDITOR_STYLE = "background: rgba(255, 255, 255, 235); border: 1px solid #0078d7; padding: 0px;"


class ContentEditor(QObject):
    def __init__(self, view: PageView, controller: AnnotationController) -> None:
        super().__init__(controller)
        self.view = view
        self.controller = controller
        self.doc = view.doc
        self._blocks: dict[int, list[TextBlock]] = {}
        self._images: dict[int, list[ImageUse]] = {}
        self.hover: tuple[int, object] | None = None  # (page, TextBlock | ImageUse)
        self.image_sel: tuple[int, ImageUse] | None = None
        self._proxy: QGraphicsProxyWidget | None = None
        self._editing: tuple[int, TextBlock] | None = None
        self.doc.add_listener(self._on_doc_event)

    def shutdown(self) -> None:
        self.cancel()
        self.doc.remove_listener(self._on_doc_event)

    # ---- caches -------------------------------------------------------------------

    def blocks(self, index: int) -> list[TextBlock]:
        if index not in self._blocks:
            self._blocks[index] = text_blocks(self.doc, index)
        return self._blocks[index]

    def images(self, index: int) -> list[ImageUse]:
        if index not in self._images:
            self._images[index] = image_uses(self.doc, index)
        return self._images[index]

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event is Event.STRUCTURE:
            self._blocks.clear()
            self._images.clear()
            self.hover = self.image_sel = None
            self.cancel()
        elif event is Event.CONTENT:
            for i in data or []:
                self._blocks.pop(i, None)
                self._images.pop(i, None)
            self.hover = None
            if self.image_sel and self.image_sel[0] in (data or []):
                i, use = self.image_sel
                # Re-find the picture (its name changes when replaced, its rect when moved).
                same = [u for u in self.images(i) if u.name == use.name and u.occurrence == use.occurrence]
                self.image_sel = (i, same[0]) if same else None
            self.cancel()

    # ---- hit testing --------------------------------------------------------------

    def item_at(self, index: int, p: QPointF):
        """The picture (topmost first) or text block under a point."""
        for use in reversed(self.images(index)):
            x0, y0, x1, y1 = use.rect
            if x0 <= p.x() <= x1 and y0 <= p.y() <= y1:
                # Text drawn over a background picture wins: prefer a block inside it.
                block = self._block_at(index, p)
                if block is not None and _area(block.rect) < _area(use.rect) * 0.5:
                    return block
                return use
        return self._block_at(index, p)

    def _block_at(self, index: int, p: QPointF) -> TextBlock | None:
        for b in self.blocks(index):
            x0, y0, x1, y1 = b.rect
            if x0 - 1 <= p.x() <= x1 + 1 and y0 - 1 <= p.y() <= y1 + 1:
                return b
        return None

    def handle_at(self, index: int, p: QPointF) -> int | None:
        from .annotation_controller import HANDLE_PX, _handles

        if not self.image_sel or self.image_sel[0] != index:
            return None
        r = HANDLE_PX / self.controller._px()
        for k, h in enumerate(_handles(self.image_sel[1].rect)):
            if abs(p.x() - h.x()) <= r and abs(p.y() - h.y()) <= r:
                return k
        return None

    def cursor(self, index: int, p: QPointF) -> Qt.CursorShape:
        from .annotation_controller import _HANDLE_CURSORS

        h = self.handle_at(index, p)
        if h is not None:
            return _HANDLE_CURSORS[h]
        item = self.item_at(index, p)
        if isinstance(item, ImageUse):
            return Qt.CursorShape.SizeAllCursor
        if isinstance(item, TextBlock):
            return Qt.CursorShape.IBeamCursor
        return Qt.CursorShape.ArrowCursor

    def set_hover(self, index: int | None, p: QPointF | None) -> None:
        item = self.item_at(index, p) if index is not None else None
        new = (index, item) if item is not None else None
        if new != self.hover:
            self.hover = new
            self.view.viewport().update()

    # ---- mouse (called by the controller while the Edit Content tool is active) ----

    def press(self, index: int, p: QPointF) -> dict | None:
        """Start an interaction; returns the drag state for the controller, if any."""
        self.commit()
        handle = self.handle_at(index, p)
        if handle is not None:
            use = self.image_sel[1]
            aspect = (use.rect[2] - use.rect[0]) / max(use.rect[3] - use.rect[1], 1e-6)
            return {"mode": "content-resize", "page": index, "handle": handle, "start": p, "orig": use.rect,
                    "rect": use.rect, "aspect": aspect}
        item = self.item_at(index, p)
        if isinstance(item, ImageUse):
            self.image_sel = (index, item)
            self.view.viewport().update()
            return {"mode": "content-move", "page": index, "start": p, "cur": p, "moved": False}
        self.image_sel = None
        if isinstance(item, TextBlock):
            self.edit(index, item)
        self.view.viewport().update()
        return None

    def drag_rect(self, d: dict):
        if d["mode"] == "content-resize":
            return d["rect"]
        x0, y0, x1, y1 = self.image_sel[1].rect
        dx, dy = d["cur"].x() - d["start"].x(), d["cur"].y() - d["start"].y()
        return (x0 + dx, y0 + dy, x1 + dx, y1 + dy)

    def move(self, d: dict, p: QPointF) -> None:
        from .annotation_controller import DRAG_THRESHOLD_PX, _resize_rect

        if d["mode"] == "content-move":
            d["cur"] = p
            dist = math.hypot(p.x() - d["start"].x(), p.y() - d["start"].y()) * self.controller._px()
            d["moved"] = d["moved"] or dist >= DRAG_THRESHOLD_PX
        else:
            d["rect"] = _resize_rect(d["orig"], d["handle"], p.x() - d["start"].x(), p.y() - d["start"].y(),
                                     d["aspect"])

    def release(self, d: dict) -> None:
        if not self.image_sel:
            return
        index, use = self.image_sel
        if d["mode"] == "content-move" and not d["moved"]:
            return
        rect = self.drag_rect(d)
        if rect != use.rect:
            self.controller._execute(TransformImage(self.doc.page_ids[index], use, rect))

    # ---- picture actions ----------------------------------------------------------

    def delete_selected(self) -> bool:
        if not self.image_sel:
            return False
        index, use = self.image_sel
        self.image_sel = None
        return self.controller._execute(DeleteImage(self.doc.page_ids[index], use))

    def replace(self, index: int, use: ImageUse, data: bytes) -> bool:
        return self.controller._execute(ReplaceImage(self.doc.page_ids[index], use, data))

    def select_image(self, index: int, use: ImageUse) -> None:
        self.image_sel = (index, use)
        self.view.viewport().update()

    # ---- the text editor ----------------------------------------------------------

    @property
    def editing(self) -> tuple[int, TextBlock] | None:
        return self._editing

    def edit(self, index: int, block: TextBlock) -> None:
        self.commit()
        x0, y0, x1, y1 = block.rect
        w, h = x1 - x0, y1 - y0
        page_rotation = self.doc.pdf[index].rotation
        if (block.angle + page_rotation) % 180:  # text runs up/down on screen: edit it horizontally
            w, h = max(w, h), min(w, h) * 2
        editor = QPlainTextEdit()
        editor.setPlainText(block.text)
        editor.setFrameShape(QFrame.Shape.NoFrame)
        editor.document().setDocumentMargin(1)
        editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        family = "Courier New" if block.mono else ("Times New Roman" if block.serif else "Arial")
        font = QFont(family)
        font.setStyleHint(QFont.StyleHint.Monospace if block.mono else
                          QFont.StyleHint.Serif if block.serif else QFont.StyleHint.SansSerif)
        font.setPixelSize(max(4, round(block.size)))  # scene units are points
        font.setBold(block.bold)
        font.setItalic(block.italic)
        editor.setFont(font)
        r, g, b = (round(c * 255) for c in block.color)
        editor.setStyleSheet(EDITOR_STYLE + f" color: rgb({r},{g},{b});")
        editor.setFixedWidth(max(round(w) + 4, 40))
        editor.setToolTip("Ctrl+Enter or click elsewhere to apply, Esc to cancel")
        editor.installEventFilter(self)

        proxy = QGraphicsProxyWidget(self.view._items[index])
        proxy.setWidget(editor)
        proxy.setPos(x0 - 2, y0 - 1)
        proxy.setZValue(10)
        self._proxy = proxy
        self._editing = (index, block)
        self._min_h = max(round(h) + 4, round(block.size * 1.6))
        editor.document().contentsChanged.connect(self._fit_height)
        self._fit_height()
        self.view.show_rect(index, block.rect)
        self.view.setFocus()
        proxy.setFocus()
        editor.setFocus()
        editor.moveCursor(editor.textCursor().MoveOperation.End)
        self.view.viewport().update()

    def _fit_height(self) -> None:
        editor = self._proxy.widget() if self._proxy else None
        if isinstance(editor, QPlainTextEdit):
            lines = editor.document().documentLayout().documentSize().height()  # in lines
            line_h = editor.fontMetrics().lineSpacing()
            editor.setFixedHeight(max(self._min_h, round(lines * line_h + 6)))

    def _close(self) -> None:
        proxy, self._proxy, self._editing = self._proxy, None, None
        if proxy is not None:
            editor = proxy.widget()
            if editor is not None:
                editor.removeEventFilter(self)
            if proxy.scene() is not None:
                proxy.scene().removeItem(proxy)
            proxy.deleteLater()
            self.view.setFocus()
            self.view.viewport().update()

    def cancel(self) -> None:
        self._close()

    def commit(self) -> bool:
        if self._editing is None:
            return False
        index, block = self._editing
        editor = self._proxy.widget()
        text = editor.toPlainText() if isinstance(editor, QPlainTextEdit) else block.text
        self._close()
        if text == block.text:
            return False
        cmd = ReplaceTextBlock(self.doc.page_ids[index], block, text)
        if self.controller._execute(cmd) and cmd.font_used and not cmd.font_used.startswith("original"):
            self.controller.message.emit(f"Text set in {cmd.font_used} (the original font lacks some characters)")
        return True

    def is_editor_item(self, item) -> bool:
        return item is not None and self._proxy is not None and (item is self._proxy or self._proxy.isAncestorOf(item))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if self._proxy is None or obj is not self._proxy.widget():
            return False
        t = event.type()
        if t == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                    event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.commit()
                return True
        elif t == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
            self.commit()
        return False

    # ---- painting -----------------------------------------------------------------

    def paint(self, painter: QPainter, index: int, drag: dict | None) -> None:
        px = self.controller._px()
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.hover and self.hover[0] == index and not drag and not self._editing:
            item = self.hover[1]
            if not (self.image_sel and item is self.image_sel[1]):
                painter.setPen(QPen(QColor(0, 120, 215, 150), 1 / px, Qt.PenStyle.DashLine))
                x0, y0, x1, y1 = item.rect
                painter.drawRect(QRectF(x0 - 1, y0 - 1, x1 - x0 + 2, y1 - y0 + 2))
        if self.image_sel and self.image_sel[0] == index:
            from .annotation_controller import HANDLE_PX, _handles

            use = self.image_sel[1]
            rect = use.rect
            if drag and drag["mode"].startswith("content-") and (drag["mode"] == "content-resize" or drag["moved"]):
                rect = self.drag_rect(drag)
                self.controller._paint_ghost(painter, index, use.rect, rect)
            painter.setPen(QPen(OUTLINE, 1.5 / px, Qt.PenStyle.DashLine))
            x0, y0, x1, y1 = rect
            painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
            r = HANDLE_PX / 2 / px
            painter.setPen(QPen(OUTLINE, 1 / px))
            painter.setBrush(QColor("white"))
            for h in _handles(rect):
                painter.drawRect(QRectF(h.x() - r, h.y() - r, 2 * r, 2 * r))
        painter.restore()


def _area(r) -> float:
    return max(r[2] - r[0], 0) * max(r[3] - r[1], 0)
