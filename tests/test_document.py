import pymupdf
import pytest

from pdfeditor.core import Document, DocumentError, Event, PasswordRequired
from tests.helpers import SetRotation, page_labels


def test_open_and_query(pdf5):
    doc = Document.open(pdf5)
    assert doc.page_count == 5
    assert doc.page_size(0) == (612, 792)
    assert doc.display_name == "five.pdf"
    assert not doc.is_dirty


def test_open_does_not_hold_file(pdf5, tmp_path):
    doc = Document.open(pdf5)
    # On Windows this fails if a handle is held open.
    pdf5.rename(tmp_path / "moved.pdf")
    assert doc.page_count == 5


def test_open_garbage_raises(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf at all")
    with pytest.raises(DocumentError):
        Document.open(bad)


def test_password(tmp_path):
    path = tmp_path / "locked.pdf"
    d = pymupdf.open()
    d.new_page().insert_text((72, 72), "secret")
    d.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="owner")
    with pytest.raises(PasswordRequired):
        Document.open(path)
    with pytest.raises(PasswordRequired):
        Document.open(path, password="wrong")
    assert Document.open(path, password="pw").page_count == 1


def test_render(pdf5):
    doc = Document.open(pdf5)
    img = doc.render(0, 0.5)
    assert (img.width, img.height) == (306, 396)
    assert len(img.samples) == img.stride * img.height
    clip = doc.render(0, 2.0, clip=(0, 0, 100, 50))
    assert (clip.width, clip.height) == (200, 100)


def test_render_clip_on_rotated_page(pdf5):
    doc = Document.open(pdf5)
    doc.execute(SetRotation(0, 90))
    assert doc.page_size(0) == (792, 612)
    # Displayed-coords clip of the full page should match the full render.
    full = doc.render(0, 1.0)
    clipped = doc.render(0, 1.0, clip=(0, 0, 792, 612))
    assert (full.width, full.height) == (clipped.width, clipped.height) == (792, 612)


def test_search(pdf5):
    doc = Document.open(pdf5)
    hits = doc.search_page(2, "Page 3")
    assert len(hits) == 1
    x0, y0, x1, y1 = hits[0]
    assert 60 < x0 < x1 and y0 < 80
    assert doc.search_page(2, "Page 4") == []
    results = dict(doc.iter_search("fox", start=3))
    assert sorted(results) == [0, 1, 2, 3, 4]
    assert all(len(h) == 1 for h in results.values())


def test_search_rotated_coords(pdf5):
    doc = Document.open(pdf5)
    (before,) = doc.search_page(0, "Page 1")
    doc.execute(SetRotation(0, 90))
    (after,) = doc.search_page(0, "Page 1")
    w = doc.page_size(0)[0]
    # 90deg clockwise: unrotated (x, y) maps to (W - y, x)
    assert after[0] == pytest.approx(w - before[3], abs=0.5)
    assert after[1] == pytest.approx(before[0], abs=0.5)


def test_undo_redo_and_dirty(pdf5):
    doc = Document.open(pdf5)
    events = []
    doc.add_listener(lambda e, d: events.append(e))
    key0 = doc.page_key(1)

    doc.execute(SetRotation(1, 180))
    assert doc.pdf[1].rotation == 180
    assert doc.is_dirty
    assert doc.page_key(1) != key0
    assert doc.history.undo_label == "Rotate"

    assert doc.undo()
    assert doc.pdf[1].rotation == 0
    assert not doc.is_dirty
    assert not doc.undo()

    assert doc.redo()
    assert doc.pdf[1].rotation == 180
    assert Event.CONTENT in events and Event.HISTORY in events


def test_new_command_after_undo_makes_clean_unreachable(pdf5, tmp_path):
    doc = Document.open(pdf5)
    doc.execute(SetRotation(0, 90))
    doc.save()
    doc.undo()
    assert doc.is_dirty
    doc.execute(SetRotation(0, 270))
    doc.undo()
    assert doc.is_dirty  # rotation is 90 on disk but 0 here


def test_save_round_trip(pdf5, tmp_path):
    doc = Document.open(pdf5)
    doc.execute(SetRotation(0, 90))
    saved = []
    doc.add_listener(lambda e, d: saved.append(d) if e is Event.SAVED else None)
    doc.save()
    assert not doc.is_dirty
    assert saved == [pdf5.resolve()]
    assert pymupdf.open(pdf5)[0].rotation == 90
    assert page_labels(pdf5) == [f"Page {i}" for i in range(1, 6)]
    # No temp files left behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["five.pdf"]


def test_save_as_does_not_touch_original(pdf5, tmp_path):
    original = pdf5.read_bytes()
    doc = Document.open(pdf5)
    doc.execute(SetRotation(0, 90))
    out = doc.save(tmp_path / "copy.pdf")
    assert pdf5.read_bytes() == original
    assert doc.path == out
    assert pymupdf.open(out)[0].rotation == 90


def test_save_failure_leaves_original(pdf5, tmp_path, monkeypatch):
    original = pdf5.read_bytes()
    doc = Document.open(pdf5)
    doc.execute(SetRotation(0, 90))

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(doc.pdf, "tobytes", boom)
    with pytest.raises(RuntimeError):
        doc.save()
    assert pdf5.read_bytes() == original
    assert doc.is_dirty
    assert sorted(p.name for p in tmp_path.iterdir()) == ["five.pdf"]


def test_save_new_document_requires_path(tmp_path):
    doc = Document.new()
    doc.pdf.new_page()
    with pytest.raises(DocumentError):
        doc.save()
    doc.save(tmp_path / "new.pdf")
    assert pymupdf.open(tmp_path / "new.pdf").page_count == 1


def test_macro_command_undoes_as_one_and_rolls_back(pdf5):
    from pdfeditor.core import MacroCommand

    doc = Document.open(pdf5)
    doc.execute(MacroCommand("Both", [SetRotation(0, 90), SetRotation(1, 180)]))
    assert [doc.pdf[0].rotation, doc.pdf[1].rotation] == [90, 180]
    doc.undo()
    assert [doc.pdf[0].rotation, doc.pdf[1].rotation] == [0, 0]
    doc.redo()
    assert doc.history.undo_label == "Both"

    with pytest.raises(IndexError):
        doc.execute(MacroCommand("Bad", [SetRotation(2, 90), SetRotation(99, 90)]))
    assert doc.pdf[2].rotation == 0  # first part rolled back
    assert doc.history.undo_label == "Both"


def test_save_does_not_renumber_live_objects(pdf5, tmp_path):
    """Undo history holds xrefs; saving must not garbage-collect the live document."""
    doc = Document.open(pdf5)
    page = doc.pdf[0]
    a = page.add_rect_annot((100, 100, 200, 200))
    xref, page_xref = a.xref, page.xref
    # Detach the annotation (as a delete command would); its object must survive saves.
    doc.pdf.xref_set_key(page_xref, "Annots", "[]")
    doc.save(tmp_path / "out.pdf")
    assert "/Square" in doc.pdf.xref_object(xref)
    with pymupdf.open(tmp_path / "out.pdf") as out:
        assert list(out[0].annots()) == []  # detached object is not written
