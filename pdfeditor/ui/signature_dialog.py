"""Signature manager: draw or import signatures, pick one to place."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from pdfeditor.core import SignatureStore

INK_COLORS = {"Black": QColor(20, 20, 20), "Blue": QColor(10, 40, 160)}
EXPORT_SCALE = 3  # export at 3x the on-screen pad size for crisp printing


def qimage_to_png(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def crop_transparent(img: QImage, pad: int = 4) -> QImage:
    """Trim fully transparent margins (keeping a little padding)."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    xs, ys = [], []
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if img.pixelColor(x, y).alpha() > 0:
                xs.append(x)
                ys.append(y)
    if not xs:
        return img
    x0, x1 = max(min(xs) - pad, 0), min(max(xs) + pad, w - 1)
    y0, y1 = max(min(ys) - pad, 0), min(max(ys) + pad, h - 1)
    return img.copy(QRect(x0, y0, x1 - x0 + 1, y1 - y0 + 1))


class SignaturePad(QWidget):
    """Freehand drawing surface."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(560, 200)
        self.strokes: list[list[QPointF]] = []
        self.color = INK_COLORS["Black"]
        self.pen_width = 3.0
        self.setCursor(Qt.CursorShape.CrossCursor)

    def clear(self) -> None:
        self.strokes = []
        self.update()

    def is_empty(self) -> bool:
        return not any(len(s) > 1 for s in self.strokes)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.strokes.append([e.position()])
            self.update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if e.buttons() & Qt.MouseButton.LeftButton and self.strokes:
            self.strokes[-1].append(e.position())
            self.update()

    def _paint_strokes(self, p: QPainter, scale: float = 1.0) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(self.color, self.pen_width * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        for stroke in self.strokes:
            if len(stroke) == 1:
                p.drawPoint(stroke[0] * scale)
                continue
            path = QPainterPath(stroke[0] * scale)
            # Smooth with quadratic curves through midpoints.
            for a, b in zip(stroke[1:], stroke[2:]):
                path.quadTo(a * scale, ((a + b) / 2) * scale)
            path.lineTo(stroke[-1] * scale)
            p.drawPath(path)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("white"))
        p.setPen(QPen(QColor(180, 180, 180), 1, Qt.PenStyle.DashLine))
        y = int(self.height() * 0.75)
        p.drawLine(20, y, self.width() - 20, y)
        self._paint_strokes(p)
        p.end()

    def to_png(self) -> bytes:
        img = QImage(self.size() * EXPORT_SCALE, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        self._paint_strokes(p, EXPORT_SCALE)
        p.end()
        return qimage_to_png(crop_transparent(img, pad=4 * EXPORT_SCALE))


class DrawSignatureDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Draw Signature")
        self.pad = SignaturePad()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.pad.clear)
        colors = QHBoxLayout()
        colors.addWidget(QLabel("Ink:"))
        group = QButtonGroup(self)
        for i, (name, c) in enumerate(INK_COLORS.items()):
            rb = QRadioButton(name)
            rb.setChecked(i == 0)
            rb.toggled.connect(lambda on, c=c: self._set_color(c) if on else None)
            group.addButton(rb)
            colors.addWidget(rb)
        colors.addStretch(1)
        colors.addWidget(clear)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Sign above the line with the mouse (or a pen/touchpad)."))
        layout.addWidget(self.pad, 1)
        layout.addLayout(colors)
        layout.addWidget(buttons)

    def _set_color(self, c: QColor) -> None:
        self.pad.color = c
        self.pad.update()

    def accept(self) -> None:
        if self.pad.is_empty():
            QMessageBox.information(self, "Draw Signature", "Draw a signature first.")
            return
        super().accept()


class SignatureManagerDialog(QDialog):
    """List saved signatures; draw/import/delete; 'Place' returns the chosen one."""

    def __init__(self, store: SignatureStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Signatures")
        self.resize(560, 420)
        self.store = store
        self.chosen: Path | None = None

        self.list = QListWidget()
        self.list.setViewMode(QListWidget.ViewMode.IconMode)
        self.list.setIconSize(QSize(220, 90))
        self.list.setGridSize(QSize(240, 110))
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setMovement(QListWidget.Movement.Static)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemDoubleClicked.connect(lambda _i: self.accept())
        self.list.itemSelectionChanged.connect(self._update)

        draw = QPushButton("Draw New…")
        imp = QPushButton("Import Image…")
        self.delete_btn = QPushButton("Delete")
        draw.clicked.connect(self.draw_new)
        imp.clicked.connect(self.import_image)
        self.delete_btn.clicked.connect(self.delete_selected)
        side = QVBoxLayout()
        for b in (draw, imp, self.delete_btn):
            side.addWidget(b)
        side.addStretch(1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.place_btn = self.buttons.addButton("Place on Page", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        top = QHBoxLayout()
        top.addWidget(self.list, 1)
        top.addLayout(side)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(QLabel(f"Stored in {store.folder}"))
        layout.addWidget(self.buttons)
        self.refresh()

    def refresh(self, select: Path | None = None) -> None:
        self.list.clear()
        for path in self.store.list():
            pix = QPixmap(str(path))
            # Show transparent signatures on white so they're visible in dark mode.
            canvas = QPixmap(pix.size())
            canvas.fill(QColor("white"))
            p = QPainter(canvas)
            p.drawPixmap(0, 0, pix)
            p.end()
            item = QListWidgetItem(QIcon(canvas), "")
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(path.name)
            self.list.addItem(item)
            if select and path == select:
                item.setSelected(True)
        if select is None and self.list.count():
            self.list.item(0).setSelected(True)
        self._update()

    def _selected_path(self) -> Path | None:
        items = self.list.selectedItems()
        return Path(items[0].data(Qt.ItemDataRole.UserRole)) if items else None

    def _update(self) -> None:
        has = self._selected_path() is not None
        self.delete_btn.setEnabled(has)
        self.place_btn.setEnabled(has)

    def draw_new(self) -> None:
        dlg = DrawSignatureDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh(select=self.store.add(dlg.pad.to_png()))

    def import_image(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Import Signature Image", "",
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)")
        if not name:
            return
        img = QImage(name)
        if img.isNull():
            QMessageBox.warning(self, "Import Signature", "That file isn't a readable image.")
            return
        if img.hasAlphaChannel():
            img = crop_transparent(img)
        try:
            self.refresh(select=self.store.add(qimage_to_png(img)))
        except ValueError as e:
            QMessageBox.warning(self, "Import Signature", str(e))

    def delete_selected(self) -> None:
        path = self._selected_path()
        if path and QMessageBox.question(self, "Delete Signature", "Delete this signature?") == QMessageBox.StandardButton.Yes:
            self.store.delete(path)
            self.refresh()

    def accept(self) -> None:
        self.chosen = self._selected_path()
        if self.chosen is not None:
            super().accept()
