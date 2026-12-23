from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QInputDialog

from pdfeditor.ui import ocr as ocr_ui
from tests.helpers import TESSDATA, make_scanned_pdf


def test_dialog_lists_bundled_english(qtbot):
    dlg = ocr_ui.OcrDialog(3, 0, [0])
    qtbot.addWidget(dlg)
    assert dlg.language() == "eng" and dlg.run_btn.isEnabled()
    assert dlg.scope.pages() == [0, 1, 2]  # defaults to all pages
    dlg.languages.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert not dlg.run_btn.isEnabled()
    assert (dlg.folder / "eng.traineddata").exists()  # seeded into the per-user folder


def test_add_language_downloads_into_user_folder(qtbot, tmp_path, monkeypatch):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "deu.traineddata").write_bytes((Path(TESSDATA) / "eng.traineddata").read_bytes())
    monkeypatch.setattr(ocr_ui, "DOWNLOAD_URL", src.as_uri() + "/{}.traineddata")
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("German (deu)", True))
    dlg = ocr_ui.OcrDialog(1, 0, [0])
    qtbot.addWidget(dlg)
    dlg.add_language()
    assert (dlg.folder / "deu.traineddata").exists()
    assert dlg.language() == "deu+eng"


def test_job_recognizes_in_workers(qtbot, tmp_path):
    from pdfeditor.core import Document

    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["Alpha invoice", "", "Gamma total"]))
    job = ocr_ui.OcrJob(doc, [0, 1, 2], "eng", TESSDATA, 150, workers=2)
    seen = []
    job.progress.connect(lambda d, t: seen.append((d, t)))
    with qtbot.waitSignal(job.finished, timeout=60000) as blocker:
        job.start()
    results = blocker.args[0]
    assert set(results) == {0, 2}  # the blank page found nothing
    assert seen[-1] == (3, 3)


def test_job_cancel(qtbot, tmp_path):
    from pdfeditor.core import Document

    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["One", "Two", "Three"]))
    job = ocr_ui.OcrJob(doc, [0, 1, 2], "eng", TESSDATA, 150, workers=1)
    with qtbot.waitSignal(job.finished, timeout=10000) as blocker:
        job.start()
        job.cancel()
    assert blocker.args == [None]


def test_menu_action_makes_scan_searchable(window, qtbot, tmp_path, monkeypatch):
    path = make_scanned_pdf(tmp_path / "scan.pdf", ["Searchable after OCR"])
    tab = window.open_path(path)
    assert "looks like a scan" in window.statusBar().currentMessage()
    monkeypatch.setattr(ocr_ui.OcrDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    window.act_ocr.trigger()
    assert tab.doc.search_page(0, "Searchable")
    assert "Recognized text on 1 page" in window.statusBar().currentMessage()
    window.act_undo.trigger()
    assert not tab.doc.search_page(0, "Searchable")

    # Running again skips pages that have text: nothing to do.
    window.act_redo.trigger()
    window.act_ocr.trigger()
    assert "already have text" in window.statusBar().currentMessage()


def test_job_reports_worker_errors(qtbot, tmp_path):
    from pdfeditor.core import Document

    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["One", "Two"]))
    empty = tmp_path / "no-languages"
    empty.mkdir()
    job = ocr_ui.OcrJob(doc, [0, 1], "eng", str(empty), 100, workers=1)
    with qtbot.waitSignal(job.failed, timeout=30000) as blocker:
        job.start()
    assert "page 1" in blocker.args[0]
