"""Editing existing page content: pictures and text blocks; the content tokenizer."""

from pathlib import Path

import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document
from pdfeditor.core.annotations import list_annotations
from pdfeditor.core.content import operations, tokenize
from pdfeditor.core.content_edit import (
    DeleteImage,
    ReplaceImage,
    ReplaceTextBlock,
    TransformImage,
    image_use_at,
    image_uses,
    text_block_at,
    text_blocks,
)
from pdfeditor.core.redaction import mark_areas, redaction_counts

DEJAVU = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
PARA = ("This is a paragraph of text that wraps over several lines so we can test reflowing it "
        "within its block on the page.")


def _pix(w, h, gray):
    p = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    p.clear_with(gray)
    return p


@pytest.fixture
def doc():
    pdf = pymupdf.open()
    img = 0
    for i in range(2):
        page = pdf.new_page()
        page.insert_textbox(pymupdf.Rect(72, 72, 400, 200), PARA, fontname="tiro", fontsize=12)
        page.insert_text((72, 300), "Separate line", fontname="hebo", fontsize=14, color=(0, 0, 1))
        # One image object drawn on both pages (like a logo).
        img = (page.insert_image(pymupdf.Rect(300, 400, 500, 500), pixmap=_pix(40, 20, 90)) if i == 0
               else page.insert_image(pymupdf.Rect(300, 400, 500, 500), xref=img))
        del page
    pdf[1].set_rotation(90)
    return Document(pymupdf.open("pdf", pdf.tobytes()))


def _png(doc, i):
    return doc.pdf[i].get_pixmap(dpi=40).samples


def _r(rect):
    return [round(v) for v in rect]


# ---- tokenizer ----------------------------------------------------------------------


def test_tokenizer_handles_strings_arrays_and_inline_images():
    data = (b"BT [(a\\)b) -20 (c)] TJ ET q BI /W 2 /H 1 /BPC 8 /CS /G ID \x00EI\x01 EI Q "
            b"/P <</MCID 0>> BDC (x(y)z) Tj EMC % comment Do\n1 0 0 1 5 5 cm")
    ops = operations(data)
    assert [o.name for o in ops] == ["BT", "TJ", "ET", "q", "BI", "Q", "BDC", "Tj", "EMC", "cm"]
    assert ops[1].operands[0].raw == b"[(a\\)b) -20 (c)]"
    assert ops[7].operands[0].raw == b"(x(y)z)"
    assert [t.text for t in ops[-1].operands] == ["1", "0", "0", "1", "5", "5"]
    assert all(t.kind != "op" or t.text != "Do" for t in tokenize(data))  # 'Do' in the comment ignored


# ---- pictures -----------------------------------------------------------------------


def test_find_images_including_rotated_page(doc):
    (u0,) = image_uses(doc, 0)
    assert _r(u0.rect) == [300, 400, 500, 500] and u0.aspect == pytest.approx(2)
    (u1,) = image_uses(doc, 1)
    assert _r(u1.rect) == [342, 300, 442, 500]  # turned with the page
    assert image_use_at(doc, 0, (400, 450)) == u0 and image_use_at(doc, 0, (50, 50)) is None


def test_move_resize_only_that_page(doc):
    before = _png(doc, 1)
    u = image_uses(doc, 0)[0]
    doc.execute(TransformImage(doc.page_ids[0], u, (100, 500, 200, 550)))
    assert _r(image_uses(doc, 0)[0].rect) == [100, 500, 200, 550]
    assert doc.history.undo_label == "Resize Picture"
    assert _png(doc, 1) == before
    doc.undo()
    assert _r(image_uses(doc, 0)[0].rect) == [300, 400, 500, 500]


def test_move_on_rotated_page(doc):
    u = image_uses(doc, 1)[0]
    x0, y0, x1, y1 = u.rect
    doc.execute(TransformImage(doc.page_ids[1], u, (x0 + 50, y0 + 20, x1 + 50, y1 + 20)))
    assert _r(image_uses(doc, 1)[0].rect) == _r((x0 + 50, y0 + 20, x1 + 50, y1 + 20))
    assert doc.history.undo_label == "Move Picture"


def test_replace_keeps_shape_and_delete(doc):
    u = image_uses(doc, 0)[0]
    tall = _pix(10, 40, 30).tobytes("png")
    doc.execute(ReplaceImage(doc.page_ids[0], u, tall))
    (new,) = image_uses(doc, 0)
    assert new.name != u.name
    assert _r(new.rect) == [388, 400, 412, 500]  # 1:4 fitted into 200x100, centred
    assert doc.pdf[0].get_pixmap(dpi=72).pixel(400, 450) == (30, 30, 30)
    doc.execute(DeleteImage(doc.page_ids[0], new))
    assert image_uses(doc, 0) == []
    assert len(image_uses(doc, 1)) == 1  # the shared image is still on page 2
    with pytest.raises(ValueError):
        doc.execute(ReplaceImage(doc.page_ids[1], image_uses(doc, 1)[0], b"not an image"))


def test_image_edit_undo_after_page_delete(doc):
    u = image_uses(doc, 0)[0]
    doc.execute(DeleteImage(doc.page_ids[0], u))
    doc.execute(DeletePages([0]))
    doc.undo()
    doc.undo()
    assert len(image_uses(doc, 0)) == 1


# ---- text ---------------------------------------------------------------------------


def test_blocks(doc):
    blocks = text_blocks(doc, 0)
    para, line = blocks
    assert para.text == PARA and para.size == 12 and para.serif and not para.bold
    assert para.line_height > 1 and para.angle == 0
    assert line.text == "Separate line" and line.bold and line.color == (0, 0, 1)
    assert text_block_at(doc, 0, (100, 295)).text == "Separate line"
    (rot_line,) = [b for b in text_blocks(doc, 1) if "Separate" in b.text]
    assert rot_line.rect[0] > 500  # displayed coordinates on the rotated page


def test_edit_reflows_and_grows(doc):
    para = text_blocks(doc, 0)[0]
    new = "Edited. " + PARA + " Plus enough extra words at the end to need more lines than before, surely."
    cmd = ReplaceTextBlock(doc.page_ids[0], para, new)
    doc.execute(cmd)
    after = [b for b in text_blocks(doc, 0) if b.text.startswith("Edited.")]
    assert len(after) == 1 and after[0].text == new
    assert after[0].rect[3] > para.rect[3]  # grew downwards
    assert after[0].rect[2] <= para.rect[2] + 20  # within the block's width
    assert after[0].size == 12 and "Roman" in after[0].font  # a Times face, like the original
    assert "Separate line" in doc.pdf[0].get_text()  # neighbours untouched


def test_edit_keeps_style_on_rotated_page_and_undo(doc):
    before = _png(doc, 1)
    line = [b for b in text_blocks(doc, 1) if "Separate" in b.text][0]
    doc.execute(ReplaceTextBlock(doc.page_ids[1], line, "Changed"))
    (b,) = [b for b in text_blocks(doc, 1) if b.text == "Changed"]
    assert b.color == (0, 0, 1) and b.bold and b.size == 14 and b.angle == line.angle
    assert abs(b.rect[0] - line.rect[0]) < 3 or abs(b.rect[2] - line.rect[2]) < 3
    doc.undo()
    assert _png(doc, 1) == before


def test_delete_all_text_of_block(doc):
    line = text_blocks(doc, 0)[1]
    doc.execute(ReplaceTextBlock(doc.page_ids[0], line, "   "))
    assert "Separate" not in doc.pdf[0].get_text()


def test_edit_does_not_apply_users_redaction_marks(doc):
    doc.execute(mark_areas(doc, [(0, (72, 280, 160, 305))]))  # a mark over "Separate line"
    para = text_blocks(doc, 0)[0]
    doc.execute(ReplaceTextBlock(doc.page_ids[0], para, "New text"))
    assert redaction_counts(doc) == {0: 1}
    assert "Separate line" in doc.pdf[0].get_text()
    assert [a.subtype for a in list_annotations(doc, 0)] == ["Redact"]


def test_too_long_text_refused(doc):
    line = text_blocks(doc, 0)[1]
    with pytest.raises(ValueError, match="doesn't fit"):
        doc.execute(ReplaceTextBlock(doc.page_ids[0], line, "word " * 3000))
    assert "Separate line" in doc.pdf[0].get_text()  # rolled back


@pytest.mark.skipif(not DEJAVU.exists(), reason="DejaVu Sans not installed")
def test_reuses_embedded_font_when_it_has_the_glyphs():
    def make(subset):
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 100), "Embedded font text", fontname="dejavu", fontfile=str(DEJAVU), fontsize=13)
        del page
        if subset:  # only the glyphs used are kept (and this subset has no Unicode map)
            pdf.subset_fonts()
        return Document(pymupdf.open("pdf", pdf.tobytes()))

    doc = make(subset=False)  # the whole font is embedded
    (block,) = text_blocks(doc, 0)
    cmd = ReplaceTextBlock(doc.page_ids[0], block, "Quiz: XYZ and more")
    doc.execute(cmd)
    assert cmd.font_used.startswith("original font")
    assert "DejaVu" in text_blocks(doc, 0)[0].font

    doc = make(subset=True)
    (block,) = text_blocks(doc, 0)
    cmd = ReplaceTextBlock(doc.page_ids[0], block, "Quiz: XYZ")
    doc.execute(cmd)
    assert cmd.font_used == "Helvetica"  # sans, like DejaVu Sans
    assert text_blocks(doc, 0)[0].text == "Quiz: XYZ"
