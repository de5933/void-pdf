"""Drive the annotation tools with simulated mouse input."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from pdfeditor.core.annotations import list_annotations


@pytest.fixture
def tab(window, pdf5, qtbot):
    t = window.open_path(pdf5)
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


def vp(tab, page, x, y) -> QPoint:
    """Viewport position of a page-space point."""
    item = tab.view._items[page]
    return tab.view.mapFromScene(item.mapToScene(QPointF(x, y)))


def drag(tab, page, points):
    w = tab.view.viewport()
    QTest.mousePress(w, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, vp(tab, page, *points[0]))
    for p in points[1:]:
        QTest.mouseMove(w, vp(tab, page, *p))
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, vp(tab, page, *points[-1]))


def click(tab, page, x, y):
    drag(tab, page, [(x, y)])


def annots(tab, page=0):
    return list_annotations(tab.doc, page)


def test_draw_rectangle_and_undo(window, tab):
    window.tool_actions["rect"].trigger()
    drag(tab, 0, [(100, 200), (150, 250), (250, 320)])
    (a,) = annots(tab)
    assert a.subtype == "Square"
    assert a.rect == pytest.approx((100, 200, 250, 320), abs=3)
    window.undo()
    assert annots(tab) == []


def test_tiny_drag_does_not_create_shape(window, tab):
    window.tool_actions["ellipse"].trigger()
    click(tab, 0, 100, 200)
    assert annots(tab) == []


def test_pen(window, tab):
    window.tool_actions["ink"].trigger()
    drag(tab, 0, [(100, 300), (120, 320), (140, 310), (180, 350)])
    (a,) = annots(tab)
    assert a.subtype == "Ink" and len(a.paths[0]) >= 3


def test_arrow(window, tab):
    window.tool_actions["arrow"].trigger()
    drag(tab, 0, [(100, 300), (300, 400)])
    (a,) = annots(tab)
    assert a.subtype == "Line"
    assert a.paths[0][0] == pytest.approx((100, 300), abs=2)


def test_highlight_tool_drag_over_text(window, tab):
    (hit,) = tab.doc.search_page(0, "quick brown")
    y = (hit[1] + hit[3]) / 2
    window.tool_actions["highlight"].trigger()
    drag(tab, 0, [(hit[0] + 1, y), (hit[2] - 1, y)])
    (a,) = annots(tab)
    assert a.subtype == "Highlight"
    page = tab.doc.pdf[0]
    assert page.get_textbox(tuple(v + d for v, d in zip(a.rect, (1, 2, -1, -2)))).strip() == "quick brown"


def test_select_text_copy_then_apply_markup(window, tab):
    (hit,) = tab.doc.search_page(0, "lazy dog")
    y = (hit[1] + hit[3]) / 2
    drag(tab, 0, [(hit[0] + 1, y), (hit[2] - 1, y)])  # select tool is the default
    window.copy_text()
    assert QGuiApplication.clipboard().text() == "lazy dog"
    window.choose_tool("strikeout")  # applies to the selection instead of switching tool
    assert [a.subtype for a in annots(tab)] == ["StrikeOut"]
    assert window.tools.tool == "select"


def test_select_move_delete(window, tab):
    window.tool_actions["rect"].trigger()
    drag(tab, 0, [(100, 200), (200, 300)])
    window.tool_actions["select"].trigger()
    click(tab, 0, 100, 250)  # on the border
    ctl = tab.view.controller
    assert ctl.selected and ctl.selected[1].subtype == "Square"
    before = ctl.selected[1].rect
    drag(tab, 0, [(100, 220), (120, 230), (150, 250)])  # border, away from the resize handles
    after = annots(tab)[0].rect
    assert after[0] == pytest.approx(before[0] + 50, abs=1) and after[1] == pytest.approx(before[1] + 30, abs=1)
    assert ctl.selected[1].rect == after  # selection follows the moved annotation
    tab.view.setFocus()
    window.act_delete.trigger()
    assert annots(tab) == []
    window.undo()
    assert len(annots(tab)) == 1


def test_resize_with_handle(window, tab):
    window.tool_actions["rect"].trigger()
    drag(tab, 0, [(100, 200), (200, 300)])
    window.tool_actions["select"].trigger()
    click(tab, 0, 100, 250)
    x0, y0, x1, y1 = tab.view.controller.selected[1].rect
    drag(tab, 0, [(x1, y1), (x1 + 50, y1 + 40)])  # bottom-right handle
    r = annots(tab)[0].rect
    assert r[2] == pytest.approx(x1 + 50, abs=2) and r[3] == pytest.approx(y1 + 40, abs=2)
    assert r[0] == pytest.approx(x0, abs=2)


def test_click_empty_area_clears_selection(window, tab):
    window.tool_actions["rect"].trigger()
    drag(tab, 0, [(100, 200), (200, 300)])
    window.tool_actions["select"].trigger()
    click(tab, 0, 100, 250)
    assert tab.view.controller.selected
    click(tab, 0, 500, 700)
    assert tab.view.controller.selected is None


def test_textbox_and_double_click_edit(window, tab, monkeypatch):
    replies = iter([("First text", True), ("Edited", True)])
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: next(replies))
    window.tool_actions["textbox"].trigger()
    drag(tab, 0, [(100, 400), (300, 450)])
    (a,) = annots(tab)
    assert a.subtype == "FreeText" and a.contents == "First text"
    window.tool_actions["select"].trigger()
    QTest.mouseDClick(tab.view.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, vp(tab, 0, 200, 425))
    assert annots(tab)[0].contents == "Edited"


def test_cancelled_textbox_creates_nothing(window, tab, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("", False))
    window.tool_actions["textbox"].trigger()
    click(tab, 0, 100, 400)
    assert annots(tab) == []


def test_sticky_note(window, tab, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("Remember this", True))
    window.tool_actions["note"].trigger()
    click(tab, 0, 400, 100)
    (a,) = annots(tab)
    assert a.subtype == "Text" and a.contents == "Remember this"


def test_colour_applies_to_selection_or_tool(window, tab):
    window.tool_actions["rect"].trigger()
    window.apply_color((0, 0.55, 0))  # sets the rect tool colour
    assert window.tools.style("rect").color == (0, 0.55, 0)
    drag(tab, 0, [(100, 200), (200, 300)])
    page = tab.doc.pdf[0]
    assert next(page.annots()).colors["stroke"] == pytest.approx((0, 0.55, 0))
    del page  # PyMuPDF can't reload a page (as edits do) while we hold a reference to it
    window.tool_actions["select"].trigger()
    click(tab, 0, 100, 250)
    window.apply_color((0, 0.2, 0.8))  # restyles the selection, not the tool
    window.apply_width(6)
    page = tab.doc.pdf[0]
    a = next(page.annots())
    assert a.colors["stroke"] == pytest.approx((0, 0.2, 0.8)) and a.border["width"] == 6
    assert window.tools.style("rect").color == (0, 0.55, 0)


def test_escape_returns_to_select(window, tab):
    window.tool_actions["ink"].trigger()
    QTest.keyClick(tab.view, Qt.Key.Key_Escape)
    assert window.tools.tool == "select" and window.tool_actions["select"].isChecked()


def test_annotations_saved_round_trip(window, tab, tmp_path, monkeypatch):
    import pymupdf
    from PySide6.QtWidgets import QFileDialog

    window.tool_actions["rect"].trigger()
    drag(tab, 0, [(100, 200), (200, 300)])
    window.tool_actions["ink"].trigger()
    drag(tab, 0, [(300, 300), (320, 340), (360, 330)])
    out = tmp_path / "annotated.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    assert window.save_as()
    with pymupdf.open(out) as d:
        page = d[0]
        assert sorted(a.type[1] for a in page.annots()) == ["Ink", "Square"]
