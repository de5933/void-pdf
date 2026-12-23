import pymupdf
import pytest

from pdfeditor.core import (
    DeletePages,
    Document,
    InsertBlankPage,
    InsertPages,
    MovePages,
    RotatePages,
    extract_pages,
)
from tests.helpers import make_pdf, page_labels


def labels(doc: Document) -> list[str]:
    return [lab.replace("Page ", "") for lab in page_labels(doc.pdf)]


@pytest.fixture
def doc(pdf5) -> Document:
    return Document.open(pdf5)


def round_trip(doc: Document, tmp_path) -> pymupdf.Document:
    out = doc.save(tmp_path / "rt.pdf")
    return pymupdf.open(out)


# ---- move -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "indices, dest, expected",
    [
        ([0], 3, "2 3 1 4 5"),
        ([4], 0, "5 1 2 3 4"),
        ([1, 3], 5, "1 3 5 2 4"),
        ([1, 3], 0, "2 4 1 3 5"),
        ([0, 4], 2, "2 1 5 3 4"),
        ([2], 2, "1 2 3 4 5"),  # no-op
        ([2], 3, "1 2 3 4 5"),  # no-op (before the page right after itself)
    ],
)
def test_move_pages(doc, indices, dest, expected):
    ids = doc.page_ids
    cmd = MovePages(indices, dest)
    doc.execute(cmd)
    assert " ".join(labels(doc)) == expected
    # ids follow pages
    assert sorted(doc.page_ids) == sorted(ids)
    assert [labels(doc)[p] for p in cmd.new_positions] == [str(i + 1) for i in sorted(indices)]
    doc.undo()
    assert labels(doc) == ["1", "2", "3", "4", "5"]
    assert doc.page_ids == ids
    doc.redo()
    assert " ".join(labels(doc)) == expected


def test_move_keeps_page_identity_and_render_key(doc):
    key = doc.page_key(0)
    doc.execute(MovePages([0], 5))
    assert doc.page_key(4) == key


def test_move_round_trip(doc, tmp_path):
    doc.execute(MovePages([4], 0))
    assert [lab for lab in page_labels(round_trip(doc, tmp_path))] == ["Page 5", "Page 1", "Page 2", "Page 3", "Page 4"]


# ---- rotate -----------------------------------------------------------------------


def test_rotate(doc, tmp_path):
    doc.execute(RotatePages([0, 2], 90))
    assert [p.rotation for p in doc.pdf] == [90, 0, 90, 0, 0]
    assert doc.history.undo_label == "Rotate Right"
    doc.execute(RotatePages([0], -90))
    assert doc.pdf[0].rotation == 0
    assert doc.history.undo_label == "Rotate Left"
    doc.execute(RotatePages([2], 270))
    assert doc.pdf[2].rotation == 0
    doc.undo()
    doc.undo()
    assert [p.rotation for p in doc.pdf] == [90, 0, 90, 0, 0]
    assert [p.rotation for p in round_trip(doc, tmp_path)] == [90, 0, 90, 0, 0]
    doc.undo()
    assert [p.rotation for p in doc.pdf] == [0] * 5


def test_rotate_rejects_bad_angle():
    with pytest.raises(ValueError):
        RotatePages([0], 45)


# ---- delete -----------------------------------------------------------------------


def test_delete_and_undo(doc, tmp_path):
    ids = doc.page_ids
    doc.execute(DeletePages([3, 1]))
    assert labels(doc) == ["1", "3", "5"]
    assert doc.page_ids == [ids[0], ids[2], ids[4]]
    assert doc.history.undo_label == "Delete 2 Pages"
    assert page_labels(round_trip(doc, tmp_path)) == ["Page 1", "Page 3", "Page 5"]
    doc.undo()
    assert labels(doc) == ["1", "2", "3", "4", "5"]
    assert doc.page_ids == ids
    doc.redo()
    assert labels(doc) == ["1", "3", "5"]


def test_delete_preserves_annotations_and_toc_on_undo(doc):
    doc.pdf[1].add_text_annot((100, 100), "note on page 2")
    doc.pdf.set_toc([[1, "Two", 2], [1, "Four", 4]])
    doc.execute(DeletePages([1]))
    doc.undo()
    annots = list(doc.pdf[1].annots())
    assert len(annots) == 1 and annots[0].info["content"] == "note on page 2"
    assert doc.pdf.get_toc() == [[1, "Two", 2], [1, "Four", 4]]


def test_cannot_delete_all_pages(doc):
    with pytest.raises(ValueError):
        doc.execute(DeletePages(range(5)))
    assert doc.page_count == 5 and not doc.is_dirty


def test_delete_out_of_range(doc):
    with pytest.raises(IndexError):
        doc.execute(DeletePages([7]))


# ---- insert -----------------------------------------------------------------------


def test_insert_blank(doc, tmp_path):
    doc.execute(InsertBlankPage(2, 300, 400))
    assert doc.page_count == 6
    assert doc.page_size(2) == (300, 400)
    assert labels(doc) == ["1", "2", "", "3", "4", "5"]
    new_id = doc.page_ids[2]
    doc.undo()
    assert doc.page_count == 5
    doc.redo()
    assert doc.page_ids[2] == new_id  # redo keeps identity
    assert round_trip(doc, tmp_path).page_count == 6


def test_insert_blank_at_end(doc):
    doc.execute(InsertBlankPage(5))
    assert doc.page_count == 6 and labels(doc)[5] == ""


def test_insert_pages_from_other_pdf(doc, tmp_path):
    other = pymupdf.open(make_pdf(tmp_path / "other.pdf", 3, label="Other"))
    cmd = InsertPages(1, other, pages=[0, 2], name="other.pdf")
    other.close()  # command owns a copy
    doc.execute(cmd)
    assert page_labels(doc.pdf) == ["Page 1", "Other 1", "Other 3", "Page 2", "Page 3", "Page 4", "Page 5"]
    assert doc.history.undo_label == "Insert 2 Pages from other.pdf"
    doc.undo()
    assert labels(doc) == ["1", "2", "3", "4", "5"]
    doc.redo()
    assert page_labels(round_trip(doc, tmp_path))[1:3] == ["Other 1", "Other 3"]


def test_insert_all_pages_at_start(doc, tmp_path):
    other = pymupdf.open(make_pdf(tmp_path / "other.pdf", 2, label="Other"))
    doc.execute(InsertPages(0, other))
    assert page_labels(doc.pdf)[:3] == ["Other 1", "Other 2", "Page 1"]


def test_mixed_sequence_undo_all(doc):
    original_ids = doc.page_ids
    doc.execute(MovePages([0], 5))
    doc.execute(DeletePages([1]))
    doc.execute(InsertBlankPage(0))
    doc.execute(RotatePages([1, 2], 90))
    doc.execute(MovePages([0, 3], 1))
    while doc.undo():
        pass
    assert labels(doc) == ["1", "2", "3", "4", "5"]
    assert doc.page_ids == original_ids
    assert [p.rotation for p in doc.pdf] == [0] * 5
    assert not doc.is_dirty


# ---- extract ----------------------------------------------------------------------


def test_extract(doc, tmp_path):
    out = extract_pages(doc, [4, 0, 1, 3], tmp_path / "ex.pdf")
    assert page_labels(out) == ["Page 1", "Page 2", "Page 4", "Page 5"]
    assert doc.page_count == 5 and not doc.is_dirty


def test_extract_includes_unsaved_edits(doc, tmp_path):
    doc.execute(RotatePages([0], 90))
    out = extract_pages(doc, [0], tmp_path / "ex.pdf")
    assert pymupdf.open(out)[0].rotation == 90


def test_index_of(doc):
    pid = doc.page_ids[3]
    doc.execute(MovePages([3], 0))
    assert doc.index_of(pid) == 0
    doc.execute(DeletePages([0]))
    with pytest.raises(ValueError):
        doc.index_of(pid)
