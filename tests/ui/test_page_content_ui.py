"""Page labels, stamps, redaction and the Edit Content tool, driven through the window."""

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox, QPlainTextEdit

from pdfeditor.core.annotations import list_annotations
from pdfeditor.core.content_edit import image_uses, text_blocks
from pdfeditor.core.page_labels import LabelRange
from pdfeditor.core.stamps import page_stamps
from pdfeditor.ui import page_dialogs

from .test_annotations_ui import click, drag

PARA = "A paragraph of original text that we will edit in place with the Edit Content tool."


@pytest.fixture
def tab(window, tmp_path):
    pdf = pymupdf.open()
    for i in range(3):
        page = pdf.new_page()
        page.insert_textbox(pymupdf.Rect(72, 72, 400, 140), PARA, fontname="helv", fontsize=12)
        page.insert_text((72, 200), "Account 12345 belongs to Alice", fontsize=12)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), False)
        pix.clear_with(90)
        page.insert_image(pymupdf.Rect(300, 400, 500, 500), pixmap=pix)
        del page
    path = tmp_path / "content.pdf"
    pdf.save(path)
    t = window.open_path(path)
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


def accept_with(monkeypatch, cls, configure=None):
    """Make cls.exec() accept straight away (after optional configure(dialog))."""
    def fake_exec(self):
        if configure:
            configure(self)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(cls, "exec", fake_exec)


# ---- page labels --------------------------------------------------------------------


def test_page_labels_in_toolbar_and_sidebar(window, tab, monkeypatch):
    def configure(dlg):
        dlg.table.setRowCount(0)
        dlg._add_row(LabelRange(0, "r"))
        dlg._add_row(LabelRange(1, "D", "P-", 1))
    accept_with(monkeypatch, page_dialogs.PageLabelsDialog, configure)
    window.page_labels_dialog()
    assert [tab.doc.page_label(i) for i in range(3)] == ["i", "P-1", "P-2"]
    model = tab.thumbnails.model()
    assert model.data(model.index(1)) == "P-1"
    assert window.page_edit.text() == "i" and "1 of 3" in window.page_count_label.text()
    window.page_edit.setText("p-2")
    window._goto_page_from_edit()
    assert tab.view.current_page == 2
    window.undo()
    assert model.data(model.index(1)) == "2"


def test_labels_dialog_validation(window, tab):
    dlg = page_dialogs.PageLabelsDialog([], 3, 0, window)
    dlg._add_row(LabelRange(1, "r"))
    dlg._accept()
    assert dlg.result() != QDialog.DialogCode.Accepted and "page 1" in dlg.error.text()


# ---- stamps -------------------------------------------------------------------------


def test_watermark_and_remove(window, tab, monkeypatch):
    accept_with(monkeypatch, page_dialogs.WatermarkDialog, lambda d: d.text.setText("SECRET"))
    window.watermark_dialog()
    assert all(page_stamps(tab.doc, i) == ["Watermark"] for i in range(3))
    accept_with(monkeypatch, page_dialogs.RemoveStampsDialog)
    window.remove_stamps_dialog()
    assert all(page_stamps(tab.doc, i) == [] for i in range(3))


def test_bates_dialog(window, tab, monkeypatch):
    def configure(dlg):
        dlg.prefix.setText("CASE-")
        dlg.digits.setValue(4)
        dlg.scope.rb_all.setChecked(True)
    accept_with(monkeypatch, page_dialogs.HeaderFooterDialog, configure)
    window.header_footer_dialog(bates=True)
    assert [bool(tab.doc.pdf[i].search_for(f"CASE-{i + 1:04d}")) for i in range(3)] == [True] * 3
    assert tab.doc.history.undo_label == "Add Bates Numbering".replace("Numbering", "Numbers")


def test_header_dialog_fields(window, tab):
    dlg = page_dialogs.HeaderFooterDialog(3, 0, [], parent=window)
    assert dlg.boxes["bc"].text() == "Page {page} of {pages}"
    dlg.boxes["tl"].setFocus()
    dlg._last_box = dlg.boxes["tl"]
    dlg._insert("{date}")
    spec = dlg.spec()
    assert spec.texts == {"tl": "{date}", "bc": "Page {page} of {pages}"}
    dlg.boxes["tl"].setText("")
    dlg.boxes["bc"].setText("")
    assert dlg.problem() == "Enter text in at least one box."


# ---- redaction ----------------------------------------------------------------------


def test_redact_area_and_text_then_apply(window, tab, monkeypatch):
    window.tool_actions["redact"].trigger()
    drag(tab, 0, [(290, 390), (400, 450)])  # an area: over part of the picture
    drag(tab, 0, [(118, 196), (152, 196)])  # text: "12345"
    marks = [a for a in list_annotations(tab.doc, 0) if a.subtype == "Redact"]
    assert len(marks) == 2
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Apply)
    window.apply_redactions()
    text = tab.doc.pdf[0].get_text()
    assert "12345" not in text and "Alice" in text
    assert list_annotations(tab.doc, 0) == []
    window.undo()
    assert len(list_annotations(tab.doc, 0)) == 2


def test_mark_text_for_redaction_everywhere(window, tab, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("alice", True))
    window.mark_text_for_redaction()
    assert all(len(list_annotations(tab.doc, i)) == 1 for i in range(3))
    assert "Marked 3 occurrence(s) on 3 page(s)" in window.statusBar().currentMessage()


def test_apply_without_marks_explains(window, tab, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    window.apply_redactions()
    assert shown and "no redaction marks" in shown[0]


# ---- Edit Content -------------------------------------------------------------------


def test_edit_text_in_place(window, tab, qtbot):
    window.tool_actions["edit"].trigger()
    click(tab, 0, 100, 80)
    ed = tab.view.controller.content._proxy.widget()
    assert isinstance(ed, QPlainTextEdit) and ed.toPlainText() == PARA
    qtbot.waitUntil(ed.hasFocus)
    ed.selectAll()
    QTest.keyClicks(ed, "Brand new words")
    QTest.keyClick(ed, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert tab.view.controller.content.editing is None
    assert any(b.text == "Brand new words" for b in text_blocks(tab.doc, 0))
    assert PARA not in tab.doc.pdf[0].get_text().replace("\n", " ")
    window.undo()
    assert text_blocks(tab.doc, 0)[0].text == PARA


def test_edit_text_escape_cancels(window, tab, qtbot):
    window.tool_actions["edit"].trigger()
    click(tab, 0, 100, 80)
    ed = tab.view.controller.content._proxy.widget()
    qtbot.waitUntil(ed.hasFocus)
    QTest.keyClicks(ed, " more")
    QTest.keyClick(ed, Qt.Key.Key_Escape)
    assert not tab.doc.is_dirty


def test_move_and_delete_picture(window, tab):
    window.tool_actions["edit"].trigger()
    drag(tab, 0, [(400, 450), (420, 460), (450, 500)])  # move by (50, 50)
    (use,) = image_uses(tab.doc, 0)
    assert [round(v) for v in use.rect] == [350, 450, 550, 550]
    assert tab.doc.history.undo_label == "Move Picture"
    click(tab, 0, 450, 500)
    assert tab.view.controller.content.image_sel is not None
    window.delete_selection()
    assert image_uses(tab.doc, 0) == []
    assert len(image_uses(tab.doc, 1)) == 1


def test_resize_picture_keeps_shape(window, tab):
    window.tool_actions["edit"].trigger()
    click(tab, 0, 400, 450)  # select
    drag(tab, 0, [(500, 500), (520, 510), (560, 520)])  # bottom-right handle (A4 is 595 pt wide)
    (use,) = image_uses(tab.doc, 0)
    x0, y0, x1, y1 = use.rect
    assert (x1 - x0) / (y1 - y0) == pytest.approx(2, rel=0.02)
    assert x1 == pytest.approx(560, abs=2)


def test_picture_context_menu_replace(window, tab, monkeypatch):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pix.clear_with(10)
    monkeypatch.setattr(window, "_choose_image", lambda: pix.tobytes("png"))
    monkeypatch.setattr(window, "_exec_menu", lambda menu, pos: None)
    tab.view.context_menu_requested.emit(0, QPointF(400, 450), QPoint(0, 0))
    labels = [a.text() for a in window.context_menu.actions()]
    assert "Replace Picture…" in labels and "Move or Resize Picture" in labels
    next(a for a in window.context_menu.actions() if a.text() == "Replace Picture…").trigger()
    (use,) = image_uses(tab.doc, 0)
    assert [round(v) for v in use.rect] == [350, 400, 450, 500]  # square, centred in the old area
