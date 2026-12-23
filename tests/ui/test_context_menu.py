"""Right-click menu on the page: annotations, selected text, pictures, and the page itself."""

import pymupdf
import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QContextMenuEvent, QGuiApplication, QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMenu

from pdfeditor.core.annotations import AddAnnotation, AnnotSpec, list_annotations
from tests.test_image_files import red_blue, text_picture
from tests.test_signatures_export import SIG
from tests.ui.test_annotations_ui import drag, vp


@pytest.fixture
def tab(window, pdf5, monkeypatch):
    monkeypatch.setattr(window, "_exec_menu", lambda *a: None)  # don't block; tests trigger actions
    t = window.open_path(pdf5)
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


def right_click(window, tab, page, x, y) -> QMenu:
    pos = vp(tab, page, x, y)
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, tab.view.viewport().mapToGlobal(pos))
    QApplication.sendEvent(tab.view.viewport(), event)
    return window.context_menu


def labels(menu: QMenu) -> list[str]:
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def trigger(menu: QMenu, text: str) -> None:
    for act in menu.actions():
        if act.text() == text:
            assert act.isEnabled(), f"{text} is disabled"
            act.trigger()
            return
        if act.menu() is not None and text.startswith(act.text() + "/"):
            return trigger(act.menu(), text.split("/", 1)[1])
    raise AssertionError(f"no {text!r} in {labels(menu)}")


def add(tab, spec, page=0):
    tab.doc.execute(AddAnnotation(tab.doc.page_ids[page], spec))
    return list_annotations(tab.doc, page)[-1]


def test_blank_spot_page_menu(window, tab):
    menu = right_click(window, tab, 0, 300, 600)
    assert labels(menu) == ["Paste Image Here", "Insert Image Here…", "Add Sticky Note Here…", "Add Bookmark Here",
                            "Rotate Page Left", "Rotate Page Right", "Recognize Text (OCR)…", "Delete Page"]


def test_rotate_and_delete_the_clicked_page(window, tab):
    tab.view.scroll_to_page(2)
    menu = right_click(window, tab, 2, 300, 300)
    trigger(menu, "Rotate Page Right")
    assert [tab.doc.pdf[i].rotation for i in range(5)] == [0, 0, 90, 0, 0]
    trigger(right_click(window, tab, 2, 300, 300), "Delete Page")
    assert tab.doc.page_count == 4


def test_paste_image_here(window, tab):
    QGuiApplication.clipboard().setImage(QImage.fromData(SIG))
    trigger(right_click(window, tab, 0, 300, 400), "Paste Image Here")
    (a,) = list_annotations(tab.doc, 0)
    assert a.is_image
    assert ((a.rect[0] + a.rect[2]) / 2, (a.rect[1] + a.rect[3]) / 2) == pytest.approx((300, 400), abs=1)
    assert window.tools.tool == "select"


def test_paste_here_disabled_without_picture(window, tab):
    QGuiApplication.clipboard().setText("text")
    menu = right_click(window, tab, 0, 300, 400)
    assert not next(a for a in menu.actions() if a.text() == "Paste Image Here").isEnabled()


def test_sticky_note_and_bookmark_here(window, tab, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("Check this", True))
    trigger(right_click(window, tab, 0, 200, 300), "Add Sticky Note Here…")
    (note,) = list_annotations(tab.doc, 0)
    assert note.subtype == "Text" and note.contents == "Check this"
    trigger(right_click(window, tab, 0, 400, 500), "Add Bookmark Here")
    assert tab.doc.pdf.get_toc() == [[1, "Page 1", 1]]
    assert tab.sidebar.currentWidget() is tab.bookmarks


def test_annotation_menu(window, tab):
    rect = add(tab, AnnotSpec("rect", rect=(100, 100, 200, 200)))
    menu = right_click(window, tab, 0, 100, 150)  # on its edge
    assert tab.view.controller.selected[1].nm == rect.nm
    assert labels(menu)[:3] == ["Colour", "Line Width", "Delete"]
    assert "Add Sticky Note Here…" not in labels(menu)
    trigger(menu, "Colour/Blue")
    trigger(right_click(window, tab, 0, 100, 150), "Line Width/6 pt")
    assert tab.doc.history.undo_label == "Change Style"
    trigger(right_click(window, tab, 0, 100, 150), "Delete")
    assert list_annotations(tab.doc, 0) == []


def test_edit_text_box_from_menu(window, tab, monkeypatch):
    add(tab, AnnotSpec("textbox", rect=(100, 100, 300, 160), text="Old"))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("New", True))
    trigger(right_click(window, tab, 0, 150, 130), "Edit Text…")
    assert list_annotations(tab.doc, 0)[0].contents == "New"


def test_placed_image_menu_copy_save_and_ocr(window, tab, tmp_path, monkeypatch):
    image = add(tab, AnnotSpec("image", rect=(100, 150, 500, 270), image=text_picture()))
    menu = right_click(window, tab, 0, 300, 200)
    assert labels(menu)[:4] == ["Copy Image", "Save Image As…", "Recognize Text in Image", "Delete"]
    assert "Colour" not in labels(menu)
    trigger(menu, "Copy Image")
    assert QGuiApplication.clipboard().image().width() == 834
    out = tmp_path / "picture.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    trigger(right_click(window, tab, 0, 300, 200), "Save Image As…")
    assert pymupdf.Pixmap(out.read_bytes()).width == 834
    trigger(right_click(window, tab, 0, 300, 200), "Recognize Text in Image")
    assert tab.doc.pdf[0].search_for("Image 123")
    assert list_annotations(tab.doc, 0) == []  # fixed into the page with its text
    assert "Recognized 3 words" in window.statusBar().currentMessage()
    assert tab.doc.history.undo_label == "Recognize Text in Image"
    tab.doc.undo()
    assert [a.nm for a in list_annotations(tab.doc, 0)] == [image.nm]


def test_signature_menu_has_no_ocr(window, tab):
    add(tab, AnnotSpec("signature", rect=(100, 300, 260, 380), image=SIG))
    menu = right_click(window, tab, 0, 180, 370)
    assert "Copy Image" in labels(menu) and "Recognize Text in Image" not in labels(menu)


def test_picture_in_page_content(window, tab, tmp_path, monkeypatch):
    photo = red_blue().tobytes("jpeg")
    page = tab.doc.pdf[0]
    page.insert_image(pymupdf.Rect(100, 400, 300, 500), stream=photo)
    del page
    tab.doc.notify_content_changed([0])
    menu = right_click(window, tab, 0, 200, 450)
    assert labels(menu)[:3] == ["Copy Image", "Save Image As…", "Recognize Text in Image"]
    assert "Paste Image Here" in labels(menu)  # e.g. a full-page scan: still offer "here"
    out = tmp_path / "photo.jpg"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    trigger(menu, "Save Image As…")
    assert out.read_bytes() == photo  # the JPEG as stored
    trigger(right_click(window, tab, 0, 200, 450), "Recognize Text in Image")
    assert window.statusBar().currentMessage() == "No text was found in the image."
    assert tab.doc.history.undo_label != "Recognize Text in Image"


def test_selected_text_menu(window, tab):
    drag(tab, 0, [(70, 115), (200, 118), (330, 120)])  # select along the body line
    ctl = tab.view.controller
    assert ctl.text_sel
    selected = " ".join(ctl.selected_text().split())
    menu = right_click(window, tab, 0, 150, 117)
    assert labels(menu)[:6] == ["Copy", "Highlight", "Underline", "Strikethrough", "Mark for Redaction",
                               "Bookmark Selected Text"]
    trigger(menu, "Bookmark Selected Text")
    assert tab.doc.pdf.get_toc() == [[1, selected, 1]]
    drag(tab, 0, [(70, 115), (200, 118), (330, 120)])
    trigger(right_click(window, tab, 0, 150, 117), "Highlight")
    assert list_annotations(tab.doc, 0)[0].subtype == "Highlight"


def test_right_click_cancels_placing(window, tab):
    window.tools.start_placing(SIG, "image")
    right_click(window, tab, 0, 300, 300)
    assert window.tools.tool == "select"
    assert list_annotations(tab.doc, 0) == []
    QPointF()  # (keeps the import used when run alone)
