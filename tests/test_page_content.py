"""Page labels, watermarks / headers / footers / Bates numbers, and redaction."""

import datetime as dt

import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document
from pdfeditor.core.page_labels import LabelRange, SetPageLabels, find_label, format_number, get_label_ranges
from pdfeditor.core.redaction import ApplyRedactions, mark_areas, redaction_counts, search_areas
from pdfeditor.core.stamps import (
    AddHeaderFooter,
    AddWatermark,
    HeaderFooter,
    RemoveStamps,
    Watermark,
    bates_number,
    page_stamps,
)

from .helpers import make_pdf


def _png(doc, i, dpi=40):
    return doc.pdf[i].get_pixmap(dpi=dpi).samples


def _display_hits(doc, i, text):
    page = doc.pdf[i]
    return [tuple(pymupdf.Rect(r) * page.rotation_matrix) for r in page.search_for(text)]


# ---- page labels ------------------------------------------------------------------


def test_number_styles():
    assert [format_number("r", n) for n in (1, 4, 9, 14, 40)] == ["i", "iv", "ix", "xiv", "xl"]
    assert format_number("R", 1994) == "MCMXCIV"
    assert [format_number("a", n) for n in (1, 26, 27, 53)] == ["a", "z", "aa", "aaa"]
    assert format_number("A", 2) == "B" and format_number("", 5) == ""


def test_set_labels_undo_and_save(tmp_path):
    doc = Document.open(make_pdf(tmp_path / "a.pdf", pages=6))
    assert not doc.has_labels and doc.page_label(2) == "3"
    doc.execute(SetPageLabels([LabelRange(0, "r"), LabelRange(2, "D", "A-", 1), LabelRange(5, "", "Back")]))
    assert [doc.page_label(i) for i in range(6)] == ["i", "ii", "A-1", "A-2", "A-3", "Back"]
    assert find_label(doc, "ii") == 1 and find_label(doc, "a-3") == 4 and find_label(doc, "6") == 5
    assert find_label(doc, "zz") is None
    doc.undo()
    assert not doc.has_labels
    doc.redo()
    doc.save()
    again = Document.open(doc.path)
    assert get_label_ranges(again)[1] == LabelRange(2, "D", "A-", 1)
    again.execute(SetPageLabels([]))
    assert not again.has_labels


def test_labels_validation(tmp_path):
    doc = Document.open(make_pdf(tmp_path / "a.pdf", pages=3))
    with pytest.raises(ValueError):
        doc.execute(SetPageLabels([LabelRange(1, "r")]))  # must start at page 1
    with pytest.raises(ValueError):
        doc.execute(SetPageLabels([LabelRange(0), LabelRange(0, "r")]))
    with pytest.raises(ValueError):
        doc.execute(SetPageLabels([LabelRange(0), LabelRange(7)]))


def test_labels_follow_page_deletion(tmp_path):
    doc = Document.open(make_pdf(tmp_path / "a.pdf", pages=4))
    doc.execute(SetPageLabels([LabelRange(0, "r")]))
    doc.execute(DeletePages([3]))
    assert [doc.page_label(i) for i in range(3)] == ["i", "ii", "iii"]  # no stale cache


# ---- stamps -----------------------------------------------------------------------


@pytest.fixture
def doc3(tmp_path):
    doc = Document.open(make_pdf(tmp_path / "s.pdf", pages=3))
    doc.pdf[1].set_rotation(90)
    return doc


def test_header_footer_positions_and_fields(doc3):
    spec = HeaderFooter({"tl": "{file}", "tc": "Report", "br": "Page {page} of {pages}", "bl": "{bates}",
                         "tr": "{date}"}, bates_prefix="ABC-", bates_start=7, bates_digits=4)
    doc3.execute(AddHeaderFooter(doc3.page_ids, spec, file_name="s.pdf", today=dt.date(2026, 11, 19)))
    for i in range(3):
        w, h = doc3.page_size(i)
        (r,) = _display_hits(doc3, i, f"Page {i + 1} of 3")
        assert r[2] == pytest.approx(w - 36, abs=2) and r[3] > h - 40  # bottom right, as displayed
        (b,) = _display_hits(doc3, i, f"ABC-{7 + i:04d}")
        assert b[0] == pytest.approx(36, abs=2)
        (d,) = _display_hits(doc3, i, "19/11/2026")
        assert d[1] < 40
        assert page_stamps(doc3, i) == ["HeaderFooter"]
    assert doc3.history.undo_label == "Add Bates Numbers"


def test_bates_numbers_follow_page_order(doc3):
    ids = doc3.page_ids
    doc3.execute(AddHeaderFooter([ids[2], ids[0]], HeaderFooter({"br": "{bates}"}, bates_digits=3)))
    assert _display_hits(doc3, 0, "001") and _display_hits(doc3, 2, "002")
    assert page_stamps(doc3, 1) == []
    assert bates_number(HeaderFooter(bates_prefix="X", bates_suffix="-C", bates_digits=5), 42) == "X00042-C"


def test_watermark_undo_and_remove_after_reopen(doc3, tmp_path):
    before = [_png(doc3, i) for i in range(3)]
    doc3.execute(AddWatermark(doc3.page_ids, Watermark("DRAFT")))
    doc3.execute(AddHeaderFooter(doc3.page_ids, HeaderFooter({"bc": "{page}"})))
    assert all(page_stamps(doc3, i) == ["HeaderFooter", "Watermark"] for i in range(3))
    assert "DRAFT" in doc3.pdf[0].get_text()
    doc3.undo()
    doc3.undo()
    assert [_png(doc3, i) for i in range(3)] == before
    doc3.redo()
    doc3.redo()
    out = doc3.save(tmp_path / "stamped.pdf")
    again = Document.open(out)
    again.execute(RemoveStamps(again.page_ids, {"Watermark"}))
    assert "DRAFT" not in again.pdf[0].get_text()
    assert all(page_stamps(again, i) == ["HeaderFooter"] for i in range(3))
    again.execute(RemoveStamps(again.page_ids))
    assert all(page_stamps(again, i) == [] for i in range(3))
    assert "The quick brown fox" in again.pdf[0].get_text()  # original content untouched
    with pytest.raises(ValueError):
        again.execute(RemoveStamps(again.page_ids))


def test_watermark_behind_content(doc3):
    doc3.execute(AddWatermark([doc3.page_ids[0]], Watermark("UNDER", behind=True)))
    assert page_stamps(doc3, 0) == ["Watermark"]
    words = doc3.pdf[0].get_text("words")
    assert words[0][4] == "UNDER"  # drawn first: under the page content


def test_empty_header_refused(doc3):
    with pytest.raises(ValueError):
        doc3.execute(AddHeaderFooter(doc3.page_ids, HeaderFooter({"tl": "  "})))
    assert not doc3.history.can_undo


# ---- redaction --------------------------------------------------------------------


@pytest.fixture
def secret_doc():
    pdf = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    pix.clear_with(120)
    img = 0
    for i in range(2):
        page = pdf.new_page()
        page.insert_text((72, 100), "Secret number 12345 here")
        page.insert_text((72, 130), "Public text")
        # The same image object on both pages, like a logo.
        img = page.insert_image(pymupdf.Rect(72, 200, 272, 400), pixmap=pix) if i == 0 else \
            page.insert_image(pymupdf.Rect(72, 200, 272, 400), xref=img)
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 88, 250, 104),
                          "uri": "https://example.com/12345"})
    w = pymupdf.Widget()
    w.field_type, w.field_name, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, "leak", pymupdf.Rect(300, 88, 400, 104)
    w.field_value = "12345"
    page = pdf[0]
    page.add_widget(w)
    del page
    pdf[1].set_rotation(90)
    return Document(pymupdf.open("pdf", pdf.tobytes()))


def test_redact_text_links_fields_and_image_pixels(secret_doc):
    doc = secret_doc
    before = [_png(doc, i) for i in range(2)]
    areas = search_areas(doc, "12345")
    assert [i for i, _ in areas] == [0, 0, 1]  # page text twice on page 1 (text + field), once on page 2
    areas.append((0, (72, 200, 150, 250)))  # the top-left of the picture on page 1
    doc.execute(mark_areas(doc, areas))
    assert redaction_counts(doc) == {0: 3, 1: 1}
    doc.execute(ApplyRedactions(doc.page_ids))
    for i in range(2):
        page = doc.pdf[i]
        text = page.get_text()
        assert "12345" not in text and "Secret number" in text and "Public text" in text
        assert page.get_links() == [] and list(page.widgets()) == [] and list(page.annots()) == []
    del page
    assert redaction_counts(doc) == {}
    p0 = doc.pdf[0].get_pixmap(dpi=72)
    assert p0.pixel(100, 220) == (0, 0, 0)  # blacked out
    assert p0.pixel(200, 350) == (120, 120, 120)  # rest of the picture kept
    p1 = doc.pdf[1].get_pixmap(dpi=72)  # the shared picture on page 2 is untouched
    x, y = (pymupdf.Point(110, 225) * doc.pdf[1].rotation_matrix)
    assert p1.pixel(int(x), int(y)) == (120, 120, 120)

    doc.undo()
    assert redaction_counts(doc) == {0: 3, 1: 1}
    assert len(list(doc.pdf[0].widgets())) == 1
    assert doc.pdf.xref_get_key(doc.pdf.pdf_catalog(), "AcroForm/Fields")[1] != "[]"
    doc.undo()  # the marks
    assert [_png(doc, i) for i in range(2)] == before
    doc.redo()
    doc.redo()
    assert "12345" not in doc.pdf[0].get_text()


def test_redaction_survives_save(secret_doc, tmp_path):
    doc = secret_doc
    doc.execute(mark_areas(doc, search_areas(doc, "12345")))
    doc.execute(ApplyRedactions(doc.page_ids))
    out = doc.save(tmp_path / "redacted.pdf")
    raw = out.read_bytes()
    saved = pymupdf.open(out)
    assert all("12345" not in p.get_text() for p in saved)
    # Not hidden, gone: the number appears nowhere in the decompressed file.
    assert b"12345" not in pymupdf.open(out).tobytes(expand=255) and b"12345" not in raw


def test_apply_without_marks_refused(secret_doc):
    with pytest.raises(ValueError):
        secret_doc.execute(ApplyRedactions(secret_doc.page_ids))
