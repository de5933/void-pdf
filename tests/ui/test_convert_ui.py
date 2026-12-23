import openpyxl
import pymupdf
from PySide6.QtWidgets import QDialog, QMessageBox

from pdfeditor.ui import convert
from tests.helpers import draw_table


def _accept(monkeypatch, cls, setup=None):
    def fake_exec(dlg):
        if setup:
            setup(dlg)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(cls, "exec", fake_exec)


def test_export_tables_to_excel(window, tmp_path, monkeypatch):
    pdf = pymupdf.open()
    draw_table(pdf.new_page(), [["Item", "Cost"], ["Paper", "4.50"], ["Ink", "12.00"]])
    path = tmp_path / "invoice.pdf"
    pdf.save(path)
    window.open_path(path)

    _accept(monkeypatch, convert.ExportTablesDialog)
    shown = []
    monkeypatch.setattr(convert, "show_result", lambda parent, msg, p, folder=False: shown.append((msg, p)))
    window.act_export_excel.trigger()
    out = tmp_path / "invoice.xlsx"
    assert shown and shown[0][1] == out
    ws = openpyxl.load_workbook(out).active
    assert ws["A2"].value == "Paper" and ws["B3"].value == 12.0
    assert "Exported 1 table" in window.statusBar().currentMessage()


def test_export_tables_none_found(window, pdf5, monkeypatch):
    window.open_path(pdf5)
    _accept(monkeypatch, convert.ExportTablesDialog)
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a[2]))
    window.act_export_excel.trigger()
    assert infos and "No tables found" in infos[0]
    assert not (pdf5.parent / "five.xlsx").exists()


def test_tables_dialog_output_gets_suffix(qtbot, pdf5):
    from pdfeditor.core import Document

    dlg = convert.ExportTablesDialog(Document.open(pdf5), 0, [0])
    qtbot.addWidget(dlg)
    assert dlg.output.path() == pdf5.with_suffix(".xlsx")
    dlg.output.edit.setText(str(pdf5.parent / "report"))
    assert dlg.output.path().name == "report.xlsx"
    dlg.output.edit.setText("")
    assert not dlg.ok.isEnabled()


def test_export_to_word(window, tmp_path, monkeypatch):
    import docx

    pdf = pymupdf.open()
    p = pdf.new_page()
    p.insert_text((72, 72), "Meeting notes for Tuesday", fontsize=14)
    draw_table(p, [["Action", "Owner"], ["Book room", "Ann"]], origin=(72, 120))
    path = tmp_path / "notes.pdf"
    pdf.save(path)
    window.open_path(path)
    _accept(monkeypatch, convert.ExportWordDialog)
    shown = []
    monkeypatch.setattr(convert, "show_result", lambda parent, msg, p, folder=False: shown.append(p))
    window.act_export_word.trigger()
    out = tmp_path / "notes.docx"
    assert shown == [out]
    word = docx.Document(out)
    assert any("Meeting notes" in para.text for para in word.paragraphs)
    assert [[c.text for c in r.cells] for t in word.tables for r in t.rows] == [["Action", "Owner"], ["Book room", "Ann"]]


def test_word_dialog_warns_about_scans(qtbot, tmp_path):
    from pdfeditor.core import Document
    from tests.helpers import make_scanned_pdf

    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["One", "Two"]))
    dlg = convert.ExportWordDialog(doc, 0, [0])
    qtbot.addWidget(dlg)
    assert "2 of these pages are scans" in dlg.note.text()
    dlg.scope.rb_current.setChecked(True)
    assert "1 of these pages is a scan" in dlg.note.text()


def test_extract_embedded_images(window, tmp_path, monkeypatch):
    pdf = pymupdf.open()
    photo = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 90), False)
    photo.set_rect(photo.irect, (10, 140, 60))
    for _ in range(2):  # same picture on two pages: saved once
        pdf.new_page().insert_image(pymupdf.Rect(72, 72, 192, 162), stream=photo.tobytes("jpeg"))
    path = tmp_path / "album.pdf"
    pdf.save(path, garbage=3)
    window.open_path(path)
    out = tmp_path / "pics"

    def setup(dlg):
        assert dlg.summary.text() == "Found 1 image(s)."
        dlg.once.setChecked(False)
        assert dlg.summary.text() == "Found 2 image(s)."
        dlg.out_dir.setText(str(out))

    _accept(monkeypatch, convert.ExtractImagesDialog, setup)
    shown = []
    monkeypatch.setattr(convert, "show_result", lambda parent, msg, p, folder=False: shown.append((p, folder)))
    window.act_extract_images.trigger()
    assert sorted(f.name for f in out.iterdir()) == ["album_p1_1.jpg", "album_p2_1.jpg"]
    assert shown == [(out, True)]

    # Again: asks before replacing; "No" leaves things alone.
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    shown.clear()
    window.act_extract_images.trigger()
    assert not shown
