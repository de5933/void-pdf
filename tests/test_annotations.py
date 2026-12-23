import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document, MovePages, RotatePages
from pdfeditor.core.annotations import (
    AddAnnotation,
    AnnotSpec,
    AnnotStyle,
    DeleteAnnotations,
    TextLayout,
    list_annotations,
    move_annotation,
    resize_annotation,
    restyle_annotation,
    set_annotation_text,
)

RED = (1.0, 0.0, 0.0)
BLUE = (0.0, 0.0, 1.0)


_alive = []


def _pg(pdf, index):
    """Return a page and keep it referenced: PyMuPDF annots die with their page object."""
    page = pdf[index]
    _alive.append(page)
    return page


@pytest.fixture
def doc(pdf5) -> Document:
    return Document.open(pdf5)


def add(doc, index, spec) -> AddAnnotation:
    cmd = AddAnnotation(doc.page_ids[index], spec)
    doc.execute(cmd)
    return cmd


def subtypes(doc, index=0):
    return [a.subtype for a in list_annotations(doc, index)]


def reload(doc, tmp_path) -> pymupdf.Document:
    return pymupdf.open(doc.save(tmp_path / "rt.pdf"))


def text_rects(doc, index, needle):
    layout = TextLayout(doc, index)
    (hit,) = doc.search_page(index, needle)
    x0, y0, x1, y1 = hit
    if x1 - x0 >= y1 - y0:  # horizontal text on screen
        sel = layout.select((x0 + 1, (y0 + y1) / 2), (x1 - 1, (y0 + y1) / 2))
    else:  # page rotated 90/270: text runs vertically on screen
        a, b = ((x0 + x1) / 2, y0 + 1), ((x0 + x1) / 2, y1 - 1)
        sel = layout.select(*sorted([a, b], key=lambda q: layout.char_at(q)))
    return layout, sel


SPECS = {
    "ink": AnnotSpec("ink", AnnotStyle(RED, 3), paths=[[(100, 300), (150, 350), (200, 310)]]),
    "rect": AnnotSpec("rect", AnnotStyle(BLUE, 2), rect=(100, 300, 250, 400)),
    "ellipse": AnnotSpec("ellipse", rect=(100, 300, 250, 400)),
    "line": AnnotSpec("line", paths=[[(100, 300), (300, 450)]]),
    "arrow": AnnotSpec("arrow", paths=[[(100, 300), (300, 450)]]),
    "textbox": AnnotSpec("textbox", AnnotStyle(BLUE, fontsize=14), rect=(100, 300, 300, 360), text="Hello box"),
    "note": AnnotSpec("note", AnnotStyle((1, 0.8, 0)), rect=(400, 100, 400, 100), text="A note"),
}
EXPECTED_SUBTYPE = {"ink": "Ink", "rect": "Square", "ellipse": "Circle", "line": "Line", "arrow": "Line",
                    "textbox": "FreeText", "note": "Text"}


@pytest.mark.parametrize("kind", list(SPECS))
def test_create_each_kind_round_trip(doc, tmp_path, kind):
    add(doc, 1, SPECS[kind])
    assert subtypes(doc, 1) == [EXPECTED_SUBTYPE[kind]]
    out = reload(doc, tmp_path)
    annots = list(_pg(out, 1).annots())
    assert [a.type[1] for a in annots] == [EXPECTED_SUBTYPE[kind]]
    a = annots[0]
    assert a.info["id"].startswith("pdfed-")
    assert a.info["title"]  # author is set
    # Appearance stream exists so other viewers (Acrobat) render it as-is.
    assert out.xref_get_key(a.xref, "AP/N")[0] == "xref"
    if kind in ("textbox", "note"):
        assert a.info["content"] == SPECS[kind].text
    if kind == "arrow":
        assert a.line_ends == (pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
    if kind == "rect":
        assert a.colors["stroke"] == pytest.approx(BLUE)
        assert a.border["width"] == pytest.approx(2)


def test_annotation_renders(doc):
    before = doc.render(0, 1.0, clip=(100, 300, 250, 400)).samples
    add(doc, 0, SPECS["rect"])
    after = doc.render(0, 1.0, clip=(100, 300, 250, 400)).samples
    assert before != after


@pytest.mark.parametrize("kind", ["highlight", "underline", "strikeout"])
def test_text_markup(doc, tmp_path, kind):
    layout, sel = text_rects(doc, 2, "quick brown")
    assert layout.text(sel) == "quick brown"
    rects = layout.rects(sel)
    assert len(rects) == 1
    add(doc, 2, AnnotSpec(kind, AnnotStyle((1, 1, 0)), rects=rects))
    out = reload(doc, tmp_path)
    (a,) = _pg(out, 2).annots()
    assert a.type[1] == {"highlight": "Highlight", "underline": "Underline", "strikeout": "StrikeOut"}[kind]
    # The marked-up text is what the annotation covers.
    assert out[2].get_textbox(a.rect + (1, 2, -1, -2)).strip() == "quick brown"


def test_text_selection_spans_lines(doc):
    layout = TextLayout(doc, 0)
    (p,) = doc.search_page(0, "Page 1")
    (fox,) = doc.search_page(0, "fox")
    sel = layout.select((p[0] + 1, (p[1] + p[3]) / 2), (fox[2] - 1, (fox[1] + fox[3]) / 2))
    assert layout.text(sel) == "Page 1\nThe quick brown fox"
    assert len(layout.rects(sel)) == 2


def test_text_selection_on_rotated_page(doc):
    doc.execute(RotatePages([0], 90))
    layout, sel = text_rects(doc, 0, "lazy dog")
    assert layout.text(sel) == "lazy dog"
    (r,) = layout.rects(sel)
    assert r[3] - r[1] > r[2] - r[0]  # vertical on screen


def test_blank_page_has_no_text(doc):
    from pdfeditor.core import InsertBlankPage

    doc.execute(InsertBlankPage(0))
    layout = TextLayout(doc, 0)
    assert not layout and layout.select((10, 10), (100, 100)) is None


def test_add_undo_redo(doc):
    cmd = add(doc, 0, SPECS["rect"])
    nm = cmd.nm
    doc.undo()
    assert subtypes(doc) == []
    doc.redo()
    assert [a.nm for a in list_annotations(doc, 0)] == [nm]


def test_delete_undo_restores_exact_object(doc, tmp_path):
    add(doc, 0, SPECS["rect"])
    add(doc, 0, SPECS["note"])
    infos = list_annotations(doc, 0)
    doc.execute(DeleteAnnotations([(doc.page_ids[0], infos[1].nm)]))
    assert subtypes(doc) == ["Square"]
    doc.undo()
    assert [a.nm for a in list_annotations(doc, 0)] == [i.nm for i in infos]  # order kept
    # Popup (if any) restored too, and the note keeps its text after a save round-trip.
    out = reload(doc, tmp_path)
    assert [a.info["content"] for a in _pg(out, 0).annots() if a.type[1] == "Text"] == ["A note"]


def test_delete_foreign_annotation_and_undo(pdf5, tmp_path):
    with pymupdf.open(pdf5) as d:  # annotation made by "another app", no /NM of ours
        a = d[0].add_polygon_annot([(100, 100), (200, 120), (150, 200)])
        a.set_colors(stroke=(0, 1, 0))
        a.update()
        d.saveIncr()
    doc = Document.open(pdf5)
    (info,) = list_annotations(doc, 0)
    assert info.subtype == "Polygon" and not info.ours
    before = doc.render(0, 1.0).samples
    doc.execute(DeleteAnnotations([(doc.page_ids[0], info.nm)]))
    assert subtypes(doc) == []
    doc.undo()
    assert subtypes(doc) == ["Polygon"]
    assert doc.render(0, 1.0).samples == before


def test_delete_survives_save_in_between(doc, tmp_path):
    add(doc, 0, SPECS["rect"])
    (info,) = list_annotations(doc, 0)
    doc.execute(DeleteAnnotations([(doc.page_ids[0], info.nm)]))
    doc.save(tmp_path / "mid.pdf")
    with pymupdf.open(tmp_path / "mid.pdf") as mid:
        assert list(mid[0].annots()) == []
    doc.undo()
    assert subtypes(doc) == ["Square"]


def test_move(doc, tmp_path):
    add(doc, 0, SPECS["rect"])
    (info,) = list_annotations(doc, 0)
    doc.execute(move_annotation(doc.page_ids[0], info.nm, 50, -20))
    (moved,) = list_annotations(doc, 0)
    assert moved.rect == pytest.approx(tuple(v + d for v, d in zip(info.rect, (50, -20, 50, -20))), abs=0.01)
    doc.undo()
    assert list_annotations(doc, 0)[0].rect == pytest.approx(info.rect, abs=0.01)
    doc.redo()
    out = reload(doc, tmp_path)
    assert tuple(next(_pg(out, 0).annots()).rect) == pytest.approx(moved.rect, abs=0.01)


def test_move_line_and_ink_moves_vertices(doc):
    add(doc, 0, SPECS["line"])
    add(doc, 0, SPECS["ink"])
    line, ink = list_annotations(doc, 0)
    pid = doc.page_ids[0]
    doc.execute(move_annotation(pid, line.nm, 10, 5))
    doc.execute(move_annotation(pid, ink.nm, -10, 20))
    line2, ink2 = list_annotations(doc, 0)
    assert line2.paths[0][0] == pytest.approx((line.paths[0][0][0] + 10, line.paths[0][0][1] + 5), abs=0.01)
    assert ink2.paths[0][1] == pytest.approx((ink.paths[0][1][0] - 10, ink.paths[0][1][1] + 20), abs=0.01)


def test_move_on_rotated_page(doc):
    doc.execute(RotatePages([0], 90))
    add(doc, 0, AnnotSpec("rect", rect=(100, 100, 200, 150)))
    (info,) = list_annotations(doc, 0)
    assert info.rect == pytest.approx((100, 100, 200, 150), abs=1.5)  # displayed coords round-trip
    doc.execute(move_annotation(doc.page_ids[0], info.nm, 30, 0))
    (moved,) = list_annotations(doc, 0)
    assert moved.rect[0] == pytest.approx(info.rect[0] + 30, abs=0.01)
    assert moved.rect[1] == pytest.approx(info.rect[1], abs=0.01)


def test_resize(doc):
    add(doc, 0, SPECS["rect"])
    (info,) = list_annotations(doc, 0)
    new = (info.rect[0], info.rect[1], info.rect[2] + 100, info.rect[3] + 50)
    doc.execute(resize_annotation(doc.page_ids[0], info.nm, info.rect, new))
    (r,) = list_annotations(doc, 0)
    assert r.rect == pytest.approx(new, abs=1.0)
    doc.undo()
    assert list_annotations(doc, 0)[0].rect == pytest.approx(info.rect, abs=0.01)


def test_resize_textbox_keeps_text(doc, tmp_path):
    add(doc, 0, SPECS["textbox"])
    (info,) = list_annotations(doc, 0)
    doc.execute(resize_annotation(doc.page_ids[0], info.nm, info.rect, (100, 300, 400, 420)))
    out = reload(doc, tmp_path)
    a = next(_pg(out, 0).annots())
    assert a.info["content"] == "Hello box"
    assert out[0].get_textbox(a.rect).strip() == "Hello box"


def test_restyle_and_undo(doc, tmp_path):
    add(doc, 0, SPECS["rect"])
    (info,) = list_annotations(doc, 0)
    doc.execute(restyle_annotation(doc.page_ids[0], info.nm, color=RED, width=5))
    out = reload(doc, tmp_path)
    a = next(_pg(out, 0).annots())
    assert a.colors["stroke"] == pytest.approx(RED) and a.border["width"] == pytest.approx(5)
    doc.undo()
    a = next(_pg(doc.pdf, 0).annots())
    assert a.colors["stroke"] == pytest.approx(BLUE) and a.border["width"] == pytest.approx(2)


def test_edit_text(doc, tmp_path):
    add(doc, 0, SPECS["textbox"])
    add(doc, 0, SPECS["note"])
    box, note = list_annotations(doc, 0)
    pid = doc.page_ids[0]
    doc.execute(set_annotation_text(pid, box.nm, "Changed"))
    doc.execute(set_annotation_text(pid, note.nm, "New note"))
    out = reload(doc, tmp_path)
    contents = {a.type[1]: a.info["content"] for a in _pg(out, 0).annots() if a.type[1] != "Popup"}
    assert contents == {"FreeText": "Changed", "Text": "New note"}
    a = next(a for a in _pg(out, 0).annots() if a.type[1] == "FreeText")
    assert out[0].get_textbox(a.rect).strip() == "Changed"
    doc.undo()
    doc.undo()
    assert [a.contents for a in list_annotations(doc, 0)] == ["Hello box", "A note"]


def test_annotation_commands_follow_page_moves(doc):
    cmd = add(doc, 3, SPECS["rect"])
    doc.execute(MovePages([3], 0))
    assert subtypes(doc, 0) == ["Square"]
    doc.execute(move_annotation(cmd.page_id, cmd.nm, 5, 5))
    doc.undo()
    doc.undo()
    assert subtypes(doc, 3) == ["Square"]


def test_undo_through_page_delete_and_restore(doc):
    """Page delete+undo replaces the page with a copy; annotation undo must still work."""
    cmd = add(doc, 1, SPECS["rect"])
    (info,) = list_annotations(doc, 1)
    doc.execute(DeleteAnnotations([(cmd.page_id, info.nm)]))
    doc.execute(DeletePages([1]))
    doc.undo()  # page restored as a copy
    doc.undo()  # annotation re-attached to the copied page
    assert subtypes(doc, 1) == ["Square"]
    doc.undo()  # remove the added annotation
    assert subtypes(doc, 1) == []
    while doc.redo():
        pass
    assert doc.page_count == 4


def test_list_assigns_missing_and_duplicate_nm(pdf5):
    with pymupdf.open(pdf5) as d:
        a = d[0].add_rect_annot((10, 10, 50, 50))
        b = d[0].add_rect_annot((60, 60, 90, 90))
        d.xref_set_key(a.xref, "NM", "(dup)")
        d.xref_set_key(b.xref, "NM", "(dup)")
        d.saveIncr()
    doc = Document.open(pdf5)
    nms = [a.nm for a in list_annotations(doc, 0)]
    assert len(set(nms)) == 2
    assert [a.nm for a in list_annotations(doc, 0)] == nms  # stable
