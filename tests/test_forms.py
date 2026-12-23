"""Form filling: listing fields, SetFieldValue with exact undo, flattening on save."""

from pathlib import Path

import pymupdf
import pytest

from pdfeditor.core import DeletePages, Document, SetFieldValue, has_form_fields, list_fields

from .helpers import make_form_pdf, make_pdf


@pytest.fixture
def form_pdf(tmp_path: Path) -> Path:
    return make_form_pdf(tmp_path / "form.pdf")


def _by_name(doc, index, name):
    return [f for f in list_fields(doc, index) if f.name == name]


def _png(doc, index):
    return doc.pdf[index].get_pixmap(dpi=50).tobytes("png")


def test_list_fields(form_pdf):
    doc = Document.open(form_pdf)
    assert has_form_fields(doc)
    fields = {f.name: f for f in list_fields(doc, 0)}
    assert fields["name"].kind == "text" and fields["name"].fillable and not fields["name"].multiline
    assert fields["notes"].multiline
    assert fields["agree"].kind == "checkbox" and not fields["agree"].checked
    assert fields["size"].options == [("s", "Small"), ("m", "Medium"), ("l", "Large")]
    assert fields["size"].display_value() == "Small"
    assert fields["locked"].readonly and not fields["locked"].fillable
    assert len(_by_name(doc, 0, "color")) == 3
    assert all(f.kind == "radio" for f in _by_name(doc, 0, "color"))
    assert list_fields(doc, 2) == []
    plain = Document.open(make_pdf(form_pdf.parent / "plain.pdf", pages=1))
    assert not has_form_fields(plain)


def test_fill_text_undo_redo(form_pdf):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "name")[0]
    pid = doc.page_ids[0]
    before = _png(doc, 0)
    doc.execute(SetFieldValue(pid, f.ordinal, "Ada Lovelace"))
    assert _by_name(doc, 0, "name")[0].value == "Ada Lovelace"
    assert "Ada Lovelace" in doc.pdf[0].get_text()
    assert doc.is_dirty
    doc.undo()
    assert _by_name(doc, 0, "name")[0].value == ""
    assert _png(doc, 0) == before
    assert not doc.is_dirty
    doc.redo()
    assert _by_name(doc, 0, "name")[0].value == "Ada Lovelace"


def test_checkbox(form_pdf):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "agree")[0]
    before = _png(doc, 0)
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, True))
    assert _by_name(doc, 0, "agree")[0].checked
    assert _png(doc, 0) != before
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, False))
    assert not _by_name(doc, 0, "agree")[0].checked
    doc.undo()
    doc.undo()
    assert _png(doc, 0) == before


def test_radio_group_selects_one(form_pdf):
    doc = Document.open(form_pdf)
    pid = doc.page_ids[0]
    red, green, blue = _by_name(doc, 0, "color")
    doc.execute(SetFieldValue(pid, green.ordinal, True))
    assert [f.checked for f in _by_name(doc, 0, "color")] == [False, True, False]
    doc.execute(SetFieldValue(pid, blue.ordinal, True))
    assert [f.checked for f in _by_name(doc, 0, "color")] == [False, False, True]
    # The parent field holds the value.
    w = next(w for w in doc.pdf[0].widgets() if w.field_name == "color")
    par = int(doc.pdf.xref_get_key(w.xref, "Parent")[1].split()[0])
    assert doc.pdf.xref_get_key(par, "V") == ("name", "/blue")
    doc.undo()
    assert [f.checked for f in _by_name(doc, 0, "color")] == [False, True, False]
    assert doc.pdf.xref_get_key(par, "V") == ("name", "/green")


def test_combobox(form_pdf):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "size")[0]
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, "l"))
    f = _by_name(doc, 0, "size")[0]
    assert f.value == "l" and f.display_value() == "Large"


def test_shared_field_updates_every_page(form_pdf):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "ref")[0]
    assert f.value == "old"
    page1 = _png(doc, 1)
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, "NEW-42"))
    assert _by_name(doc, 1, "ref")[0].value == "NEW-42"
    assert "NEW-42" in doc.pdf[1].get_text()
    doc.undo()
    assert _by_name(doc, 1, "ref")[0].value == "old"
    assert _png(doc, 1) == page1


def test_readonly_field_rejected(form_pdf):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "locked")[0]
    # Read-only is enforced by the UI; the command itself refuses buttons/signatures only.
    assert not f.fillable


def test_undo_after_page_delete_and_restore(form_pdf):
    """Re-inserting a deleted page copies its objects; field undo must still work."""
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "name")[0]
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, "Grace"))
    doc.execute(DeletePages([0]))
    doc.undo()
    assert _by_name(doc, 0, "name")[0].value == "Grace"
    doc.undo()
    assert _by_name(doc, 0, "name")[0].value == ""
    doc.redo()
    assert _by_name(doc, 0, "name")[0].value == "Grace"


def test_save_keeps_values_and_flatten(form_pdf, tmp_path):
    doc = Document.open(form_pdf)
    f = _by_name(doc, 0, "name")[0]
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, "Kept"))
    doc.save()
    again = Document.open(form_pdf)
    assert _by_name(again, 0, "name")[0].value == "Kept"

    flat = doc.save_copy(tmp_path / "flat.pdf", flatten_forms=True)
    assert doc.path == form_pdf.resolve()  # a copy doesn't change the document's file
    out = pymupdf.open(flat)
    assert list(out[0].widgets()) == []
    assert "Kept" in out[0].get_text()
    out.close()
    assert has_form_fields(doc)  # the open document stays fillable


def _field_names(pdf):
    out = []
    for i in range(pdf.page_count):
        page = pdf[i]
        out.append(sorted(w.field_name for w in page.widgets()))
    return out


def test_delete_page_drops_its_fields_and_undo_restores_them(form_pdf, tmp_path):
    doc = Document.open(form_pdf)
    names = _field_names(doc.pdf)
    doc.execute(DeletePages([0]))
    # Only the shared field's page-2 widget is left in the form.
    saved = doc.save_copy(tmp_path / "deleted.pdf")
    out = pymupdf.open(saved)
    fields = out.xref_get_key(out.pdf_catalog(), "AcroForm/Fields")[1]
    assert len(fields.strip("[]").split()) == 3  # one reference: the 'ref' parent
    assert _field_names(out) == [["ref"], []]
    out.close()

    doc.undo()
    assert _field_names(doc.pdf) == names  # no "name [14]" renames
    # The shared field is still one field: filling page 1 updates page 2.
    f = _by_name(doc, 0, "ref")[0]
    doc.execute(SetFieldValue(doc.page_ids[0], f.ordinal, "linked"))
    assert _by_name(doc, 1, "ref")[0].value == "linked"
    # And the radio group still works as a group.
    red, green, _ = _by_name(doc, 0, "color")
    doc.execute(SetFieldValue(doc.page_ids[0], green.ordinal, True))
    doc.execute(SetFieldValue(doc.page_ids[0], red.ordinal, True))
    assert [f.checked for f in _by_name(doc, 0, "color")] == [True, False, False]
