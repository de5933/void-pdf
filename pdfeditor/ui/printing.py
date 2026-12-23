"""Printing through the system print dialog. Pages are rendered by PyMuPDF and
scaled to fit the printable area, rotated when that gives a better fit."""

from __future__ import annotations

from typing import Callable, Sequence

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrinter
from PySide6.QtWidgets import QProgressDialog, QWidget

from pdfeditor.core import Document

MAX_PRINT_DPI = 300


def pages_to_print(printer: QPrinter, page_count: int, current: int, selected: Sequence[int]) -> list[int]:
    rng = printer.printRange()
    if rng == QPrinter.PrintRange.CurrentPage:
        pages = [current]
    elif rng == QPrinter.PrintRange.Selection:
        pages = list(selected)
    elif rng == QPrinter.PrintRange.PageRange and printer.fromPage() > 0:
        pages = list(range(printer.fromPage() - 1, min(printer.toPage(), page_count)))
    else:
        pages = list(range(page_count))
    if not printer.supportsMultipleCopies() and printer.copyCount() > 1:
        pages = pages * printer.copyCount()  # collated copies done by us
    return pages


def print_pages(printer: QPrinter, doc: Document, pages: Sequence[int],
                progress: Callable[[int], bool] | None = None) -> int:
    """Render `pages` to an already-configured printer. Returns pages printed."""
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError("Could not start printing (is the printer available?)")
    printed = 0
    try:
        res = printer.resolution()
        dpi = min(res, MAX_PRINT_DPI)
        for n, index in enumerate(pages):
            if progress and progress(n) is False:
                break
            if n:
                printer.newPage()
            area = printer.pageLayout().paintRectPixels(res)
            aw, ah = area.width(), area.height()
            w, h = doc.page_size(index)
            rotate = (w > h) != (aw > ah) and w != h
            pw, ph = (h, w) if rotate else (w, h)
            # Fit to the printable area (device pixels); points -> pixels is res/72.
            scale = min(aw / (pw * res / 72), ah / (ph * res / 72))
            tw, th = w * res / 72 * scale, h * res / 72 * scale  # unrotated target size
            img = doc.render(index, dpi / 72)
            qimg = QImage(img.samples, img.width, img.height, img.stride, QImage.Format.Format_RGB888)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(aw / 2, ah / 2)
            if rotate:
                painter.rotate(90)
            painter.drawImage(QRectF(-tw / 2, -th / 2, tw, th), qimg)
            painter.restore()
            printed += 1
    finally:
        painter.end()
    return printed


def print_document(parent: QWidget, doc: Document, current: int, selected: Sequence[int]) -> int | None:
    """Show the print dialog and print. Returns pages printed, or None if cancelled."""
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setDocName(doc.display_name)
    dlg = QPrintDialog(printer, parent)
    dlg.setWindowTitle(f"Print {doc.display_name}")
    options = QAbstractPrintDialog.PrintDialogOption
    dlg.setOptions(options.PrintPageRange | options.PrintCurrentPage | options.PrintToFile
                   | options.PrintShowPageSize | options.PrintCollateCopies
                   | (options.PrintSelection if len(selected) > 1 else options(0)))
    dlg.setMinMax(1, doc.page_count)
    dlg.setFromTo(1, doc.page_count)
    if dlg.exec() != QPrintDialog.DialogCode.Accepted:
        return None
    pages = pages_to_print(printer, doc.page_count, current, selected)
    progress = QProgressDialog("Printing…", "Cancel", 0, len(pages), parent)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(400)

    def tick(n: int) -> bool:
        progress.setValue(n)
        return not progress.wasCanceled()

    try:
        return print_pages(printer, doc, pages, tick)
    finally:
        progress.close()
