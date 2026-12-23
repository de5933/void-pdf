"""Fill in form fields with simulated mouse and keyboard input."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLineEdit

from pdfeditor.core import list_fields
from pdfeditor.ui.form_filler import FormFiller

from ..helpers import make_form_pdf
from .test_annotations_ui import click, vp


@pytest.fixture
def tab(window, tmp_path):
    t = window.open_path(make_form_pdf(tmp_path / "form.pdf"))
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


def field(tab, name, page=0, k=0):
    return [f for f in list_fields(tab.doc, page) if f.name == name][k]


def click_field(tab, name, page=0, k=0):
    x0, y0, x1, y1 = field(tab, name, page, k).rect
    click(tab, page, (x0 + x1) / 2, (y0 + y1) / 2)


def editor(tab):
    proxy = tab.view.controller.forms._proxy
    return proxy.widget() if proxy else None


def test_type_into_text_field_and_undo(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    assert isinstance(ed, QLineEdit)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "Ada Lovelace")
    QTest.keyClick(ed, Qt.Key.Key_Return)
    assert editor(tab) is None
    assert field(tab, "name").value == "Ada Lovelace"
    assert tab.doc.is_dirty
    window.undo()
    assert field(tab, "name").value == ""


def test_escape_cancels(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "nope")
    QTest.keyClick(ed, Qt.Key.Key_Escape)
    assert editor(tab) is None
    assert field(tab, "name").value == ""
    assert not tab.doc.is_dirty


def test_click_elsewhere_commits(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "Grace")
    click(tab, 0, 400, 500)
    assert field(tab, "name").value == "Grace"


def test_delete_key_edits_text_not_the_document(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "abc")
    QTest.keyClick(ed, Qt.Key.Key_Home)
    QTest.keyClick(ed, Qt.Key.Key_Delete)
    assert ed.text() == "bc"
    QTest.keyClick(ed, Qt.Key.Key_Return)
    assert field(tab, "name").value == "bc"


def test_tab_moves_to_next_text_field(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "first")
    QTest.keyClick(ed, Qt.Key.Key_Tab)
    assert field(tab, "name").value == "first"
    index, f = tab.view.controller.forms.editing
    assert f.name == "notes"  # the multi-line field comes next in the page's order
    QTest.keyClicks(editor(tab), "line one")
    QTest.keyClick(editor(tab), Qt.Key.Key_Return)  # a new line in a multi-line field
    QTest.keyClicks(editor(tab), "line two")
    QTest.keyClick(editor(tab), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert field(tab, "notes").value == "line one\nline two"


def test_save_commits_open_editor(window, tab, qtbot):
    click_field(tab, "name")
    ed = editor(tab)
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, "saved")
    window.save()
    assert field(tab, "name").value == "saved"
    assert not tab.doc.is_dirty


def test_checkbox_and_radio(window, tab):
    click_field(tab, "agree")
    assert field(tab, "agree").checked
    click_field(tab, "agree")
    assert not field(tab, "agree").checked
    click_field(tab, "color", k=1)
    assert [f.checked for f in list_fields(tab.doc, 0) if f.name == "color"] == [False, True, False]
    click_field(tab, "color", k=2)
    assert [f.checked for f in list_fields(tab.doc, 0) if f.name == "color"] == [False, False, True]
    window.undo()
    assert [f.checked for f in list_fields(tab.doc, 0) if f.name == "color"] == [False, True, False]


def test_combobox_menu(window, tab, monkeypatch):
    shown = []

    def fake_exec(menu, pos, at=None):
        shown.append([a.text() for a in menu.actions()])
        return next(a for a in menu.actions() if a.text() == "Large")

    monkeypatch.setattr(FormFiller, "_exec_menu", staticmethod(fake_exec))
    click_field(tab, "size")
    assert shown == [["Small", "Medium", "Large"]]
    assert field(tab, "size").value == "l"


def test_readonly_field_not_editable(window, tab):
    click_field(tab, "locked")
    assert editor(tab) is None
    assert field(tab, "locked").value == "fixed"
    assert "read-only" in window.statusBar().currentMessage()


def test_page_delete_closes_editor(window, tab, qtbot):
    click_field(tab, "name")
    qtbot.waitUntil(lambda: editor(tab) is not None and editor(tab).hasFocus())
    window.delete_pages()  # page 1 is the current page
    assert editor(tab) is None


def test_save_flattened_copy(window, tab, tmp_path, monkeypatch):
    import pymupdf

    click_field(tab, "agree")
    out = tmp_path / "flat.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    assert window.save_flattened_copy()
    pdf = pymupdf.open(out)
    assert list(pdf[0].widgets()) == []
    pdf.close()
    assert tab.doc.is_dirty  # the copy doesn't count as saving the document
