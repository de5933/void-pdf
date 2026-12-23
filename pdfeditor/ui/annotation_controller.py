"""Mouse interaction for annotation tools, selection and text selection on a PageView.

The controller works in page coordinates (displayed points). It never edits the PDF
directly: every change is a core command run through Document.execute().
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QInputDialog

from pdfeditor.core import Event, fit_signature
from pdfeditor.core.redaction import mark_areas
from pdfeditor.core.annotations import (
    MARKUP_KINDS,
    AddAnnotation,
    AnnotInfo,
    AnnotSpec,
    AnnotStyle,
    DeleteAnnotations,
    TextLayout,
    list_annotations,
    move_annotation,
    resize_annotation,
    restyle_annotation,
    set_annotation_text,
)

from .content_editor import ContentEditor
from .form_filler import FormFiller
from .tools import ToolSettings

if TYPE_CHECKING:
    from .page_view import PageView

HANDLE_PX = 8
DRAG_THRESHOLD_PX = 4
MIN_SHAPE_PT = 3
DEFAULT_TEXTBOX = (220, 40)
TEXT_SEL_COLOR = QColor(0, 120, 215, 70)

_HANDLE_CURSORS = [
    Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeVerCursor, Qt.CursorShape.SizeBDiagCursor,
    Qt.CursorShape.SizeHorCursor, Qt.CursorShape.SizeFDiagCursor, Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.SizeBDiagCursor, Qt.CursorShape.SizeHorCursor,
]


def qcolor(color, alpha: float = 1.0) -> QColor:
    c = QColor.fromRgbF(*color)
    c.setAlphaF(alpha)
    return c


def _handles(rect) -> list[QPointF]:
    """Handle positions clockwise from top-left: TL, T, TR, R, BR, B, BL, L."""
    x0, y0, x1, y1 = rect
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    return [QPointF(x0, y0), QPointF(xm, y0), QPointF(x1, y0), QPointF(x1, ym),
            QPointF(x1, y1), QPointF(xm, y1), QPointF(x0, y1), QPointF(x0, ym)]


def _resize_rect(rect, handle: int, dx: float, dy: float, aspect: float | None = None):
    x0, y0, x1, y1 = rect
    if handle in (0, 6, 7):
        x0 += dx
    if handle in (2, 3, 4):
        x1 += dx
    if handle in (0, 1, 2):
        y0 += dy
    if handle in (4, 5, 6):
        y1 += dy
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if x1 - x0 < MIN_SHAPE_PT:
        x1 = x0 + MIN_SHAPE_PT
    if y1 - y0 < MIN_SHAPE_PT:
        y1 = y0 + MIN_SHAPE_PT
    if aspect:  # width / height to preserve (signatures)
        if handle in (1, 5):  # top/bottom edge: height drives width
            x1 = x0 + (y1 - y0) * aspect
        elif handle in (0, 1, 2):  # top row: keep the bottom edge fixed
            y0 = y1 - (x1 - x0) / aspect
        else:
            y1 = y0 + (x1 - x0) / aspect
    return (x0, y0, x1, y1)


def _seg_dist(p: QPointF, a, b) -> float:
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p.x() - ax) * vx + (p.y() - ay) * vy) / L2))
    return math.hypot(p.x() - (ax + t * vx), p.y() - (ay + t * vy))


class AnnotationController(QObject):
    selection_changed = Signal()
    message = Signal(str)

    def __init__(self, view: PageView, tools: ToolSettings) -> None:
        super().__init__(view)
        self.view = view
        self.doc = view.doc
        self.tools = tools
        self.selected: tuple[int, AnnotInfo] | None = None  # (page index, info)
        self.text_sel: tuple[int, tuple[int, int]] | None = None  # (page index, char range)
        self._drag: dict | None = None
        self._hover: tuple[int, QPointF] | None = None  # for the picture placement preview
        self._sig_pix: tuple[bytes, QPixmap] | None = None
        self._annots: dict[int, list[AnnotInfo]] = {}
        self._layouts: dict[int, TextLayout] = {}
        self.forms = FormFiller(view, self)
        self.content = ContentEditor(view, self)
        self.doc.add_listener(self._on_doc_event)

    def shutdown(self) -> None:
        self.forms.shutdown()
        self.content.shutdown()
        self.doc.remove_listener(self._on_doc_event)

    # ---- caches -------------------------------------------------------------------

    def annotations(self, index: int) -> list[AnnotInfo]:
        if index not in self._annots:
            self._annots[index] = list_annotations(self.doc, index)
        return self._annots[index]

    def layout(self, index: int) -> TextLayout:
        if index not in self._layouts:
            self._layouts[index] = TextLayout(self.doc, index)
        return self._layouts[index]

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event is Event.STRUCTURE:
            self._annots.clear()
            self._layouts.clear()
            self._drag = None
            self.text_sel = None
            self._set_selected(None)
        elif event is Event.CONTENT:
            pages = set(data or [])
            for i in pages:
                self._annots.pop(i, None)
                self._layouts.pop(i, None)
            if self.text_sel and self.text_sel[0] in pages:
                self.text_sel = None
            if self.selected and self.selected[0] in pages:
                i, info = self.selected
                fresh = next((a for a in self.annotations(i) if a.nm == info.nm), None)
                self._set_selected((i, fresh) if fresh else None)

    def _set_selected(self, sel: tuple[int, AnnotInfo] | None) -> None:
        self.selected = sel
        self.selection_changed.emit()
        self.view.viewport().update()

    # ---- helpers ------------------------------------------------------------------

    def _px(self) -> float:
        """Logical pixels per point at the current zoom."""
        return self.view.transform().m11() or 1.0

    def _execute(self, cmd) -> bool:
        try:
            self.doc.execute(cmd)
        except (ValueError, KeyError, IndexError) as e:
            self.message.emit(str(e))
            return False
        return True

    def _page_id(self, index: int) -> int:
        return self.doc.page_ids[index]

    def annot_at(self, index: int, p: QPointF) -> AnnotInfo | None:
        tol = 4 / self._px()
        for a in reversed(self.annotations(index)):
            if a.subtype in ("Line", "Ink") and a.paths:
                if any(_seg_dist(p, s, e) <= tol + 2 for path in a.paths for s, e in pairwise(path)):
                    return a
                continue
            x0, y0, x1, y1 = a.rect
            if x0 - tol <= p.x() <= x1 + tol and y0 - tol <= p.y() <= y1 + tol:
                return a
        return None

    def _handle_at(self, index: int, p: QPointF) -> int | None:
        if not self.selected or self.selected[0] != index or not self.selected[1].resizable:
            return None
        r = HANDLE_PX / self._px()
        for k, h in enumerate(_handles(self.selected[1].rect)):
            if abs(p.x() - h.x()) <= r and abs(p.y() - h.y()) <= r:
                return k
        return None

    # ---- mouse --------------------------------------------------------------------

    @property
    def dragging(self) -> bool:
        return self._drag is not None

    @property
    def drag_page(self) -> int | None:
        return self._drag["page"] if self._drag else None

    def press(self, index: int, p: QPointF) -> None:
        tool = self.tools.tool
        if tool == "select":
            handle = self._handle_at(index, p)
            if handle is not None:
                rect = self.selected[1].rect
                aspect = (rect[2] - rect[0]) / (rect[3] - rect[1]) if self.selected[1].keep_aspect else None
                self._drag = {"mode": "resize", "page": index, "handle": handle, "start": p, "orig": rect,
                              "rect": rect, "aspect": aspect}
                return
            a = self.annot_at(index, p)
            if a is not None:
                self.text_sel = None
                self._set_selected((index, a))
                self._drag = {"mode": "move", "page": index, "start": p, "cur": p, "moved": False}
                return
            self._set_selected(None)
            self.text_sel = None
            f = self.forms.field_at(index, p)
            if f is not None:
                self.view.viewport().update()
                self.forms.activate(index, f)
                return
            if self.layout(index):
                self._drag = {"mode": "text", "page": index, "start": p}
        elif tool == "edit":
            self._set_selected(None)
            self.text_sel = None
            self._drag = self.content.press(index, p)
        elif tool in MARKUP_KINDS or (tool == "redact" and self.layout(index).hit((p.x(), p.y()))):
            self._set_selected(None)
            self.text_sel = None
            self._drag = {"mode": "text", "page": index, "start": p}
        elif tool == "redact":
            self._set_selected(None)
            self.text_sel = None
            self._drag = {"mode": "shape", "page": index, "start": p, "cur": p}
        elif tool == "ink":
            self._drag = {"mode": "ink", "page": index, "points": [p]}
        elif tool in ("rect", "ellipse", "line", "arrow", "textbox"):
            self._drag = {"mode": "shape", "page": index, "start": p, "cur": p}
        elif tool == "note":
            self._drag = {"mode": "note", "page": index, "start": p}
        elif tool == "place" and self.tools.place_image:
            self._drag = {"mode": "place", "page": index, "start": p, "cur": p}
        self.view.viewport().update()

    def move(self, p: QPointF) -> None:
        d = self._drag
        if d is None:
            return
        mode = d["mode"]
        if mode.startswith("content-"):
            self.content.move(d, p)
        elif mode == "text":
            sel = self.layout(d["page"]).select((d["start"].x(), d["start"].y()), (p.x(), p.y()))
            self.text_sel = (d["page"], sel) if sel else None
        elif mode == "ink":
            last = d["points"][-1]
            if math.hypot(p.x() - last.x(), p.y() - last.y()) * self._px() >= 1.5:
                d["points"].append(p)
        elif mode in ("shape", "move", "place"):
            d["cur"] = p
            if mode == "move":
                dist = math.hypot(p.x() - d["start"].x(), p.y() - d["start"].y()) * self._px()
                d["moved"] = d["moved"] or dist >= DRAG_THRESHOLD_PX
        elif mode == "resize":
            d["rect"] = _resize_rect(d["orig"], d["handle"], p.x() - d["start"].x(), p.y() - d["start"].y(), d["aspect"])
        self.view.viewport().update()

    def release(self, p: QPointF) -> None:
        d = self._drag
        if d is None:
            return
        if d["mode"] != "note":
            self.move(p)  # include the final pointer position
        self._drag = None
        mode, index = d["mode"], d["page"]
        pid = self._page_id(index)
        tool = self.tools.tool
        style = self._style_copy(tool)
        if mode.startswith("content-"):
            self.content.release(d)
        elif mode == "text":
            if (tool in MARKUP_KINDS or tool == "redact") and self.text_sel:
                self.apply_markup(tool)
        elif mode == "ink":
            pts = [(q.x(), q.y()) for q in d["points"]]
            if len(pts) >= 2:
                self._execute(AddAnnotation(pid, AnnotSpec("ink", style, paths=[pts])))
        elif mode == "shape":
            s, c = d["start"], d["cur"]
            big = abs(c.x() - s.x()) >= MIN_SHAPE_PT or abs(c.y() - s.y()) >= MIN_SHAPE_PT
            if tool == "redact":
                if big:
                    rect = (min(s.x(), c.x()), min(s.y(), c.y()), max(s.x(), c.x()), max(s.y(), c.y()))
                    self._execute(mark_areas(self.doc, [(index, rect)]))
            elif tool in ("line", "arrow"):
                if big:
                    self._execute(AddAnnotation(pid, AnnotSpec(tool, style, paths=[[(s.x(), s.y()), (c.x(), c.y())]])))
            else:
                rect = (min(s.x(), c.x()), min(s.y(), c.y()), max(s.x(), c.x()), max(s.y(), c.y()))
                if tool == "textbox":
                    if not big:
                        rect = (s.x(), s.y(), s.x() + DEFAULT_TEXTBOX[0], s.y() + DEFAULT_TEXTBOX[1])
                    text, ok = QInputDialog.getMultiLineText(self.view, "Text Box", "Text:")
                    if ok and text.strip():
                        self._execute(AddAnnotation(pid, AnnotSpec("textbox", style, rect=rect, text=text)))
                elif big:
                    self._execute(AddAnnotation(pid, AnnotSpec(tool, style, rect=rect)))
        elif mode == "note":
            self.add_note_at(index, d["start"])
        elif mode == "place":
            self._place(index, self._place_rect(index, d["start"], d["cur"]))
        elif mode == "move" and d["moved"] and self.selected:
            dx, dy = d["cur"].x() - d["start"].x(), d["cur"].y() - d["start"].y()
            self._execute(move_annotation(pid, self.selected[1].nm, dx, dy))
        elif mode == "resize" and self.selected and d["rect"] != d["orig"]:
            self._execute(resize_annotation(pid, self.selected[1].nm, d["orig"], d["rect"]))
        self.view.viewport().update()

    def double_click(self, index: int, p: QPointF) -> None:
        if self.tools.tool != "select":
            return
        a = self.annot_at(index, p)
        if a is not None and a.text_editable:
            self.edit_text(index, a)

    # ---- used by the double-click and the right-click menu -------------------------

    def edit_text(self, index: int, a: AnnotInfo) -> None:
        self._set_selected((index, a))
        title = "Text Box" if a.subtype == "FreeText" else "Sticky Note"
        text, ok = QInputDialog.getMultiLineText(self.view, title, "Text:", a.contents)
        if ok and text != a.contents:
            self._execute(set_annotation_text(self._page_id(index), a.nm, text))

    def add_note_at(self, index: int, q: QPointF) -> None:
        text, ok = QInputDialog.getMultiLineText(self.view, "Sticky Note", "Note:")
        if ok:
            spec = AnnotSpec("note", self._style_copy("note"), rect=(q.x(), q.y(), q.x(), q.y()), text=text)
            self._execute(AddAnnotation(self._page_id(index), spec))

    def place_at(self, index: int, center: QPointF) -> None:
        """Place the picture being placed (see ToolSettings.start_placing) centred on a point."""
        self._place(index, self._place_rect(index, center, center))

    def _place(self, index: int, rect) -> None:
        cmd = AddAnnotation(self._page_id(index), AnnotSpec(self.tools.place_kind, rect=rect, image=self.tools.place_image))
        if self._execute(cmd):
            self.tools.set_tool("select")
            fresh = next((a for a in self.annotations(index) if a.nm == cmd.nm), None)
            self._set_selected((index, fresh) if fresh else None)

    def select(self, index: int, a: AnnotInfo | None) -> None:
        self._set_selected((index, a) if a else None)

    def selection_contains(self, index: int, p: QPointF) -> bool:
        """Whether a point is on the selected text."""
        if not self.text_sel or self.text_sel[0] != index:
            return False
        return any(x0 - 2 <= p.x() <= x1 + 2 and y0 - 2 <= p.y() <= y1 + 2
                   for x0, y0, x1, y1 in self.layout(index).rects(self.text_sel[1]))

    def selected_text(self) -> str:
        return self.layout(self.text_sel[0]).text(self.text_sel[1]) if self.text_sel else ""

    def _place_rect(self, index: int, start: QPointF, cur: QPointF):
        """Click: default size centred on the point. Drag: fit the image into the dragged width."""
        img = self.tools.place_image
        w, h = self.doc.page_size(index)
        width = abs(cur.x() - start.x())
        if width * self._px() < DRAG_THRESHOLD_PX * 2:
            return fit_signature(img, (start.x(), start.y()), width=min(self.tools.place_width, w), bounds=(w, h))
        x0 = min(start.x(), cur.x())
        rect = fit_signature(img, (0, 0), width=width)
        rh = rect[3] - rect[1]
        y0 = start.y() if cur.y() >= start.y() else start.y() - rh
        return (x0, y0, x0 + width, y0 + rh)

    def _place_pixmap(self) -> QPixmap | None:
        img = self.tools.place_image
        if not img:
            return None
        if self._sig_pix is None or self._sig_pix[0] is not img:
            self._sig_pix = (img, QPixmap.fromImage(QImage.fromData(img)))
        return self._sig_pix[1]

    def hover(self, index: int | None, p: QPointF | None) -> None:
        if self.tools.tool == "edit":
            self.content.set_hover(index, p)
        elif self.content.hover is not None:
            self.content.set_hover(None, None)
        if self.tools.tool == "place":
            old = self._hover
            self._hover = (index, p) if index is not None else None
            if old != self._hover:
                self.view.viewport().update()
        elif self._hover is not None:
            self._hover = None
            self.view.viewport().update()

    def cursor(self, index: int | None, p: QPointF | None) -> Qt.CursorShape:
        tool = self.tools.tool
        if index is None:
            return Qt.CursorShape.ArrowCursor
        if tool == "select":
            h = self._handle_at(index, p)
            if h is not None:
                return _HANDLE_CURSORS[h]
            if self.annot_at(index, p) is not None:
                return Qt.CursorShape.SizeAllCursor
            f = self.forms.field_at(index, p)
            if f is not None:
                return self.forms.cursor(f)
            if self.layout(index).hit((p.x(), p.y())):
                return Qt.CursorShape.IBeamCursor
            return Qt.CursorShape.ArrowCursor
        if tool == "edit":
            return self.content.cursor(index, p)
        if tool in MARKUP_KINDS or (tool == "redact" and self.layout(index).hit((p.x(), p.y()))):
            return Qt.CursorShape.IBeamCursor
        return Qt.CursorShape.CrossCursor

    # ---- actions ------------------------------------------------------------------

    def _style_copy(self, tool: str) -> AnnotStyle:
        s = self.tools.style(tool)
        return AnnotStyle(tuple(s.color), s.width, s.opacity, s.fontsize)

    def apply_markup(self, kind: str) -> bool:
        """Highlight/underline/strike (or mark for redaction) the current text selection."""
        if not self.text_sel:
            return False
        index, sel = self.text_sel
        rects = self.layout(index).rects(sel)
        self.text_sel = None
        if not rects:
            return False
        if kind == "redact":  # one mark per line, each adjustable on its own
            return self._execute(mark_areas(self.doc, [(index, r) for r in rects]))
        return self._execute(AddAnnotation(self._page_id(index), AnnotSpec(kind, self._style_copy(kind), rects=rects)))

    # ---- editors over the page (form fields, content text) -------------------------

    @property
    def editing(self) -> bool:
        return bool(self.forms.editing or self.content.editing)

    def commit_edits(self) -> None:
        self.forms.commit()
        self.content.commit()

    def is_editor_item(self, item) -> bool:
        return self.forms.is_editor_item(item) or self.content.is_editor_item(item)

    def copy_text(self) -> bool:
        if not self.text_sel:
            return False
        index, sel = self.text_sel
        QApplication.clipboard().setText(self.layout(index).text(sel))
        return True

    def delete_selected(self) -> bool:
        if self.tools.tool == "edit" and self.content.image_sel:
            return self.content.delete_selected()
        if not self.selected:
            return False
        index, info = self.selected
        self._set_selected(None)
        return self._execute(DeleteAnnotations([(self._page_id(index), info.nm)]))

    def restyle_selected(self, color=None, width=None) -> bool:
        if not self.selected:
            return False
        index, info = self.selected
        return self._execute(restyle_annotation(self._page_id(index), info.nm, color=color, width=width))

    def escape(self) -> None:
        self.forms.cancel()
        self.content.cancel()
        self.content.image_sel = None
        self._drag = None
        self.text_sel = None
        self._set_selected(None)
        self.tools.set_tool("select")

    # ---- painting -----------------------------------------------------------------

    def paint(self, painter: QPainter, index: int) -> None:
        px = self._px()
        self.forms.paint(painter, index)
        if self.text_sel and self.text_sel[0] == index:
            painter.setPen(Qt.PenStyle.NoPen)
            tool = self.tools.tool
            fill = qcolor(self.tools.style(tool).color, 0.35) if tool in (*MARKUP_KINDS, "redact") else TEXT_SEL_COLOR
            painter.setBrush(fill)
            for x0, y0, x1, y1 in self.layout(index).rects(self.text_sel[1]):
                painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))

        d = self._drag
        if self.tools.tool == "edit" or self.content.image_sel:
            self.content.paint(painter, index, d if d and d["page"] == index else None)
        if d and d["page"] == index and not d["mode"].startswith("content-"):
            self._paint_drag(painter, index, d)
        if self.tools.tool == "place" and (pix := self._place_pixmap()) is not None:
            rect = None
            if d and d["mode"] == "place" and d["page"] == index:
                rect = self._place_rect(index, d["start"], d["cur"])
            elif not d and self._hover and self._hover[0] == index:
                rect = self._place_rect(index, self._hover[1], self._hover[1])
            if rect:
                painter.save()
                painter.setOpacity(0.6)
                painter.drawPixmap(QRectF(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]), pix, QRectF(pix.rect()))
                painter.restore()

        if self.selected and self.selected[0] == index:
            info = self.selected[1]
            rect = info.rect
            if d and d["mode"] == "move" and d["moved"]:
                dx, dy = d["cur"].x() - d["start"].x(), d["cur"].y() - d["start"].y()
                rect = (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)
                self._paint_ghost(painter, index, info.rect, rect)
            elif d and d["mode"] == "resize":
                rect = d["rect"]
                self._paint_ghost(painter, index, info.rect, rect)
            pen = QPen(QColor(0, 120, 215), 1.5 / px, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            m = 2 / px
            painter.drawRect(QRectF(rect[0] - m, rect[1] - m, rect[2] - rect[0] + 2 * m, rect[3] - rect[1] + 2 * m))
            if info.resizable:
                r = HANDLE_PX / 2 / px
                painter.setPen(QPen(QColor(0, 120, 215), 1 / px))
                painter.setBrush(QColor("white"))
                for h in _handles(rect):
                    painter.drawRect(QRectF(h.x() - r, h.y() - r, 2 * r, 2 * r))

    def _paint_ghost(self, painter: QPainter, index: int, old, new) -> None:
        """Draw the annotation's current pixels at its new position while dragging."""
        pix = self.view.service.fallback(index)
        if pix is None:
            return
        w, h = self.doc.page_size(index)
        sx, sy = pix.width() / w, pix.height() / h
        src = QRectF(old[0] * sx, old[1] * sy, (old[2] - old[0]) * sx, (old[3] - old[1]) * sy)
        painter.save()
        painter.setOpacity(0.6)
        painter.drawPixmap(QRectF(new[0], new[1], new[2] - new[0], new[3] - new[1]), pix, src)
        painter.restore()

    def _paint_drag(self, painter: QPainter, index: int, d: dict) -> None:
        tool = self.tools.tool
        style = self.tools.style(tool)
        color = qcolor(style.color)
        pen = QPen(color, max(style.width, 0.5))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        mode = d["mode"]
        if mode == "ink":
            path = QPainterPath(d["points"][0])
            for q in d["points"][1:]:
                path.lineTo(q)
            painter.setPen(pen)
            painter.drawPath(path)
        elif mode == "shape":
            s, c = d["start"], d["cur"]
            if tool in ("line", "arrow"):
                painter.setPen(pen)
                painter.drawLine(s, c)
                if tool == "arrow" and (s != c):
                    ang = math.atan2(c.y() - s.y(), c.x() - s.x())
                    L = max(8.0, style.width * 4)
                    for da in (math.radians(150), math.radians(-150)):
                        painter.drawLine(c, QPointF(c.x() + L * math.cos(ang + da), c.y() + L * math.sin(ang + da)))
            else:
                rect = QRectF(s, c).normalized()
                if tool == "textbox":
                    painter.setPen(QPen(QColor(0, 120, 215), 1 / self._px(), Qt.PenStyle.DashLine))
                    painter.setBrush(QBrush(QColor(0, 120, 215, 25)))
                    painter.drawRect(rect)
                elif tool == "ellipse":
                    painter.setPen(pen)
                    painter.drawEllipse(rect)
                else:
                    painter.setPen(pen)
                    painter.drawRect(rect)
