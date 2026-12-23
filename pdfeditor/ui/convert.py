"""Conversions out of the editor: tables to Excel (and, below, Word and images)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from pdfeditor import APP_TITLE
from pdfeditor.core import Document, find_tables, write_xlsx

from . import settings
from .dialogs import PageScope


class OutputFileRow(QWidget):
    """A path field with a Browse… button that opens a save-file dialog."""

    def __init__(self, path: Path, file_filter: str, suffix: str, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.file_filter, self.suffix, self.caption = file_filter, suffix, caption
        self.edit = QLineEdit(str(path))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.edit, 1)
        row.addWidget(browse)

    def path(self) -> Path | None:
        text = self.edit.text().strip()
        if not text:
            return None
        p = Path(text)
        return p if p.suffix.lower() == self.suffix else p.with_name(p.name + self.suffix)

    def _browse(self) -> None:
        name, _ = QFileDialog.getSaveFileName(self, self.caption, self.edit.text(), self.file_filter)
        if name:
            self.edit.setText(name)


def default_output(doc: Document, suffix: str, tag: str = "") -> Path:
    folder = doc.path.parent if doc.path else Path(settings.get_value("last_dir", "") or Path.home())
    return folder / f"{Path(doc.display_name).stem}{tag}{suffix}"


def show_result(parent: QWidget, message: str, path: Path, folder: bool = False) -> None:
    """'Done' box with Open (the file, in its default app) and Show in Folder buttons."""
    box = QMessageBox(QMessageBox.Icon.Information, APP_TITLE, message, parent=parent)
    open_btn = None if folder else box.addButton("Open", QMessageBox.ButtonRole.ActionRole)
    folder_btn = box.addButton("Open Folder" if folder else "Show in Folder", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Close)
    box.exec()
    if open_btn is not None and box.clickedButton() is open_btn:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    elif box.clickedButton() is folder_btn:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if folder else path.parent)))


def _progress(parent: QWidget, text: str, total: int) -> QProgressDialog:
    progress = QProgressDialog(text, "Cancel", 0, total, parent)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(400)
    return progress


# ---- tables to Excel ------------------------------------------------------------------

XLSX_FILTER = "Excel workbook (*.xlsx);;All files (*)"


class ExportTablesDialog(QDialog):
    def __init__(self, doc: Document, current: int, selected: list[int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Tables to Excel")
        self.setMinimumWidth(520)
        self.scope = PageScope(doc.page_count, current, selected, default="all")
        self.unruled = QCheckBox("Also find tables without ruling lines (best effort)")
        self.unruled.setToolTip("Finds columns aligned by spacing alone. May include nearby text that\n"
                                "isn't part of the table; tidy up in Excel afterwards.")
        self.numbers = QCheckBox("Convert numbers (1,250.00 → 1250) so Excel can calculate with them")
        self.numbers.setChecked(True)
        self.per_table = QRadioButton("One sheet per table")
        self.one_sheet = QRadioButton("All tables on one sheet")
        group = QButtonGroup(self)
        group.addButton(self.per_table)
        group.addButton(self.one_sheet)
        self.per_table.setChecked(True)
        self.output = OutputFileRow(default_output(doc, ".xlsx"), XLSX_FILTER, ".xlsx", "Save Excel Workbook As")
        self.hint = QLabel("Tables need real text: for scanned pages, run Pages → Recognize Text first "
                           "and tick the option above.")
        self.hint.setWordWrap(True)
        self.hint.setEnabled(False)  # greyed: it's a footnote

        layout_box = QHBoxLayout()
        layout_box.addWidget(self.per_table)
        layout_box.addWidget(self.one_sheet)
        layout_box.addStretch(1)
        form = QFormLayout()
        form.addRow("Sheets:", layout_box)
        form.addRow("Save as:", self.output)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.addButton("Export", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.scope.changed.connect(self._update)
        self.output.edit.textChanged.connect(self._update)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scope)
        layout.addWidget(self.unruled)
        layout.addWidget(self.numbers)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addWidget(self.buttons)
        self._update()

    def _update(self, *_args) -> None:
        self.ok.setEnabled(self.scope.error() is None and self.output.path() is not None)


def export_tables(parent: QWidget, doc: Document, current: int, selected: list[int]) -> str | None:
    dlg = ExportTablesDialog(doc, current, selected, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    pages, target = dlg.scope.pages(), dlg.output.path()
    progress = _progress(parent, "Looking for tables…", len(pages))

    def tick(n: int) -> bool:
        progress.setValue(n)
        return not progress.wasCanceled()

    try:
        tables = find_tables(doc, pages, detect_unruled=dlg.unruled.isChecked(), progress=tick)
        cancelled = progress.wasCanceled()  # before close(): closing counts as cancelling
    finally:
        progress.close()
    if cancelled:
        return "Export cancelled."
    if not tables:
        tip = ("" if dlg.unruled.isChecked() else
               "\n\nTry again with “Also find tables without ruling lines” ticked.")
        QMessageBox.information(parent, APP_TITLE, f"No tables found on the chosen pages.{tip}\n\n"
                                "Scanned pages need Pages → Recognize Text (OCR) first.")
        return None
    try:
        out = write_xlsx(tables, target, one_sheet=dlg.one_sheet.isChecked(), convert_numbers=dlg.numbers.isChecked())
    except PermissionError:
        QMessageBox.warning(parent, APP_TITLE, f"Could not write {target.name}. "
                            "Is it open in Excel or another program?")
        return None
    except OSError as e:
        QMessageBox.critical(parent, APP_TITLE, f"Could not write {target}:\n{e}")
        return None
    pages_with = len({t.page for t in tables})
    message = f"Exported {len(tables)} table(s) from {pages_with} page(s) to {out.name}."
    show_result(parent, message, out)
    return message


# ---- Word -----------------------------------------------------------------------------

DOCX_FILTER = "Word document (*.docx);;All files (*)"


class ExportWordDialog(QDialog):
    def __init__(self, doc: Document, current: int, selected: list[int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export to Word")
        self.setMinimumWidth(520)
        self.doc = doc
        self.scope = PageScope(doc.page_count, current, selected, default="all")
        self.annotations = QCheckBox("Include comments, drawings and signatures")
        self.annotations.setChecked(True)
        self.output = OutputFileRow(default_output(doc, ".docx"), DOCX_FILTER, ".docx", "Save Word Document As")
        self.note = QLabel()
        self.note.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Save as:", self.output)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.addButton("Export", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.scope.changed.connect(self._update)
        self.output.edit.textChanged.connect(self._update)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scope)
        layout.addWidget(self.annotations)
        layout.addLayout(form)
        layout.addWidget(self.note)
        layout.addWidget(self.buttons)
        self._update()

    def _update(self, *_args) -> None:
        from pdfeditor.core.word import is_scan_without_text

        err = self.scope.error()
        self.ok.setEnabled(err is None and self.output.path() is not None)
        if err:
            self.note.setText(err)
            return
        pages = self.scope.pages()
        scans = sum(1 for i in pages[:200] if is_scan_without_text(self.doc.pdf[i]))
        self.note.setText(
            f"{scans} of these pages {'is a scan' if scans == 1 else 'are scans'} without text and will come "
            "out as pictures. Run Pages → Recognize Text first to get editable text." if scans else
            "Text, tables and pictures become editable Word content. Complex layouts may need tidying.")


def export_word(parent: QWidget, doc: Document, current: int, selected: list[int]) -> str | None:
    from pdfeditor.core.word import pdf_to_docx, prepare_for_word

    from .worker import busy_cursor, run_with_progress

    dlg = ExportWordDialog(doc, current, selected, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    pages, target = dlg.scope.pages(), dlg.output.path()
    with busy_cursor():
        prepared = prepare_for_word(doc.pdf, pages, include_annotations=dlg.annotations.isChecked())
    ok, out = run_with_progress(parent, "Export to Word", f"Converting {len(pages)} page(s) to Word…",
                                pdf_to_docx, prepared, str(target))
    if not ok:
        return None
    message = f"Exported {len(pages)} page(s) to {Path(out).name}."
    show_result(parent, message, Path(out))
    return message


# ---- embedded images ------------------------------------------------------------------

class ExtractImagesDialog(QDialog):
    def __init__(self, doc: Document, current: int, selected: list[int], parent: QWidget | None = None) -> None:
        from PySide6.QtWidgets import QComboBox, QSpinBox

        super().__init__(parent)
        self.setWindowTitle("Extract Embedded Images")
        self.setMinimumWidth(520)
        self.doc = doc
        self.scope = PageScope(doc.page_count, current, selected, default="all")
        self.once = QCheckBox("Save repeated images (logos, backgrounds) only once")
        self.once.setChecked(True)
        self.min_size = QSpinBox(minimum=0, maximum=2000, value=32, suffix=" px")
        self.min_size.setToolTip("Skip icons, bullets and spacers smaller than this in both directions")
        self.format = QComboBox()
        self.format.addItem("Original (JPEG stays JPEG; others PNG)", False)
        self.format.addItem("PNG", True)
        folder = doc.path.parent if doc.path else Path(settings.get_value("last_dir", "") or Path.home())
        self.out_dir = QLineEdit(str(folder / f"{Path(doc.display_name).stem} images"))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.out_dir, 1)
        row.addWidget(browse)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Skip smaller than:", self.min_size)
        form.addRow("Format:", self.format)
        form.addRow("Save to folder:", row)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.addButton("Extract", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        for signal in (self.scope.changed, self.once.toggled, self.min_size.valueChanged, self.out_dir.textChanged):
            signal.connect(self._update)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scope)
        layout.addWidget(self.once)
        layout.addLayout(form)
        layout.addWidget(self.summary)
        layout.addWidget(self.buttons)
        self._update()

    def images(self):
        from pdfeditor.core import list_images

        return list_images(self.doc, self.scope.pages(), min_size=self.min_size.value(), once=self.once.isChecked())

    def output_dir(self) -> Path:
        return Path(self.out_dir.text().strip())

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save images to", self.out_dir.text())
        if d:
            self.out_dir.setText(d)

    def _update(self, *_args) -> None:
        err = self.scope.error()
        count = 0 if err else len(self.images())
        self.summary.setText(err or (f"Found {count} image(s)." if count else "No images on these pages."))
        self.ok.setEnabled(not err and count > 0 and bool(self.out_dir.text().strip()))


def extract_embedded_images(parent: QWidget, doc: Document, current: int, selected: list[int]) -> str | None:
    from pdfeditor.core import extract_images

    dlg = ExtractImagesDialog(doc, current, selected, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    images, out_dir = dlg.images(), dlg.output_dir()
    stem = Path(doc.display_name).stem
    existing = [p for p in out_dir.glob(f"{stem}_p*_*.*")] if out_dir.is_dir() else []
    if existing and QMessageBox.question(
            parent, APP_TITLE, f"{out_dir.name} already has {len(existing)} extracted image(s) from this "
            "document. Replace any with the same names?") != QMessageBox.StandardButton.Yes:
        return None
    progress = _progress(parent, "Extracting images…", len(images))

    def tick(n: int) -> bool:
        progress.setValue(n)
        return not progress.wasCanceled()

    try:
        written = extract_images(doc, images, out_dir, stem, png_only=dlg.format.currentData(), progress=tick)
    except OSError as e:
        QMessageBox.critical(parent, APP_TITLE, f"Could not save images to {out_dir}:\n{e}")
        return None
    finally:
        progress.close()
    message = f"Saved {len(written)} image(s) to {out_dir}."
    show_result(parent, message, out_dir, folder=True)
    return message
