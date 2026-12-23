"""Signatures, image export and printing through the UI layer."""

import pymupdf
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QDialog, QFileDialog

from pdfeditor.core.annotations import list_annotations
from pdfeditor.ui.dialogs import ExportImagesDialog
from pdfeditor.ui.printing import pages_to_print, print_pages
from pdfeditor.ui.signature_dialog import SignatureManagerDialog, SignaturePad
from tests.test_signatures_export import SIG
from tests.ui.test_annotations_ui import click, drag


@pytest.fixture
def tab(window, pdf5):
    t = window.open_path(pdf5)
    t.view.set_zoom(1.0)
    t.view.scroll_to_page(0)
    return t


def test_place_signature_by_click(window, tab):
    window.tools.start_signature(SIG)
    assert window.tool_group.checkedAction() is None
    click(tab, 0, 300, 400)
    (a,) = list_annotations(tab.doc, 0)
    assert a.is_signature
    x0, y0, x1, y1 = a.rect
    assert x1 - x0 == pytest.approx(160, abs=1) and y1 - y0 == pytest.approx(80, abs=1)  # 2:1 image
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx((300, 400), abs=1.5)
    assert window.tools.tool == "select"
    assert tab.view.controller.selected[1].nm == a.nm  # ready to move/resize


def test_place_signature_by_drag_and_resize_keeps_aspect(window, tab):
    window.tools.start_signature(SIG)
    drag(tab, 0, [(100, 300), (200, 320), (300, 330)])
    (a,) = list_annotations(tab.doc, 0)
    assert a.rect == pytest.approx((100, 300, 300, 400), abs=1.5)
    x0, y0, x1, y1 = a.rect
    drag(tab, 0, [(x1, y1), (x1 + 100, y1 + 10)])  # bottom-right handle
    (b,) = list_annotations(tab.doc, 0)
    w, h = b.rect[2] - b.rect[0], b.rect[3] - b.rect[1]
    assert w == pytest.approx(300, abs=2) and w / h == pytest.approx(2.0, abs=0.03)


def test_escape_cancels_signature_tool(window, tab):
    from PySide6.QtTest import QTest

    window.tools.start_signature(SIG)
    QTest.keyClick(tab.view, Qt.Key.Key_Escape)
    assert window.tools.tool == "select"
    click(tab, 0, 300, 400)
    assert list_annotations(tab.doc, 0) == []


def test_colour_button_disabled_for_signature(window, tab):
    window.tools.start_signature(SIG)
    click(tab, 0, 300, 400)
    window.apply_color((1, 0, 0))  # rejected: reported in the status bar, no undo entry
    assert tab.doc.history.undo_label == "Signature"


def test_flatten_on_save(window, tab, tmp_path, monkeypatch):
    window.tools.start_signature(SIG)
    click(tab, 0, 300, 400)
    window.act_flatten.setChecked(True)
    out = tmp_path / "signed.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    assert window.save_as()
    with pymupdf.open(out) as d:
        page = d[0]
        assert list(page.annots()) == []
        assert len(page.get_images()) == 1
    assert list_annotations(tab.doc, 0)[0].is_signature  # still live in the editor


def test_signature_pad_exports_cropped_transparent_png(qtbot):
    pad = SignaturePad()
    qtbot.addWidget(pad)
    pad.resize(560, 200)
    pad.strokes = [[QPointF(100, 100), QPointF(150, 120), QPointF(200, 90)]]
    img = QImage.fromData(pad.to_png())
    assert img.hasAlphaChannel()
    assert img.width() < 560 * 3 and img.height() < 200 * 3  # cropped
    assert img.pixelColor(0, 0).alpha() == 0


def test_signature_manager_store_and_choose(window, qtbot):
    window.signatures.add(SIG)
    dlg = SignatureManagerDialog(window.signatures)
    qtbot.addWidget(dlg)
    assert dlg.list.count() == 1 and dlg.place_btn.isEnabled()
    dlg.accept()
    assert dlg.chosen == window.signatures.list()[0]


def test_export_dialog_flow(window, tab, tmp_path, monkeypatch):
    out = tmp_path / "imgs"

    def fake_exec(dlg):
        dlg.scope.rb_range.setChecked(True)
        dlg.scope.range_edit.setText("2-3")
        dlg.format.setCurrentIndex(1)  # JPEG
        dlg.dpi.setValue(72)
        dlg.out_dir.setText(str(out))
        assert dlg.export_btn.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ExportImagesDialog, "exec", fake_exec)
    window.export_images_dialog()
    assert sorted(p.name for p in out.iterdir()) == ["five_p2.jpg", "five_p3.jpg"]


def test_export_dialog_validation(qtbot):
    dlg = ExportImagesDialog(10, 0, [0], "doc", "/tmp")
    qtbot.addWidget(dlg)
    assert not dlg.scope.rb_selected.isEnabled() and dlg.pages() == [0]
    dlg.scope.rb_range.setChecked(True)
    dlg.scope.range_edit.setText("9-2")
    assert not dlg.export_btn.isEnabled()
    dlg.scope.rb_all.setChecked(True)
    assert dlg.pages() == list(range(10)) and dlg.export_btn.isEnabled()


def test_print_to_pdf(tab, tmp_path):
    from pdfeditor.core import RotatePages

    tab.doc.execute(RotatePages([1], 90))  # a landscape page gets rotated to fit portrait paper
    out = tmp_path / "printed.pdf"
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(out))
    assert print_pages(printer, tab.doc, [0, 1, 4]) == 3
    with pymupdf.open(out) as d:
        assert d.page_count == 3
        assert all(p.rect.height > p.rect.width for p in d)  # paper stays portrait
        assert "Page 5" in d[2].get_images() or d[2].get_images()  # page drawn as an image


def test_pages_to_print_ranges():
    printer = QPrinter()
    printer.setPrintRange(QPrinter.PrintRange.PageRange)
    printer.setFromTo(2, 4)
    assert pages_to_print(printer, 10, 0, [0]) == [1, 2, 3]
    printer.setPrintRange(QPrinter.PrintRange.CurrentPage)
    assert pages_to_print(printer, 10, 7, [0]) == [7]
    printer.setPrintRange(QPrinter.PrintRange.Selection)
    assert pages_to_print(printer, 10, 0, [2, 5]) == [2, 5]
    printer.setPrintRange(QPrinter.PrintRange.AllPages)
    assert pages_to_print(printer, 3, 0, [0]) == [0, 1, 2]
