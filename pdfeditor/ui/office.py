"""Open Word/Office files by converting them to PDF with LibreOffice (in the background,
with a cancellable progress dialog)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QWidget

from pdfeditor import APP_TITLE
from pdfeditor.core import office

from . import settings

DOWNLOAD_PAGE = "https://www.libreoffice.org/download/download-libreoffice/"


def convert_office_file(parent: QWidget, path: Path) -> bytes | None:
    """PDF bytes for an Office document, or None (after telling the user why)."""
    soffice = office.find_soffice()
    if soffice is None:
        box = QMessageBox(QMessageBox.Icon.Information, APP_TITLE,
                          f"Can't open {path.name}.\n\n{office.INSTALL_HINT}", parent=parent)
        get = box.addButton("Download LibreOffice", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is get:
            QDesktopServices.openUrl(QUrl(DOWNLOAD_PAGE))
        return None
    profile = office.default_profile_dir(settings.app_data_dir(), soffice)
    with office.output_dir(soffice, profile) as out_dir:
        cmd = office.conversion_command(soffice, path, out_dir, profile)
        proc = QProcess(parent)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        progress = QProgressDialog(f"Converting {path.name} to PDF with LibreOffice…", "Cancel", 0, 0, parent)
        progress.setWindowTitle(APP_TITLE)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(300)
        state = {"cancelled": False}

        def cancel() -> None:
            state["cancelled"] = True
            proc.kill()

        progress.canceled.connect(cancel)
        proc.finished.connect(lambda *_: progress.reset())
        proc.errorOccurred.connect(lambda err: progress.reset() if err == QProcess.ProcessError.FailedToStart else None)
        proc.start(cmd[0], cmd[1:])
        if proc.state() != QProcess.ProcessState.NotRunning:
            progress.exec()
        proc.waitForFinished(2000)
        output = bytes(proc.readAll()).decode(errors="replace")
        failed_to_start = proc.error() == QProcess.ProcessError.FailedToStart
        progress.deleteLater()
        proc.deleteLater()
        if state["cancelled"]:
            return None
        if failed_to_start:
            QMessageBox.warning(parent, APP_TITLE, f"Could not start LibreOffice ({soffice}).")
            return None
        try:
            return office.read_converted(path, out_dir, output)
        except office.ConversionError as e:
            QMessageBox.warning(parent, APP_TITLE, str(e))
            return None
