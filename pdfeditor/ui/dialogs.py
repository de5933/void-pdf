"""Dialogs for page insertion, merging, splitting and export, plus the shared PageScope chooser."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pdfeditor.core.office import OPEN_FILTER
from pdfeditor.core import every_n_pages, one_per_page, parse_ranges, split_output_names

PDF_FILTER = "PDF files (*.pdf);;All files (*)"


class InsertPagesDialog(QDialog):
    """Choose which pages of a source PDF to insert, and where."""

    def __init__(self, source_name: str, source_pages: int, current_page: int, page_count: int,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Insert Pages")
        self._source_pages = source_pages
        self._current = current_page
        self._count = page_count

        self.range_edit = QLineEdit(placeholderText=f"All pages (1-{source_pages})")
        self.where = QComboBox()
        self.where.addItems([
            f"After page {current_page + 1}",
            f"Before page {current_page + 1}",
            "At the beginning",
            "At the end",
        ])
        self.error = QLabel()
        self.error.setStyleSheet("color: #d33")

        form = QFormLayout()
        form.addRow("Source:", QLabel(f"{source_name} ({source_pages} pages)"))
        form.addRow("Pages:", self.range_edit)
        form.addRow("Insert:", self.where)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)

    def pages(self) -> list[int] | None:
        """0-based source pages, or None for all. Raises ValueError on bad input."""
        text = self.range_edit.text().strip()
        if not text:
            return None
        return [i for group in parse_ranges(text, self._source_pages) for i in group]

    def position(self) -> int:
        return [self._current + 1, self._current, 0, self._count][self.where.currentIndex()]

    def accept(self) -> None:
        try:
            self.pages()
        except ValueError as e:
            self.error.setText(str(e))
            return
        super().accept()


class MergeDialog(QDialog):
    """Pick PDFs, put them in order; the caller does the merge."""

    def __init__(self, start_dir: str = "", initial: list[str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Merge PDFs")
        self.resize(560, 420)
        self._start_dir = start_dir

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setAcceptDrops(True)
        add = QPushButton("Add Files…")
        remove = QPushButton("Remove")
        up = QPushButton("Move Up")
        down = QPushButton("Move Down")
        add.clicked.connect(self._add)
        remove.clicked.connect(self._remove)
        up.clicked.connect(lambda: self._move(-1))
        down.clicked.connect(lambda: self._move(+1))
        side = QVBoxLayout()
        for b in (add, remove, up, down):
            side.addWidget(b)
        side.addStretch(1)

        self.bookmarks = QCheckBox("Add a bookmark for each file")
        self.bookmarks.setChecked(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.merge_btn = self.buttons.addButton("Merge", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        top = QHBoxLayout()
        top.addWidget(self.list, 1)
        top.addLayout(side)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Files are merged top to bottom. Drag to reorder.\n"
                                "Word and other Office files are converted to PDF with LibreOffice."))
        layout.addLayout(top)
        layout.addWidget(self.bookmarks)
        layout.addWidget(self.buttons)
        self.list.model().rowsInserted.connect(self._update)
        self.list.model().rowsRemoved.connect(self._update)
        for p in initial or []:
            self.add_path(p)
        self._update()

    def add_path(self, path: str) -> None:
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        self.list.addItem(item)

    def paths(self) -> list[str]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]

    def _add(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Add Files", self._start_dir, OPEN_FILTER)
        for f in files:
            self.add_path(f)
        if files:
            self._start_dir = str(Path(files[-1]).parent)

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def _move(self, step: int) -> None:
        rows = sorted((self.list.row(i) for i in self.list.selectedItems()), reverse=step > 0)
        if not rows or (step < 0 and rows[0] == 0) or (step > 0 and rows[0] == self.list.count() - 1):
            return
        for r in rows:
            item = self.list.takeItem(r)
            self.list.insertItem(r + step, item)
            item.setSelected(True)

    def _update(self, *_args) -> None:
        self.merge_btn.setEnabled(self.list.count() >= 2)


class SplitDialog(QDialog):
    """Choose how to split and where to write the parts."""

    def __init__(self, page_count: int, stem: str, out_dir: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Split Document")
        self.resize(520, 300)
        self._count = page_count
        self._stem = stem

        self.by_ranges = QRadioButton("Page ranges:")
        self.by_n = QRadioButton("Every")
        self.by_page = QRadioButton("One file per page")
        self.by_ranges.setChecked(True)
        group = QButtonGroup(self)
        for b in (self.by_ranges, self.by_n, self.by_page):
            group.addButton(b)
            b.toggled.connect(self._update)
        self.ranges = QLineEdit(placeholderText="e.g. 1-3, 4-10, 11-")
        self.ranges.textChanged.connect(self._update)
        self.n = QSpinBox(minimum=1, maximum=max(page_count, 1), value=min(10, max(page_count, 1)))
        self.n.valueChanged.connect(self._update)
        self.out_dir = QLineEdit(out_dir)
        self.out_dir.textChanged.connect(self._update)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        self.preview = QLabel()
        self.preview.setWordWrap(True)

        grid = QGridLayout()
        grid.addWidget(self.by_ranges, 0, 0)
        grid.addWidget(self.ranges, 0, 1, 1, 2)
        grid.addWidget(self.by_n, 1, 0)
        n_row = QHBoxLayout()
        n_row.addWidget(self.n)
        n_row.addWidget(QLabel("pages"))
        n_row.addStretch(1)
        grid.addLayout(n_row, 1, 1, 1, 2)
        grid.addWidget(self.by_page, 2, 0, 1, 3)
        grid.addWidget(QLabel("Save to:"), 3, 0)
        grid.addWidget(self.out_dir, 3, 1)
        grid.addWidget(browse, 3, 2)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.split_btn = self.buttons.addButton("Split", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"This document has {page_count} pages."))
        layout.addLayout(grid)
        layout.addWidget(self.preview)
        layout.addStretch(1)
        layout.addWidget(self.buttons)
        self._update()

    def groups(self) -> list[list[int]]:
        if self.by_ranges.isChecked():
            return parse_ranges(self.ranges.text(), self._count)
        if self.by_n.isChecked():
            return every_n_pages(self._count, self.n.value())
        return one_per_page(self._count)

    def output_dir(self) -> Path:
        return Path(self.out_dir.text().strip())

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save split files to", self.out_dir.text())
        if d:
            self.out_dir.setText(d)

    def _update(self, *_args) -> None:
        self.ranges.setEnabled(self.by_ranges.isChecked())
        self.n.setEnabled(self.by_n.isChecked())
        try:
            groups = self.groups()
        except ValueError as e:
            ok = False
            msg = str(e) if self.ranges.text().strip() else "Enter page ranges, separated by commas."
        else:
            ok = bool(self.out_dir.text().strip())
            names = split_output_names(self._stem, groups)
            shown = ", ".join(names[:4]) + (f", … ({len(names)} files)" if len(names) > 4 else "")
            msg = f"Creates {len(names)} file{'s' if len(names) != 1 else ''}: {shown}"
        self.preview.setText(msg)
        self.split_btn.setEnabled(ok)


class PageScope(QWidget):
    """Current / selected / all / range-of-pages chooser, shared by several dialogs."""

    changed = Signal()

    def __init__(self, page_count: int, current: int, selected: list[int], default: str = "auto",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._count, self._current, self._selected = page_count, current, list(selected)
        self.rb_current = QRadioButton(f"Current page ({current + 1})")
        self.rb_selected = QRadioButton(f"Selected pages ({len(selected)})")
        self.rb_all = QRadioButton(f"All pages ({page_count})")
        self.rb_range = QRadioButton("Pages:")
        self.range_edit = QLineEdit(placeholderText="e.g. 1-3, 8")
        group = QButtonGroup(self)
        for b in (self.rb_current, self.rb_selected, self.rb_all, self.rb_range):
            group.addButton(b)
            b.toggled.connect(self._on_change)
        self.rb_selected.setEnabled(len(selected) > 1)
        self.range_edit.textChanged.connect(self._on_change)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.rb_current, 0, 0, 1, 2)
        grid.addWidget(self.rb_selected, 1, 0, 1, 2)
        grid.addWidget(self.rb_all, 2, 0, 1, 2)
        grid.addWidget(self.rb_range, 3, 0)
        grid.addWidget(self.range_edit, 3, 1)
        if default == "all":
            self.rb_all.setChecked(True)
        else:  # "auto": the selection if there is one, else the current page
            (self.rb_selected if len(selected) > 1 else self.rb_current).setChecked(True)
        self.range_edit.setEnabled(self.rb_range.isChecked())

    def pages(self) -> list[int]:
        """Chosen page indices, ascending. ValueError for a bad range."""
        if self.rb_current.isChecked():
            return [self._current]
        if self.rb_selected.isChecked():
            return sorted(self._selected)
        if self.rb_all.isChecked():
            return list(range(self._count))
        return sorted({i for g in parse_ranges(self.range_edit.text(), self._count) for i in g})

    def error(self) -> str | None:
        """Why pages() would fail, or None."""
        try:
            return None if self.pages() else "No pages chosen."
        except ValueError as e:
            return str(e) if self.range_edit.text().strip() else "Enter a page range."

    def _on_change(self, *_args) -> None:
        self.range_edit.setEnabled(self.rb_range.isChecked())
        self.changed.emit()


class ExportImagesDialog(QDialog):
    """Which pages, format, resolution and folder for image export."""

    def __init__(self, page_count: int, current: int, selected: list[int], stem: str, out_dir: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Pages as Images")
        self._stem = stem
        self.scope = PageScope(page_count, current, selected)
        self.scope.changed.connect(self._update)

        self.format = QComboBox()
        self.format.addItem("PNG", "png")
        self.format.addItem("JPEG", "jpg")
        self.format.currentIndexChanged.connect(self._update)
        self.dpi = QSpinBox(minimum=36, maximum=600, value=150, suffix=" dpi", singleStep=25)
        self.quality = QSpinBox(minimum=10, maximum=100, value=90, suffix=" %")
        self.out_dir = QLineEdit(out_dir)
        self.out_dir.textChanged.connect(self._update)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        self.preview = QLabel()
        self.preview.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Format:", self.format)
        form.addRow("Resolution:", self.dpi)
        form.addRow("JPEG quality:", self.quality)
        folder = QHBoxLayout()
        folder.addWidget(self.out_dir, 1)
        folder.addWidget(browse)
        form.addRow("Save to:", folder)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.export_btn = self.buttons.addButton("Export", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scope)
        layout.addLayout(form)
        layout.addWidget(self.preview)
        layout.addWidget(self.buttons)
        self._update()

    def pages(self) -> list[int]:
        return self.scope.pages()

    def fmt(self) -> str:
        return self.format.currentData()

    def output_dir(self) -> Path:
        return Path(self.out_dir.text().strip())

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Export images to", self.out_dir.text())
        if d:
            self.out_dir.setText(d)

    def _update(self, *_args) -> None:
        from pdfeditor.core import export_names

        self.quality.setEnabled(self.fmt() == "jpg")
        if err := self.scope.error():
            self.preview.setText(err)
            self.export_btn.setEnabled(False)
            return
        pages = self.pages()
        names = export_names(self._stem, pages, self.fmt())
        shown = ", ".join(names[:3]) + (f", … ({len(names)} files)" if len(names) > 3 else "")
        self.preview.setText(f"Creates {shown}")
        self.export_btn.setEnabled(bool(pages) and bool(self.out_dir.text().strip()))
