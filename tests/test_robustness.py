"""Damaged, encrypted and awkward files; save edge cases; large-document timing."""

import os
import time

import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document, DocumentError, MovePages, RotatePages
from tests.helpers import make_pdf, page_labels


@pytest.mark.parametrize("data", [b"", b"%PDF-1.7\n%%EOF\n", os.urandom(4000)], ids=["empty", "header", "random"])
def test_unreadable_files_raise(tmp_path, data):
    path = tmp_path / "bad.pdf"
    path.write_bytes(data)
    with pytest.raises(DocumentError):
        Document.open(path)


def test_non_pdf_image_raises(tmp_path):
    path = tmp_path / "image.pdf"
    path.write_bytes(pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False).tobytes("png"))
    with pytest.raises(DocumentError):
        Document.open(path)


def test_truncated_file_is_repaired(tmp_path):
    good = make_pdf(tmp_path / "good.pdf", pages=20)
    assert not Document.open(good).repaired
    cut = tmp_path / "cut.pdf"
    data = good.read_bytes()
    cut.write_bytes(data[: len(data) * 3 // 4])
    doc = Document.open(cut)
    assert doc.repaired and doc.page_count > 0
    for i in range(doc.page_count):
        doc.render(i, 0.2)


def _encrypted(path, **kw):
    d = pymupdf.open()
    d.new_page().insert_text((72, 72), "secret")
    d.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, **kw)
    d.close()
    return path


@pytest.mark.parametrize("password", ["user", "owner"])
def test_save_keeps_password(tmp_path, password):
    path = _encrypted(tmp_path / "locked.pdf", user_pw="user", owner_pw="owner")
    doc = Document.open(path, password)
    doc.execute(RotatePages([0], 90))
    doc.save()
    out = pymupdf.open(path)
    assert out.needs_pass
    assert out.authenticate(password)  # the password the user typed still opens it
    assert out[0].rotation == 90 and "secret" in out[0].get_text()


def test_save_keeps_owner_restrictions(tmp_path):
    perms = pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY
    path = _encrypted(tmp_path / "restricted.pdf", owner_pw="owner", permissions=perms)
    doc = Document.open(path)  # no open password
    doc.save()
    out = pymupdf.open(path)
    assert not out.needs_pass
    assert out.metadata["encryption"]
    assert not out.permissions & pymupdf.PDF_PERM_MODIFY
    assert out.permissions & pymupdf.PDF_PERM_PRINT


def test_unencrypted_stays_unencrypted(tmp_path):
    path = make_pdf(tmp_path / "plain.pdf")
    Document.open(path).save()
    assert not pymupdf.open(path).metadata["encryption"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_save_keeps_file_mode(tmp_path):
    path = make_pdf(tmp_path / "shared.pdf")
    path.chmod(0o644)
    Document.open(path).save()
    assert path.stat().st_mode & 0o777 == 0o644


def test_save_into_unwritable_folder_raises_permission_error(tmp_path):
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("needs POSIX permissions as a normal user")
    folder = tmp_path / "ro"
    folder.mkdir()
    path = make_pdf(folder / "doc.pdf")
    before = path.read_bytes()
    doc = Document.open(path)
    doc.execute(RotatePages([0], 90))
    folder.chmod(0o555)
    try:
        with pytest.raises(PermissionError):
            doc.save()
    finally:
        folder.chmod(0o755)
    assert path.read_bytes() == before and doc.is_dirty
    assert list(folder.iterdir()) == [path]  # no temp file left behind


def test_large_document_operations_are_fast(tmp_path):
    """1000 pages: edits and saves stay well under a second (save was 19 s with garbage=3)."""
    src = pymupdf.open()
    for i in range(1000):
        src.new_page().insert_text((72, 72), f"Page {i + 1}")
    path = tmp_path / "big.pdf"
    src.save(path)
    doc = Document.open(path)
    start = time.perf_counter()
    doc.execute(RotatePages(range(1000), 90))
    doc.execute(MovePages(range(0, 1000, 2), 1000))
    doc.execute(DeletePages(range(0, 1000, 3)))
    doc.undo()
    doc.save(tmp_path / "out.pdf")
    elapsed = time.perf_counter() - start
    assert elapsed < 5, f"took {elapsed:.1f}s"
    labels = page_labels(tmp_path / "out.pdf")
    assert len(labels) == 1000 and labels[:2] == ["Page 2", "Page 4"]
