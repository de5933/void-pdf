"""UI wiring for page management, merge and split (dialogs are monkeypatched)."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from pdfeditor.ui.dialogs import InsertPagesDialog, MergeDialog, SplitDialog
from tests.helpers import make_pdf, page_labels


def labels(tab):
    return [x.replace("Page ", "") for x in page_labels(tab.doc.pdf)]


@pytest.fixture
def tab(window, pdf5):
    return window.open_path(pdf5)


def test_drag_reorder_signal(window, tab, qtbot):
    tab.thumbnails.pages_dropped.emit([0, 1], 5)
    assert labels(tab) == ["3", "4", "5", "1", "2"]
    assert tab.thumbnails.selected_pages() == [3, 4]
    window.undo()
    assert labels(tab) == ["1", "2", "3", "4", "5"]


def test_rotate_selected(window, tab):
    tab.thumbnails.select_pages([1, 3])
    window.act_rotate_right.trigger()
    assert [p.rotation for p in tab.doc.pdf] == [0, 90, 0, 90, 0]
    window.act_rotate_left.trigger()
    window.act_rotate_left.trigger()
    assert [p.rotation for p in tab.doc.pdf] == [0, 270, 0, 270, 0]
    assert tab.thumbnails.selected_pages() == [1, 3]  # selection survives content changes


def test_rotate_current_page_when_nothing_selected(window, tab):
    tab.thumbnails.clearSelection()
    tab.view.scroll_to_page(2)
    tab.thumbnails.clearSelection()
    window.act_rotate_right.trigger()
    assert tab.doc.pdf[2].rotation == 90


def test_delete_key_in_sidebar(window, tab, qtbot):
    tab.thumbnails.select_pages([0, 2])
    tab.thumbnails.setFocus()
    qtbot.waitUntil(tab.thumbnails.hasFocus)
    window.act_delete.trigger()
    assert labels(tab) == ["2", "4", "5"]
    assert window.tabs.tabText(0).startswith("●")


def test_delete_key_in_view_does_not_delete_pages(window, tab, qtbot):
    tab.view.setFocus()
    window.act_delete.trigger()
    assert tab.doc.page_count == 5


def test_cannot_delete_all(window, tab, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    tab.thumbnails.selectAll()
    window.delete_pages()
    assert warned and tab.doc.page_count == 5


def test_insert_blank_after_selection(window, tab):
    tab.thumbnails.select_pages([1])
    window.act_insert_blank.trigger()
    assert labels(tab) == ["1", "2", "", "3", "4", "5"]
    assert tab.thumbnails.selected_pages() == [2]


def test_insert_from_file(window, tab, tmp_path, monkeypatch):
    other = make_pdf(tmp_path / "other.pdf", 4, label="Other")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(other), ""))

    def fake_exec(dlg):
        dlg.range_edit.setText("2-3")
        dlg.where.setCurrentIndex(2)  # at the beginning
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(InsertPagesDialog, "exec", fake_exec)
    window.insert_from_file()
    assert page_labels(tab.doc.pdf)[:3] == ["Other 2", "Other 3", "Page 1"]
    assert tab.thumbnails.selected_pages() == [0, 1]


def test_drop_files_on_sidebar(window, tab, tmp_path):
    a = make_pdf(tmp_path / "a.pdf", 2, label="A")
    b = make_pdf(tmp_path / "b.pdf", 1, label="B")
    tab.thumbnails.files_dropped.emit([str(a), str(b)], 1)
    assert page_labels(tab.doc.pdf)[:5] == ["Page 1", "A 1", "A 2", "B 1", "Page 2"]
    window.undo()  # one undo step for the whole drop
    assert tab.doc.page_count == 5


def test_extract_opens_result(window, tab, tmp_path, monkeypatch):
    out = tmp_path / "extracted.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    tab.thumbnails.select_pages([1, 4])
    window.extract_selected()
    assert page_labels(out) == ["Page 2", "Page 5"]
    assert window.tabs.count() == 2
    assert window.current_tab().doc.path == out.resolve()


def test_merge(window, tmp_path, monkeypatch):
    a = make_pdf(tmp_path / "a.pdf", 2, label="A")
    b = make_pdf(tmp_path / "b.pdf", 3, label="B")

    def fake_exec(dlg):
        dlg.list.clear()
        dlg.add_path(str(b))
        dlg.add_path(str(a))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MergeDialog, "exec", fake_exec)
    window.merge_dialog()
    tab = window.current_tab()
    assert page_labels(tab.doc.pdf) == ["B 1", "B 2", "B 3", "A 1", "A 2"]
    assert tab.doc.is_dirty and tab.doc.path is None
    assert window.tabs.tabText(window.tabs.currentIndex()) == "● Merged.pdf"

    out = tmp_path / "merged_out.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    assert window.save()
    assert page_labels(out)[0] == "B 1"
    assert not tab.doc.is_dirty


def test_merge_dialog_reorder(qtbot, tmp_path):
    dlg = MergeDialog(initial=["/x/a.pdf", "/x/b.pdf", "/x/c.pdf"])
    qtbot.addWidget(dlg)
    dlg.list.item(2).setSelected(True)
    dlg._move(-1)
    assert [Path(p).name for p in dlg.paths()] == ["a.pdf", "c.pdf", "b.pdf"]
    assert dlg.merge_btn.isEnabled()
    dlg.list.selectAll()
    dlg._remove()
    assert not dlg.merge_btn.isEnabled()


def test_split(window, tab, tmp_path, monkeypatch):
    out_dir = tmp_path / "parts"

    def fake_exec(dlg):
        dlg.ranges.setText("1-2, 3-5")
        dlg.out_dir.setText(str(out_dir))
        assert dlg.split_btn.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SplitDialog, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    window.split_dialog()
    assert sorted(p.name for p in out_dir.iterdir()) == ["five_p1-2.pdf", "five_p3-5.pdf"]
    assert page_labels(out_dir / "five_p3-5.pdf") == ["Page 3", "Page 4", "Page 5"]


def test_split_dialog_validation(qtbot):
    dlg = SplitDialog(10, "doc", "/tmp")
    qtbot.addWidget(dlg)
    dlg.ranges.setText("5-3")
    assert not dlg.split_btn.isEnabled() and "backwards" in dlg.preview.text()
    dlg.by_n.setChecked(True)
    dlg.n.setValue(3)
    assert dlg.split_btn.isEnabled() and "4 files" in dlg.preview.text()
    dlg.by_page.setChecked(True)
    assert "10 files" in dlg.preview.text()


def test_page_ops_relayout_view(window, tab, qtbot):
    window.act_rotate_right.trigger()  # current page 0 becomes landscape
    assert tab.view._items[0].size == (792, 612)
    tab.thumbnails.select_pages([4])
    window.delete_pages()
    assert len(tab.view._items) == 4
    assert tab.thumbnails.model().rowCount() == 4
