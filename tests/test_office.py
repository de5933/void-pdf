import sys

import pymupdf
import pytest

from pdfeditor.core import office
from tests.helpers import make_docx

SOFFICE = office.find_soffice()
needs_libreoffice = pytest.mark.skipif(SOFFICE is None, reason="LibreOffice not installed")


def test_office_suffixes():
    assert office.is_office_file("Report.DOCX") and office.is_office_file("x.odt")
    assert not office.is_office_file("x.pdf")
    assert "*.docx" in office.OFFICE_FILTER and "*.xlsx" in office.OFFICE_FILTER


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")
def test_command_uses_private_profile(tmp_path):
    cmd = office.conversion_command("/usr/bin/soffice", tmp_path / "a b.docx", tmp_path / "out", tmp_path / "prof")
    assert cmd[0] == "/usr/bin/soffice" and "--headless" in cmd
    assert f"-env:UserInstallation={(tmp_path / 'prof').as_uri()}" in cmd
    assert cmd[-3:] == ["--outdir", str(tmp_path / "out"), str(tmp_path / "a b.docx")]
    assert (tmp_path / "prof").is_dir()


def test_override_env(monkeypatch, tmp_path):
    fake = tmp_path / "soffice"
    fake.write_text("")
    monkeypatch.setenv("PDFEDITOR_SOFFICE", str(fake))
    assert office.find_soffice() == str(fake)
    monkeypatch.setenv("PDFEDITOR_SOFFICE", str(tmp_path / "missing"))
    assert office.find_soffice() is None


def test_read_converted_reports_failure(tmp_path):
    with pytest.raises(office.ConversionError, match="could not convert x.docx"):
        office.read_converted(tmp_path / "x.docx", tmp_path, "Error: source file could not be loaded")
    (tmp_path / "x.pdf").write_bytes(b"%PDF-1.7")
    assert office.read_converted(tmp_path / "x.docx", tmp_path) == b"%PDF-1.7"


@needs_libreoffice
def test_convert_word_document(tmp_path):
    src = make_docx(tmp_path / "Letter.docx", body="The quick brown fox jumps over the lazy dog.")
    profile = office.default_profile_dir(tmp_path, SOFFICE)
    data = office.convert_to_pdf(src, SOFFICE, profile)
    pdf = pymupdf.open("pdf", data)
    text = pdf[0].get_text()
    assert "Test document" in text and "lazy dog" in text and "Alpha" in text


@needs_libreoffice
def test_convert_missing_file(tmp_path):
    with pytest.raises(office.ConversionError):
        office.convert_to_pdf(tmp_path / "nope.docx", SOFFICE, tmp_path / "prof")
