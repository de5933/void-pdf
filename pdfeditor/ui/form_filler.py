"""Filling in form fields on a PageView.

Click a field with the Select tool: check boxes and radio buttons toggle, combo and list
boxes show their choices in a menu, text fields get an editor placed over the field (a
QGraphicsProxyWidget child of the page item, so it zooms and scrolls with the page).
Enter (Ctrl+Enter in multi-line fields) or clicking elsewhere commits, Esc cancels, Tab /
Shift+Tab commit and move to the next / previous text field. Every change is one
SetFieldValue command, so it can be undone like any other edit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsProxyWidget,
    QInputDialog,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QWidget,
)

from pdfeditor.core import Event, FieldInfo, SetFieldValue, list_fields

if TYPE_CHECKING:
    from .annotation_controller import AnnotationController
    from .page_view import PageView

FIELD_TINT = QColor(0, 120, 215, 28)
EDITOR_STYLE = "background: white; color: black; border: 1px solid #0078d7; padding: 0px; margin: 0px;"


class FormFiller(QObject):
    def __init__(self, view: PageView, controller: AnnotationController) -> None:
        super().__init__(controller)
        self.view = view
        self.controller = controller
        self.doc = view.doc
        self._fields: dict[int, list[FieldInfo]] = {}
        self._proxy: QGraphicsProxyWidget | None = None
        self._editing: tuple[int, FieldInfo] | None = None  # (page index, field)
        self.doc.add_listener(self._on_doc_event)

    def shutdown(self) -> None:
        self.cancel()
        self.doc.remove_listener(self._on_doc_event)

    # ---- fields -------------------------------------------------------------------

    def fields(self, index: int) -> list[FieldInfo]:
        if index not in self._fields:
            self._fields[index] = list_fields(self.doc, index)
        return self._fields[index]

    def field_at(self, index: int, p: QPointF) -> FieldInfo | None:
        for f in reversed(self.fields(index)):
            x0, y0, x1, y1 = f.rect
            if x0 <= p.x() <= x1 and y0 <= p.y() <= y1:
                return f
        return None

    def _on_doc_event(self, event: Event, data: object) -> None:
        if event is Event.STRUCTURE:
            self._fields.clear()
            self.cancel()  # its page item is about to be destroyed
        elif event is Event.CONTENT:
            for i in data or []:
                self._fields.pop(i, None)
            self.cancel()  # a relayout (rotation) would destroy the editor; never edit stale fields

    # ---- clicking -----------------------------------------------------------------

    def cursor(self, f: FieldInfo) -> Qt.CursorShape:
        if not f.fillable:
            return Qt.CursorShape.ForbiddenCursor if f.readonly else Qt.CursorShape.ArrowCursor
        return Qt.CursorShape.IBeamCursor if f.kind == "text" else Qt.CursorShape.PointingHandCursor

    def activate(self, index: int, f: FieldInfo) -> None:
        """The user clicked field `f` on page `index`."""
        self.commit()
        if f.readonly:
            self.controller.message.emit("This form field is read-only")
            return
        if f.kind == "signature":
            self.controller.message.emit("Digital signature fields aren't supported yet; use Sign to place a signature")
            return
        if not f.fillable:
            self.controller.message.emit("This kind of form field can't be filled in")
            return
        pid = self.doc.page_ids[index]
        if f.kind == "checkbox":
            self._set(pid, f, not f.checked, "Check Box" if not f.checked else "Uncheck Box")
        elif f.kind == "radio":
            if not f.checked:
                self._set(pid, f, True, "Choose Option")
        elif f.kind in ("combobox", "listbox"):
            self._choose(index, f)
        elif f.kind == "text":
            self.edit(index, f)

    def _set(self, page_id: int, f: FieldInfo, value, label: str = "Fill Form Field") -> bool:
        return self.controller._execute(SetFieldValue(page_id, f.ordinal, value, label))

    def _choose(self, index: int, f: FieldInfo) -> None:
        menu = QMenu(self.view)
        current = None
        for export, shown in f.options:
            act = menu.addAction(shown or " ")
            act.setCheckable(True)
            act.setChecked(export == f.value)
            act.setData(export)
            if export == f.value:
                current = act
        other = None
        if f.editable_choice:
            if f.options:
                menu.addSeparator()
            other = menu.addAction("Type a Value…")
        if not menu.actions():
            self.controller.message.emit("This list has no choices")
            return
        x0, _, _, y1 = f.rect
        item = self.view._items[index]
        pos = self.view.viewport().mapToGlobal(self.view.mapFromScene(item.mapToScene(QPointF(x0, y1))))
        chosen = self._exec_menu(menu, pos, current)
        if chosen is None:
            return
        if chosen is other:
            text, ok = QInputDialog.getText(self.view, "Form Field", f.name or "Value:", text=f.display_value())
            if not ok:
                return
            value = text
        else:
            value = chosen.data()
        if value != f.value:
            self._set(self.doc.page_ids[index], f, value, "Choose Option")

    @staticmethod
    def _exec_menu(menu: QMenu, pos, current):
        """Separate so tests can replace the modal menu."""
        return menu.exec(pos, current)

    # ---- the text editor ----------------------------------------------------------

    @property
    def editing(self) -> tuple[int, FieldInfo] | None:
        return self._editing

    def edit(self, index: int, f: FieldInfo) -> None:
        self.commit()
        x0, y0, x1, y1 = f.rect
        w, h = max(x1 - x0, 8.0), max(y1 - y0, 6.0)
        if f.multiline:
            editor: QWidget = QPlainTextEdit()
            editor.setPlainText(f.value)
            editor.setFrameShape(QFrame.Shape.NoFrame)
            editor.document().setDocumentMargin(1)
            editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            editor = QLineEdit(f.value)
            editor.setFrame(False)
            editor.setTextMargins(1, 0, 1, 0)
            if f.max_len:
                editor.setMaxLength(f.max_len)
            if f.password:
                editor.setEchoMode(QLineEdit.EchoMode.Password)
            editor.selectAll()
        # Scene units are points, so a pixel size in points matches the page at any zoom.
        size = f.fontsize or (min(h * 0.7, 12.0) if not f.multiline else 11.0)
        font = QFont(editor.font())
        font.setPixelSize(max(4, round(size)))
        editor.setFont(font)
        editor.setStyleSheet(EDITOR_STYLE)
        editor.setFixedSize(round(w), round(h))
        editor.setToolTip(f.name)
        editor.installEventFilter(self)

        proxy = QGraphicsProxyWidget(self.view._items[index])
        proxy.setWidget(editor)
        proxy.setPos(x0, y0)
        proxy.setZValue(10)
        self._proxy = proxy
        self._editing = (index, f)
        self.view.show_rect(index, f.rect)
        self.view.setFocus()
        proxy.setFocus()
        editor.setFocus()
        self.view.viewport().update()

    def _text(self) -> str:
        editor = self._proxy.widget() if self._proxy else None
        if isinstance(editor, QPlainTextEdit):
            return editor.toPlainText()
        return editor.text() if isinstance(editor, QLineEdit) else ""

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
        """Apply the open editor's text, if any. True if an edit was made."""
        if self._editing is None:
            return False
        index, f = self._editing
        text = self._text()
        self._close()  # before executing: the command's CONTENT event must not see the editor
        if text == f.value:
            return False
        return self._set(self.doc.page_ids[index], f, text)

    def is_editor_item(self, item) -> bool:
        return item is not None and self._proxy is not None and (item is self._proxy or self._proxy.isAncestorOf(item))

    def _step(self, forward: bool) -> None:
        """Commit and open the next/previous text field (wrapping round the document)."""
        if self._editing is None:
            return
        index, f = self._editing
        self.commit()
        n = self.doc.page_count
        fields = [(index, g) for g in self.fields(index)]
        start = next((k for k, (_, g) in enumerate(fields) if g.ordinal == f.ordinal), 0)
        order = fields[start + 1:] if forward else list(reversed(fields[:start]))
        for k in range(1, n):  # the other pages, then back round to this one
            i = (index + k) % n if forward else (index - k) % n
            page = [(i, g) for g in self.fields(i)]
            order += page if forward else list(reversed(page))
        order += list(fields[:start]) if forward else list(reversed(fields[start + 1:]))
        for i, g in order:
            if g.kind == "text" and g.fillable:
                self.edit(i, g)
                return

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if self._proxy is None or obj is not self._proxy.widget():
            return False
        t = event.type()
        if t == QEvent.Type.KeyPress:
            key, mods = event.key(), event.modifiers()
            if key == Qt.Key.Key_Escape:
                self.cancel()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if isinstance(obj, QLineEdit) or mods & Qt.KeyboardModifier.ControlModifier:
                    self.commit()
                    return True
            if key == Qt.Key.Key_Tab and not mods & Qt.KeyboardModifier.ControlModifier:
                self._step(True)
                return True
            if key == Qt.Key.Key_Backtab:
                self._step(False)
                return True
        elif t == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
            # Clicking another window or tab; not the editor's own right-click menu.
            self.commit()
        return False

    # ---- painting -----------------------------------------------------------------

    def paint(self, painter: QPainter, index: int) -> None:
        fields = self.fields(index)
        if not fields:
            return
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(FIELD_TINT)
        editing = self._editing[1].ordinal if self._editing and self._editing[0] == index else None
        for f in fields:
            if f.fillable and f.ordinal != editing:
                x0, y0, x1, y1 = f.rect
                painter.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        painter.restore()
