import docx
import pymupdf
import pytest

from pdfeditor.core import AddAnnotation, AddTextLayer, AnnotSpec, AnnotStyle, Document, recognize, render_page
from pdfeditor.core.word import is_ocr_scan, is_scan_without_text, pdf_to_docx, prepare_for_word
from tests.helpers import TESSDATA, draw_table, make_pdf, make_scanned_pdf


def _paragraphs(path):
    return [p.text for p in docx.Document(path).paragraphs if p.text.strip()]


def test_text_and_table_round_trip(tmp_path):
    pdf = pymupdf.open()
    p = pdf.new_page()
    p.insert_text((72, 72), "Quarterly Report", fontsize=20)
    p.insert_text((72, 110), "The quick brown fox jumps over the lazy dog.", fontsize=11)
    draw_table(p, [["Region", "Q1"], ["North", "1,250"], ["South", "3,100"]], origin=(72, 160))
    progress = []
    out = pdf_to_docx(prepare_for_word(pdf, [0]), tmp_path / "report.docx", report=progress.append)
    word = docx.Document(out)
    assert any("Quarterly Report" in t for t in _paragraphs(out))
    assert any("lazy dog" in t for t in _paragraphs(out))
    rows = [[c.text for c in r.cells] for t in word.tables for r in t.rows]
    assert rows == [["Region", "Q1"], ["North", "1,250"], ["South", "3,100"]]
    assert progress and progress[-1] == 1.0 and progress == sorted(progress)


def test_only_chosen_pages(tmp_path):
    pdf = pymupdf.open(make_pdf(tmp_path / "five.pdf", 5))
    out = pdf_to_docx(prepare_for_word(pdf, [1, 3]), tmp_path / "two.docx")
    text = " ".join(_paragraphs(out))
    assert "Page 2" in text and "Page 4" in text and "Page 1" not in text


def test_annotations_are_included(tmp_path):
    doc = Document.open(make_pdf(tmp_path / "five.pdf", 1))
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("textbox", AnnotStyle((0, 0, 0), fontsize=12),
                                           rect=(300, 300, 500, 340), text="Reviewed by Ann")))
    with_annots = pdf_to_docx(prepare_for_word(doc.pdf, [0]), tmp_path / "a.docx")
    without = pdf_to_docx(prepare_for_word(doc.pdf, [0], include_annotations=False), tmp_path / "b.docx")
    assert "Reviewed by Ann" in docx_text(with_annots)
    assert "Reviewed by Ann" not in docx_text(without)
    assert doc.pdf[0].first_annot is not None  # the open document is untouched


def docx_text(path):
    word = docx.Document(path)
    parts = [p.text for p in word.paragraphs]
    parts += [c.text for t in word.tables for r in t.rows for c in r.cells]
    # Text boxes live in drawing XML, not body paragraphs.
    parts += [t.text or "" for t in word.element.body.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")]
    return " ".join(parts)


def test_ocr_scan_becomes_editable_text(tmp_path):
    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["Invoice number 4471 total due"]))
    assert is_scan_without_text(doc.pdf[0]) and not is_ocr_scan(doc.pdf[0])
    doc.execute(AddTextLayer({0: recognize(render_page(doc, 0, 300), "eng", TESSDATA)}))
    assert is_ocr_scan(doc.pdf[0])
    out = pdf_to_docx(prepare_for_word(doc.pdf, [0]), tmp_path / "scan.docx")
    assert any("Invoice number 4471 total due" in t for t in _paragraphs(out))  # with spaces
    assert not docx.Document(out).inline_shapes  # the scan picture is not copied


def test_normal_page_is_not_treated_as_scan(tmp_path):
    pdf = pymupdf.open(make_pdf(tmp_path / "p.pdf", 1))
    assert not is_ocr_scan(pdf[0]) and not is_scan_without_text(pdf[0])


def test_failed_write_leaves_no_temp(tmp_path):
    with pytest.raises(Exception):
        pdf_to_docx(b"not a pdf", tmp_path / "x.docx")
    assert not list(tmp_path.iterdir())
