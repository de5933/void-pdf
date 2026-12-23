import pytest
from PySide6.QtWidgets import QMessageBox

from pdfeditor.core import office
from tests.helpers import make_docx, make_pdf

needs_libreoffice = pytest.mark.skipif(office.find_soffice() is None, reason="LibreOffice not installed")


@needs_libreoffice
def test_open_word_document(window, tmp_path):
    src = make_docx(tmp_path / "Letter.docx", body="Dear reader, the quick brown fox.")
    tab = window.open_path(src)
    assert tab is not None
    assert tab.doc.path is None and tab.doc.is_dirty  # a new, unsaved PDF
    assert tab.doc.display_name == "Letter.pdf"
    assert tab.doc.search_page(0, "quick brown fox")
    assert "Converted Letter.docx" in window.statusBar().currentMessage()
    assert window.open_path(src) is tab  # opening again focuses the same tab
    assert len(window.tab_list()) == 1


@needs_libreoffice
def test_drop_word_file_onto_sidebar_inserts_pages(window, tmp_path):
    tab = window.open_path(make_pdf(tmp_path / "base.pdf", 2))
    window.insert_files(tab, [str(make_docx(tmp_path / "Annex.docx", title="Annex A"))], 1)
    assert tab.doc.page_count == 3
    assert tab.doc.search_page(1, "Annex A")


def test_without_libreoffice_explains(window, tmp_path, monkeypatch):
    monkeypatch.setattr(office, "find_soffice", lambda: None)
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text()) or 0)
    assert window.open_path(make_docx(tmp_path / "Letter.docx")) is None
    assert shown and "LibreOffice" in shown[0] and not window.tab_list()


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="uses a shell script as a fake soffice")
def test_conversion_failure_is_reported(window, tmp_path, monkeypatch):
    fake = tmp_path / "soffice"
    fake.write_text("#!/bin/sh\necho 'Error: source file could not be loaded'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PDFEDITOR_SOFFICE", str(fake))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    assert window.open_path(make_docx(tmp_path / "Broken.docx")) is None
    assert warned and "could not convert Broken.docx" in warned[0]
    assert "source file could not be loaded" in warned[0]
