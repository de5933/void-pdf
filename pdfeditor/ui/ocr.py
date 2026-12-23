"""OCR dialog and background job (Pages > Recognize Text).

Pages are rendered on the main thread (fast) and recognised in a pool of worker
processes (slow, and PyMuPDF holds the GIL), so the window stays responsive and long
documents use every core. The result is one undoable AddTextLayer command.
"""

from __future__ import annotations

import multiprocessing
import os
import shutil
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path

import pymupdf
from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pdfeditor.core import (
    AddTextLayer,
    Document,
    FlattenAnnotation,
    MacroCommand,
    available_languages,
    recognize,
    render_page,
    render_region,
)
from pdfeditor.core.ocr import pages_to_ocr

from . import settings
from .dialogs import PageScope
from .worker import run_with_progress

BUNDLED_TESSDATA = Path(__file__).resolve().parent.parent / "resources" / "tessdata"
DOWNLOAD_URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/{}.traineddata"

# Common Tesseract language codes (any other code can be typed in).
LANGUAGE_NAMES = {
    "eng": "English", "deu": "German", "fra": "French", "spa": "Spanish", "ita": "Italian",
    "por": "Portuguese", "nld": "Dutch", "gle": "Irish", "pol": "Polish", "swe": "Swedish",
    "dan": "Danish", "nor": "Norwegian", "fin": "Finnish", "ces": "Czech", "hun": "Hungarian",
    "ron": "Romanian", "ell": "Greek", "tur": "Turkish", "rus": "Russian", "ukr": "Ukrainian",
    "ara": "Arabic", "heb": "Hebrew", "hin": "Hindi", "chi_sim": "Chinese (Simplified)",
    "chi_tra": "Chinese (Traditional)", "jpn": "Japanese", "kor": "Korean", "vie": "Vietnamese",
}
QUALITY = [("Standard (300 dpi)", 300), ("Fast (200 dpi)", 200), ("Small print (400 dpi)", 400)]


def tessdata_dir() -> Path:
    """Per-user language folder (Tesseract takes a single folder), seeded with the
    languages bundled with the app."""
    folder = settings.app_data_dir() / "tessdata"
    folder.mkdir(parents=True, exist_ok=True)
    for f in BUNDLED_TESSDATA.glob("*.traineddata"):
        target = folder / f.name
        if not target.exists():
            shutil.copyfile(f, target)
    return folder


def language_label(code: str) -> str:
    return f"{LANGUAGE_NAMES[code]} ({code})" if code in LANGUAGE_NAMES else code


def worker_count() -> int:
    return max(1, min(6, (os.cpu_count() or 2) - 1))  # each worker needs ~150 MB


class OcrDialog(QDialog):
    """Pages, language(s), quality and whether to skip pages that already have text."""

    def __init__(self, page_count: int, current: int, selected: list[int], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recognize Text (OCR)")
        self.folder = tessdata_dir()
        self.scope = PageScope(page_count, current, selected, default="all")
        self.scope.changed.connect(self._update)

        self.languages = QListWidget()
        self.languages.setMaximumHeight(120)
        self.languages.itemChanged.connect(self._update)
        add_lang = QPushButton("Add Language…")
        add_lang.clicked.connect(self.add_language)
        open_folder = QPushButton("Open Folder")
        open_folder.setToolTip(f"Language files (.traineddata) live in {self.folder}")
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder))))
        lang_buttons = QVBoxLayout()
        lang_buttons.addWidget(add_lang)
        lang_buttons.addWidget(open_folder)
        lang_buttons.addStretch(1)
        lang_row = QHBoxLayout()
        lang_row.addWidget(self.languages, 1)
        lang_row.addLayout(lang_buttons)

        self.quality = QComboBox()
        for label, dpi in QUALITY:
            self.quality.addItem(label, dpi)
        self.skip_text = QCheckBox("Skip pages that already have text")
        self.skip_text.setChecked(True)
        self.message = QLabel()
        self.message.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Language:", lang_row)
        form.addRow("Quality:", self.quality)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.run_btn = self.buttons.addButton("Recognize", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scope)
        layout.addLayout(form)
        layout.addWidget(self.skip_text)
        layout.addWidget(self.message)
        layout.addWidget(self.buttons)
        self.refresh_languages(set(str(settings.get_value("ocr_languages", "eng") or "eng").split("+")))

    def refresh_languages(self, checked: set[str]) -> None:
        self.languages.blockSignals(True)
        self.languages.clear()
        for code in available_languages(self.folder):
            item = QListWidgetItem(language_label(code))
            item.setData(Qt.ItemDataRole.UserRole, code)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if code in checked else Qt.CheckState.Unchecked)
            self.languages.addItem(item)
        self.languages.blockSignals(False)
        self._update()

    def language(self) -> str:
        """Tesseract language spec, e.g. "eng" or "eng+deu"."""
        codes = [self.languages.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.languages.count())
                 if self.languages.item(i).checkState() == Qt.CheckState.Checked]
        return "+".join(codes)

    def dpi(self) -> int:
        return self.quality.currentData()

    def pages(self) -> list[int]:
        return self.scope.pages()

    def add_language(self) -> None:
        have = set(available_languages(self.folder))
        choices = [language_label(c) for c in LANGUAGE_NAMES if c not in have]
        text, ok = QInputDialog.getItem(self, "Add OCR Language",
                                        "Download language data (1–15 MB) for:", choices, 0, True)
        if not ok or not text.strip():
            return
        code = text.rsplit("(", 1)[-1].rstrip(")").strip() if "(" in text else text.strip()
        if download_language(self, code, self.folder):
            checked = set(self.language().split("+")) | {code}
            self.refresh_languages(checked)

    def accept(self) -> None:
        settings.set_value("ocr_languages", self.language())
        super().accept()

    def _update(self, *_args) -> None:
        err = self.scope.error()
        if not err and not self.language():
            err = "Choose at least one language."
        self.message.setText(err or "")
        self.run_btn.setEnabled(err is None)


def download_language(parent: QWidget, code: str, folder: Path) -> bool:
    """Fetch <code>.traineddata into `folder`, with a progress dialog. True on success."""
    manager = QNetworkAccessManager(parent)
    request = QNetworkRequest(QUrl(DOWNLOAD_URL.format(code)))
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
    reply = manager.get(request)
    progress = QProgressDialog(f"Downloading {language_label(code)}…", "Cancel", 0, 0, parent)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    reply.downloadProgress.connect(lambda got, total: (progress.setMaximum(max(total, 0)), progress.setValue(got)))
    progress.canceled.connect(reply.abort)
    reply.finished.connect(progress.reset)
    progress.exec()
    data = bytes(reply.readAll())
    error = reply.error()
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    reply.deleteLater()
    manager.deleteLater()
    if error == QNetworkReply.NetworkError.OperationCanceledError:
        return False
    if error != QNetworkReply.NetworkError.NoError or status not in (200, None) or len(data) < 10_000:
        QMessageBox.warning(parent, "Add OCR Language",
                            f"Could not download language data for “{code}”"
                            + (" (no such language)." if status == 404 else ". Check your internet connection."))
        return False
    tmp = folder / f".{code}.download"
    tmp.write_bytes(data)
    os.replace(tmp, folder / f"{code}.traineddata")
    return True


class OcrJob(QObject):
    """Render pages here, recognise them in worker processes, report progress.

    Emits finished(dict | None): {page index: text-layer PDF bytes} for pages where text
    was found, or None if cancelled. failed(str) reports an error instead.
    """

    progress = Signal(int, int)  # done, total
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, doc: Document, pages: list[int], language: str, tessdata: str, dpi: int,
                 workers: int | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.doc, self.language, self.tessdata, self.dpi = doc, language, tessdata, dpi
        self.pending = list(pages)
        self.total = len(pages)
        self.workers = workers or worker_count()
        self.results: dict[int, bytes] = {}
        self.inflight: dict[Future, int] = {}
        self.done = 0
        self.pool: ProcessPoolExecutor | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._tick)

    def start(self) -> None:
        # spawn, not fork: forking a process that runs Qt is unsafe.
        self.pool = ProcessPoolExecutor(self.workers, mp_context=multiprocessing.get_context("spawn"))
        self.timer.start()
        self._tick()

    def cancel(self) -> None:
        self._stop()
        self.finished.emit(None)

    def _stop(self) -> None:
        self.timer.stop()
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None

    def _tick(self) -> None:
        if self.pool is None:
            return
        # Keep each worker busy plus one page queued; each page image is ~25 MB at 300 dpi.
        if self.pending and len(self.inflight) < self.workers + 1:
            index = self.pending.pop(0)
            try:
                image = render_page(self.doc, index, self.dpi)
                self.inflight[self.pool.submit(recognize, image, self.language, self.tessdata)] = index
            except Exception as e:  # damaged page, or the pool broke (a worker died)
                self._stop()
                self.failed.emit(f"Text recognition failed on page {index + 1}:\n{e}")
                return
        for fut in [f for f in self.inflight if f.done()]:
            index = self.inflight.pop(fut)
            try:
                data = fut.result()
            except Exception as e:  # Tesseract error, worker crash, missing language file
                self._stop()
                self.failed.emit(f"Text recognition failed on page {index + 1}:\n{e}")
                return
            if data:
                self.results[index] = data
            self.done += 1
        self.progress.emit(self.done, self.total)
        if not self.pending and not self.inflight:
            self._stop()
            self.finished.emit(self.results)


def run_ocr(parent: QWidget, doc: Document, current: int, selected: list[int]) -> str | None:
    """Show the dialog, run the job with a progress dialog, apply the text layer.
    Returns a status message, or None if nothing was done."""
    dlg = OcrDialog(doc.page_count, current, selected, parent)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    pages = pages_to_ocr(doc, dlg.pages(), dlg.skip_text.isChecked())
    if not pages:
        return "All chosen pages already have text; nothing to recognize."
    job = OcrJob(doc, pages, dlg.language(), str(dlg.folder), dlg.dpi(), parent=parent)
    progress = QProgressDialog(f"Recognizing text on {len(pages)} page(s)…", "Cancel", 0, len(pages), parent)
    progress.setWindowTitle("Recognize Text")
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    outcome: dict = {}
    job.progress.connect(lambda done, total: progress.setValue(done))
    job.progress.connect(lambda done, total: progress.setLabelText(f"Recognizing text… page {min(done + 1, total)} of {total}"))
    job.finished.connect(lambda r: (outcome.setdefault("result", r), progress.reset()))
    job.failed.connect(lambda m: (outcome.setdefault("error", m), progress.reset()))
    progress.canceled.connect(lambda: "result" not in outcome and "error" not in outcome and job.cancel())
    job.start()
    progress.exec()
    job.deleteLater()
    if "error" in outcome:
        QMessageBox.warning(parent, "Recognize Text", outcome["error"])
        return None
    results = outcome.get("result")
    if results is None:
        return "Text recognition cancelled."
    if not results:
        return f"No text found on {len(pages)} page(s)."
    doc.execute(AddTextLayer(results))
    missing = len(pages) - len(results)
    return f"Recognized text on {len(results)} page(s)" + (f"; none found on {missing}." if missing else ".")


def saved_language(folder: Path) -> str:
    """The languages last chosen in the OCR dialog that are still installed (else English)."""
    installed = set(available_languages(folder))
    codes = [c for c in str(settings.get_value("ocr_languages", "eng") or "eng").split("+") if c in installed]
    return "+".join(codes) or "eng"


def recognize_job(image, language: str, tessdata: str, report=None) -> bytes | None:
    """recognize() in the shape run_with_progress wants (a worker-process target)."""
    return recognize(image, language, tessdata)


def recognize_region(parent: QWidget, doc: Document, index: int, rect, annotation: str | None = None) -> str:
    """Recognise the text in one picture on a page (`rect` in displayed coordinates) and add
    it as an invisible text layer over it. A placed image (`annotation`: its /NM) is fixed
    into the page first, in the same undo step, so its text can't be left behind if it were
    moved. Returns a status message."""
    folder = tessdata_dir()
    image, region = render_region(doc, index, rect)
    ok, layer = run_with_progress(parent, "Recognize Text", "Recognizing text in the image…",
                                  recognize_job, image, saved_language(folder), str(folder))
    if not ok:
        return ""
    if layer is None:
        return "No text was found in the image."
    page_id = doc.page_ids[index]
    text_layer = AddTextLayer({index: layer}, regions={index: region})
    if annotation:
        doc.execute(MacroCommand("Recognize Text in Image", [FlattenAnnotation(page_id, annotation), text_layer]))
    else:
        doc.execute(text_layer)
    with pymupdf.open("pdf", layer) as found:
        words = found[0].get_text("text").split()
    preview = " ".join(words[:8]) + (" …" if len(words) > 8 else "")
    fixed = " The image is now part of the page (Undo to move it again)." if annotation else ""
    return f"Recognized {len(words)} word{'s' if len(words) != 1 else ''}: “{preview}”. It's searchable and selectable now.{fixed}"
