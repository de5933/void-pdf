"""Importing images (as pages, or placed on a page) and the Bookmarks sidebar tab."""

import pymupdf
import pytest
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from pdfeditor.core.annotations import list_annotations
from tests.test_image_files import red_blue
from tests.test_signatures_export import SIG
from tests.ui.test_annotations_ui import click


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "receipt.jpg"
    path.write_bytes(red_blue(800, 400, dpi=200).tobytes("jpeg"))
    return path


@pytest.fixture
def tab(window, pdf5):
    t = window.open_path(pdf5)
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


# ---- image files as pages -------------------------------------------------------


def test_open_image_file(window, photo):
    tab = window.open_path(photo)
    assert tab.doc.page_count == 1 and tab.doc.is_dirty
    assert tab.doc.display_name == "receipt.pdf" and tab.doc.path is None
    assert (tab.doc.pdf[0].rect.width, tab.doc.pdf[0].rect.height) == (288, 144)  # 800 px at 200 dpi
    assert "Converted receipt.jpg" in window.statusBar().currentMessage()
    assert window.open_path(photo) is tab  # already open: switches to it


def test_unreadable_image_file(window, tmp_path, monkeypatch):
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"nope")
    shown = []
    monkeypatch.setattr("pdfeditor.ui.main_window.QMessageBox.warning", lambda *a: shown.append(a[2]))
    assert window.open_path(bad) is None
    assert "broken.png" in shown[0]


def test_drop_image_onto_sidebar_inserts_page(window, tab, photo):
    window.insert_files(tab, [str(photo)], 2)
    assert tab.doc.page_count == 6
    assert tab.doc.pdf[2].get_images()
    tab.doc.undo()
    assert tab.doc.page_count == 5


def test_merge_with_images(window, pdf5, photo, monkeypatch):
    from pdfeditor.ui import main_window as mw

    class FakeMerge:
        DialogCode = mw.MergeDialog.DialogCode

        def __init__(self, *a, **k):
            self.bookmarks = type("B", (), {"isChecked": lambda self: True})()

        def exec(self):
            return self.DialogCode.Accepted

        def paths(self):
            return [str(pdf5), str(photo)]

    monkeypatch.setattr(mw, "MergeDialog", FakeMerge)
    window.merge_dialog()
    merged = window.current_tab().doc
    assert merged.page_count == 6
    assert [e[1] for e in merged.pdf.get_toc()] == ["five", "receipt"]


# ---- pictures placed on a page --------------------------------------------------


def test_insert_image_on_page(window, tab, photo, monkeypatch):
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(photo), ""))
    window.act_insert_image.trigger()
    assert window.tools.tool == "place" and window.tools.place_kind == "image"
    click(tab, 0, 300, 400)
    (a,) = list_annotations(tab.doc, 0)
    assert a.is_image and a.keep_aspect
    w, h = a.rect[2] - a.rect[0], a.rect[3] - a.rect[1]
    assert w == pytest.approx(288, abs=1) and w / h == pytest.approx(2, abs=0.02)  # its own size
    assert tab.doc.history.undo_label == "Image"
    assert window.tools.tool == "select" and tab.view.controller.selected[1].nm == a.nm


def test_big_image_placed_at_half_page_width(window, tab, tmp_path, monkeypatch):
    big = tmp_path / "big.png"
    big.write_bytes(red_blue(3000, 1500, dpi=72).tobytes("png"))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(big), ""))
    window.insert_image_dialog()
    click(tab, 0, 300, 400)
    (a,) = list_annotations(tab.doc, 0)
    assert a.rect[2] - a.rect[0] == pytest.approx(306, abs=1)  # half of 612


def test_paste_image(window, tab):
    QGuiApplication.clipboard().setImage(QImage.fromData(SIG))
    window.act_paste_image.trigger()
    assert window.tools.tool == "place"
    click(tab, 0, 300, 400)
    (a,) = list_annotations(tab.doc, 0)
    assert a.is_image


def test_paste_without_image(window, tab):
    QGuiApplication.clipboard().setText("just text")
    window.paste_image()
    assert window.tools.tool == "select"
    assert "no picture" in window.statusBar().currentMessage()


# ---- sidebar and bookmarks ------------------------------------------------------


@pytest.fixture
def booked(tmp_path, window):
    from tests.helpers import make_pdf

    path = make_pdf(tmp_path / "book.pdf", 5)
    with pymupdf.open(path) as pdf:
        pdf.set_toc([[1, "Chapter 1", 1], [2, "Section 1.1", 2, {"kind": pymupdf.LINK_GOTO, "page": 1,
                                                                   "to": pymupdf.Point(0, 400)}],
                     [1, "Chapter 2", 4]])
        pdf.saveIncr()
    t = window.open_path(path)
    t.view.set_zoom(1.0)
    return t


def titles(tab):
    return [i.text(0) for i in tab.bookmarks._all_items()]


def test_sidebar_tabs(window, tab):
    assert [tab.sidebar.tabText(i) for i in range(tab.sidebar.count())] == ["Pages", "Bookmarks"]
    assert tab.sidebar.currentWidget() is tab.thumbnails
    window.act_thumbs.trigger()  # F4 hides the whole sidebar
    assert not tab.sidebar.isVisible()
    window.act_thumbs.trigger()
    assert tab.sidebar.isVisible()
    assert tab.bookmarks.empty.isVisibleTo(tab.bookmarks) and not tab.bookmarks.tree.isVisibleTo(tab.bookmarks)


def test_bookmarks_listed_and_navigate(booked):
    assert titles(booked) == ["Chapter 1", "Section 1.1", "Chapter 2"]
    tree = booked.bookmarks.tree
    item = tree.topLevelItem(1)
    assert item.text(1) == "4"
    booked.bookmarks._go(item)
    assert booked.view.current_page == 3
    booked.bookmarks._go(tree.topLevelItem(0).child(0))
    page, y = booked.view.top_location()
    assert page == 1 and y == pytest.approx(400, abs=8)


def test_add_bookmark_with_ctrl_b(window, booked):
    booked.view.scroll_to_point(2, 100)
    window.act_add_bookmark.trigger()
    assert booked.sidebar.currentWidget() is booked.bookmarks
    # Inserted after Chapter 1 (page order), and opened for typing its name.
    assert titles(booked) == ["Chapter 1", "Section 1.1", "Page 3", "Chapter 2"]
    tree = booked.bookmarks.tree
    assert tree.currentItem().text(0) == "Page 3" and tree.state() == tree.State.EditingState
    tree.currentItem().setText(0, "Summary")  # what finishing the edit does
    assert titles(booked) == ["Chapter 1", "Section 1.1", "Summary", "Chapter 2"]
    assert booked.doc.history.undo_label == "Rename Bookmark"
    booked.doc.undo()
    booked.doc.undo()
    assert titles(booked) == ["Chapter 1", "Section 1.1", "Chapter 2"]


def test_add_after_selection_and_as_child(booked):
    panel = booked.bookmarks
    panel.tree.setCurrentItem(panel.tree.topLevelItem(1))  # Chapter 2
    panel.add_bookmark()
    assert booked.doc.pdf.get_toc()[-1][:2] == [1, "Page 1"]
    panel.tree.setCurrentItem(panel.tree.topLevelItem(1))
    panel.add_bookmark(child=True)
    assert [e[:2] for e in booked.doc.pdf.get_toc()][2:4] == [[1, "Chapter 2"], [2, "Page 1"]]


def test_delete_bookmarks_with_del_key(window, booked):
    panel = booked.bookmarks
    panel.tree.setFocus()
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))  # Chapter 1, with its section
    window.act_delete.trigger()
    assert titles(booked) == ["Chapter 2"]
    assert booked.doc.page_count == 5  # pages untouched
    booked.doc.undo()
    assert titles(booked) == ["Chapter 1", "Section 1.1", "Chapter 2"]


def test_drag_reorder_commits(booked):
    tree = booked.bookmarks.tree
    item = tree.takeTopLevelItem(1)  # what an internal drag-move does
    tree.insertTopLevelItem(0, item)
    tree.moved.emit()
    assert [e[1] for e in booked.doc.pdf.get_toc()] == ["Chapter 2", "Chapter 1", "Section 1.1"]
    assert booked.doc.history.undo_label == "Move Bookmark"


def test_retarget_and_empty_rename_ignored(booked):
    panel = booked.bookmarks
    panel.tree.setCurrentItem(panel.tree.topLevelItem(1))
    booked.view.scroll_to_point(4, 0)
    panel.retarget_selected()
    assert booked.doc.pdf.get_toc()[-1] == [1, "Chapter 2", 5]
    n = len(booked.doc.history._commands)
    panel.tree.topLevelItem(1).setText(0, "  ")
    assert panel.tree.topLevelItem(1).text(0) == "Chapter 2" and len(booked.doc.history._commands) == n


def test_bookmarks_saved(window, booked, tmp_path, monkeypatch):
    booked.bookmarks.tree.setCurrentItem(booked.bookmarks.tree.topLevelItem(1))
    booked.bookmarks.add_bookmark()
    out = tmp_path / "saved.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    assert window.save_as()
    with pymupdf.open(out) as pdf:
        assert [e[1] for e in pdf.get_toc()] == ["Chapter 1", "Section 1.1", "Chapter 2", "Page 1"]


def test_use_outlines_opens_bookmarks_tab(window, tmp_path):
    from tests.helpers import make_pdf

    path = make_pdf(tmp_path / "outlined.pdf", 2)
    with pymupdf.open(path) as pdf:
        pdf.set_toc([[1, "One", 1]])
        pdf.xref_set_key(pdf.pdf_catalog(), "PageMode", "/UseOutlines")
        pdf.saveIncr()
    tab = window.open_path(path)
    assert tab.sidebar.currentWidget() is tab.bookmarks
    QTest.qWait(10)
