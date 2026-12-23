"""Dialogs for page labels, watermarks, headers/footers/Bates numbers and removing them."""

from __future__ import annotations

import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pdfeditor.core.page_labels import STYLES, LabelRange, format_number
from pdfeditor.core.stamps import FIELDS, HeaderFooter, TextStyle, Watermark, bates_number

from .dialogs import PageScope


def _swatch(rgb) -> QIcon:
    pix = QPixmap(16, 16)
    pix.fill(QColor.fromRgbF(*rgb))
    return QIcon(pix)


class _ColorButton(QPushButton):
    def __init__(self, rgb, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rgb = tuple(rgb)
        self.clicked.connect(self._pick)
        self._show()

    def _show(self) -> None:
        self.setIcon(_swatch(self.rgb))
        self.setText("Colour…")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor.fromRgbF(*self.rgb), self, "Colour")
        if c.isValid():
            self.rgb = (c.redF(), c.greenF(), c.blueF())
            self._show()


def _style_widgets(form: QFormLayout, style: TextStyle, auto_size: bool = False):
    family = QComboBox()
    family.addItems(["Helvetica", "Times", "Courier"])
    family.setCurrentText(style.family)
    bold = QCheckBox("Bold")
    bold.setChecked(style.bold)
    row = QHBoxLayout()
    row.addWidget(family, 1)
    row.addWidget(bold)
    form.addRow("Font:", row)
    size = QDoubleSpinBox()
    size.setRange(0 if auto_size else 4, 400)
    size.setDecimals(1)
    size.setSuffix(" pt")
    if auto_size:
        size.setSpecialValueText("Fit page")
    size.setValue(style.size)
    form.addRow("Size:", size)
    color = _ColorButton(style.color)
    opacity = QSpinBox()
    opacity.setRange(5, 100)
    opacity.setSuffix(" %")
    opacity.setValue(round(style.opacity * 100))
    row = QHBoxLayout()
    row.addWidget(color)
    row.addWidget(QLabel("Opacity:"))
    row.addWidget(opacity)
    row.addStretch(1)
    form.addRow("Colour:", row)

    def read() -> TextStyle:
        return TextStyle(family.currentText(), bold.isChecked(), size.value(), color.rgb, opacity.value() / 100)

    return read


class _ScopedDialog(QDialog):
    """Common layout: content, then 'Pages', then OK/Cancel with validation."""

    def __init__(self, title: str, page_count: int, current: int, selected: list[int], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.layout_ = QVBoxLayout(self)
        self.scope = PageScope(page_count, current, selected, default="all")
        self.error = QLabel()
        self.error.setStyleSheet("color: #c00")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)

    def finish(self) -> None:
        box = QGroupBox("Pages")
        QVBoxLayout(box).addWidget(self.scope)
        self.layout_.addWidget(box)
        self.layout_.addWidget(self.error)
        self.layout_.addWidget(self.buttons)

    def problem(self) -> str | None:
        return self.scope.error()

    def _accept(self) -> None:
        msg = self.problem()
        if msg:
            self.error.setText(msg)
            return
        self.accept()


class WatermarkDialog(_ScopedDialog):
    def __init__(self, page_count: int, current: int, selected: list[int], parent=None) -> None:
        super().__init__("Add Watermark", page_count, current, selected, parent)
        spec = Watermark()
        form = QFormLayout()
        self.text = QLineEdit(spec.text)
        form.addRow("Text:", self.text)
        self._style = _style_widgets(form, spec.style, auto_size=True)
        self.angle = QComboBox()
        for label, a in (("Diagonal (45°)", 45.0), ("Horizontal", 0.0), ("Diagonal down (−45°)", -45.0),
                         ("Vertical (90°)", 90.0)):
            self.angle.addItem(label, a)
        form.addRow("Angle:", self.angle)
        self.behind = QCheckBox("Behind the page content")
        self.behind.setToolTip("Underneath text and pictures. Not visible on scanned pages, whose picture covers it.")
        form.addRow("", self.behind)
        self.layout_.addLayout(form)
        self.finish()

    def problem(self) -> str | None:
        if not self.text.text().strip():
            return "Enter the watermark text."
        return super().problem()

    def spec(self) -> Watermark:
        return Watermark(self.text.text(), self._style(), self.angle.currentData(), self.behind.isChecked())


class HeaderFooterDialog(_ScopedDialog):
    """Six text boxes (top/bottom × left/centre/right) with insertable fields; in Bates mode
    the bottom-right box starts with {bates} and the Bates options are shown first."""

    def __init__(self, page_count: int, current: int, selected: list[int], bates: bool = False, parent=None) -> None:
        super().__init__("Add Bates Numbering" if bates else "Add Header and Footer",
                         page_count, current, selected, parent)
        spec = HeaderFooter()
        self.boxes: dict[str, QLineEdit] = {}
        grid = QGridLayout()
        for col, name in enumerate(("Left", "Centre", "Right")):
            grid.addWidget(QLabel(name), 0, col + 1, alignment=Qt.AlignmentFlag.AlignCenter)
        for row, (prefix, name) in enumerate((("t", "Header"), ("b", "Footer"))):
            grid.addWidget(QLabel(name), row + 1, 0)
            for col, pos in enumerate("lcr"):
                edit = QLineEdit()
                edit.setMinimumWidth(150)
                self.boxes[prefix + pos] = edit
                grid.addWidget(edit, row + 1, col + 1)
        if bates:
            self.boxes["br"].setText("{bates}")
        insert = QToolButton()
        insert.setText("Insert Field")
        insert.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(insert)
        names = {"{page}": "Page number", "{pages}": "Number of pages", "{label}": "Page label",
                 "{date}": "Date", "{file}": "File name", "{bates}": "Bates number"}
        for f in FIELDS:
            menu.addAction(f"{names[f]}  {f}", lambda f=f: self._insert(f))
        insert.setMenu(menu)
        grid.addWidget(insert, 3, 3, alignment=Qt.AlignmentFlag.AlignRight)
        text_box = QGroupBox("Text (click a box, then Insert Field to add page numbers etc.)")
        text_box.setLayout(grid)

        bates_box = QGroupBox("Bates number")
        bf = QFormLayout(bates_box)
        self.prefix = QLineEdit(spec.bates_prefix)
        self.suffix = QLineEdit(spec.bates_suffix)
        self.start = QSpinBox()
        self.start.setRange(0, 999_999_999)
        self.start.setValue(spec.bates_start)
        self.digits = QSpinBox()
        self.digits.setRange(1, 12)
        self.digits.setValue(spec.bates_digits)
        self.example = QLabel()
        bf.addRow("Prefix:", self.prefix)
        bf.addRow("Start at:", self.start)
        bf.addRow("Digits:", self.digits)
        bf.addRow("Suffix:", self.suffix)
        bf.addRow("Example:", self.example)
        for w in (self.prefix, self.suffix):
            w.textChanged.connect(self._update_example)
        for w in (self.start, self.digits):
            w.valueChanged.connect(self._update_example)
        self._update_example()

        style_box = QGroupBox("Appearance")
        sf = QFormLayout(style_box)
        self._style = _style_widgets(sf, spec.style)
        self.margin_x = QDoubleSpinBox()
        self.margin_y = QDoubleSpinBox()
        for w, v in ((self.margin_x, spec.margin_x), (self.margin_y, spec.margin_y)):
            w.setRange(0, 300)
            w.setSuffix(" pt")
            w.setValue(v)
        row = QHBoxLayout()
        row.addWidget(QLabel("Sides:"))
        row.addWidget(self.margin_x)
        row.addWidget(QLabel("Top/bottom:"))
        row.addWidget(self.margin_y)
        row.addStretch(1)
        sf.addRow("Margins:", row)
        self.date_format = QComboBox()
        today = datetime.date.today()
        for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d %B %Y"):
            self.date_format.addItem(today.strftime(fmt), fmt)
        sf.addRow("Date format:", self.date_format)

        if bates:
            self.layout_.addWidget(bates_box)
            self.layout_.addWidget(text_box)
        else:
            self.layout_.addWidget(text_box)
            self.layout_.addWidget(bates_box)
            bates_box.setVisible(False)
            self.boxes["bc"].setText("Page {page} of {pages}")
            for edit in self.boxes.values():
                edit.textChanged.connect(lambda _t, b=bates_box: b.setVisible(
                    any("{bates}" in e.text() for e in self.boxes.values())))
        self.layout_.addWidget(style_box)
        self._last_box = self.boxes["br" if bates else "bc"]
        for edit in self.boxes.values():
            edit.installEventFilter(self)
        self.finish()

    def eventFilter(self, obj, event) -> bool:
        if event.type() == event.Type.FocusIn and obj in self.boxes.values():
            self._last_box = obj
        return False

    def _insert(self, field: str) -> None:
        self._last_box.insert(field)
        self._last_box.setFocus()

    def _update_example(self) -> None:
        spec = HeaderFooter(bates_prefix=self.prefix.text(), bates_suffix=self.suffix.text(),
                            bates_digits=self.digits.value())
        self.example.setText(f"{bates_number(spec, self.start.value())}, {bates_number(spec, self.start.value() + 1)}, …")

    def problem(self) -> str | None:
        if not any(e.text().strip() for e in self.boxes.values()):
            return "Enter text in at least one box."
        return super().problem()

    def spec(self) -> HeaderFooter:
        return HeaderFooter({k: e.text() for k, e in self.boxes.items() if e.text().strip()}, self._style(),
                            self.margin_x.value(), self.margin_y.value(), self.prefix.text(), self.suffix.text(),
                            self.start.value(), self.digits.value(), self.date_format.currentData())


class RemoveStampsDialog(_ScopedDialog):
    def __init__(self, page_count: int, current: int, selected: list[int], parent=None) -> None:
        super().__init__("Remove Headers, Footers and Watermarks", page_count, current, selected, parent)
        self.layout_.addWidget(QLabel("Removes what this app added (not text that was part of the original file)."))
        self.headers = QCheckBox("Headers, footers and Bates numbers")
        self.watermarks = QCheckBox("Watermarks")
        self.headers.setChecked(True)
        self.watermarks.setChecked(True)
        self.layout_.addWidget(self.headers)
        self.layout_.addWidget(self.watermarks)
        self.finish()

    def problem(self) -> str | None:
        if not self.kinds():
            return "Choose what to remove."
        return super().problem()

    def kinds(self) -> set[str]:
        out = set()
        if self.headers.isChecked():
            out.add("HeaderFooter")
        if self.watermarks.isChecked():
            out.add("Watermark")
        return out


class PageLabelsDialog(QDialog):
    """Edit the label ranges: each row starts at a page with a style, prefix and first number."""

    COLS = ("From page", "Style", "Prefix", "Start at", "Gives")

    def __init__(self, ranges: list[LabelRange], page_count: int, current: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Page Labels")
        self.page_count = page_count
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Page labels are the page numbers shown in the toolbar and sidebar, and by other "
                                "PDF viewers (e.g. i, ii, iii for a preface, then 1, 2, 3)."))
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table)
        row = QHBoxLayout()
        add = QPushButton("Add Range")
        add.setToolTip("A new numbering from the current page")
        add.clicked.connect(lambda: self._add_row(LabelRange(min(current, page_count - 1) if self.table.rowCount()
                                                             else 0)))
        remove = QPushButton("Remove Range")
        remove.clicked.connect(self._remove_row)
        clear = QPushButton("Plain Numbers")
        clear.setToolTip("Remove all labels: pages are numbered 1, 2, 3…")
        clear.clicked.connect(lambda: self.table.setRowCount(0))
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        row.addWidget(clear)
        layout.addLayout(row)
        self.error = QLabel()
        self.error.setStyleSheet("color: #c00")
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for r in ranges or []:
            self._add_row(r)
        self.resize(560, 320)

    def _add_row(self, r: LabelRange) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        start = QSpinBox()
        start.setRange(1, self.page_count)
        start.setValue(r.start + 1)
        style = QComboBox()
        for code, desc in STYLES.items():
            style.addItem(desc, code)
        style.setCurrentIndex(max(0, style.findData(r.style)))
        prefix = QLineEdit(r.prefix)
        first = QSpinBox()
        first.setRange(1, 999_999)
        first.setValue(r.first)
        gives = QLabel()
        for col, w in enumerate((start, style, prefix, first, gives)):
            self.table.setCellWidget(row, col, w)

        def update(*_a) -> None:
            code = style.currentData()
            gives.setText(", ".join(prefix.text() + format_number(code, first.value() + k) for k in range(3)) + ", …")
        for sig in (start.valueChanged, first.valueChanged, style.currentIndexChanged, prefix.textChanged):
            sig.connect(update)
        update()

    def _remove_row(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True) or [self.table.rowCount() - 1]
        for r in rows:
            if r >= 0:
                self.table.removeRow(r)

    def ranges(self) -> list[LabelRange]:
        out = []
        for row in range(self.table.rowCount()):
            w = [self.table.cellWidget(row, c) for c in range(4)]
            out.append(LabelRange(w[0].value() - 1, w[1].currentData(), w[2].text(), w[3].value()))
        return sorted(out, key=lambda r: r.start)

    def _accept(self) -> None:
        ranges = self.ranges()
        starts = [r.start for r in ranges]
        if ranges and starts[0] != 0:
            self.error.setText("The first range must start at page 1.")
        elif len(set(starts)) != len(starts):
            self.error.setText("Two ranges start on the same page.")
        else:
            self.accept()
