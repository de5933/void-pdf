"""Shared test helpers. Test PDFs are generated on the fly; no binaries in the repo."""

from pathlib import Path

import pymupdf

from pdfeditor.core import Command


def make_pdf(path: Path, pages: int = 5, size=(612, 792), label: str = "Page") -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((72, 72), f"{label} {i + 1}", fontsize=24)
        page.insert_text((72, 120), "The quick brown fox jumps over the lazy dog.")
    doc.save(path)
    doc.close()
    return path


def page_labels(path_or_doc) -> list[str]:
    """First line of text on each page, e.g. ['Page 1', 'Page 2']."""
    doc = pymupdf.open(path_or_doc) if isinstance(path_or_doc, (str, Path)) else path_or_doc
    labels = [p.get_text().splitlines()[0] if p.get_text().strip() else "" for p in doc]
    if isinstance(path_or_doc, (str, Path)):
        doc.close()
    return labels


class SetRotation(Command):
    """Minimal command used to exercise the undo stack."""

    label = "Rotate"

    def __init__(self, index: int, angle: int) -> None:
        self.index, self.angle, self.old = index, angle, None

    def do(self, doc):
        page = doc.pdf[self.index]
        self.old = page.rotation
        page.set_rotation(self.angle)
        doc.notify_content_changed([self.index])

    def undo(self, doc):
        doc.pdf[self.index].set_rotation(self.old)
        doc.notify_content_changed([self.index])


TESSDATA = str(Path(__file__).resolve().parent.parent / "pdfeditor" / "resources" / "tessdata")


def make_scanned_pdf(path: Path, texts: list[str], dpi: int = 150) -> Path:
    """Pages that are only an image of text (like a scan): no text layer."""
    doc = pymupdf.open()
    for text in texts:
        src = pymupdf.open()
        p = src.new_page()
        p.insert_text((72, 120), text, fontsize=20)
        pix = p.get_pixmap(dpi=dpi)
        page = doc.new_page()
        page.insert_image(page.rect, pixmap=pix)
        src.close()
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return path


def draw_table(page, rows: list[list[str]], origin=(72, 100), col_width=110, row_height=22, ruled=True) -> None:
    """Draw a simple table: text in cells, optionally with cell borders."""
    x0, y0 = origin
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            page.insert_text((x0 + c * col_width + 4, y0 + r * row_height + 15), val, fontsize=10)
    if ruled:
        ncols = max(len(r) for r in rows)
        for r in range(len(rows) + 1):
            page.draw_line((x0, y0 + r * row_height), (x0 + ncols * col_width, y0 + r * row_height))
        for c in range(ncols + 1):
            page.draw_line((x0 + c * col_width, y0), (x0 + c * col_width, y0 + len(rows) * row_height))


def make_docx(path: Path, title: str = "Test document", body: str = "Hello from a Word file.") -> Path:
    import docx

    d = docx.Document()
    d.add_heading(title, 0)
    d.add_paragraph(body)
    t = d.add_table(rows=2, cols=2)
    t.style = "Table Grid"
    for (r, c), text in {(0, 0): "Name", (0, 1): "Value", (1, 0): "Alpha", (1, 1): "42"}.items():
        t.cell(r, c).text = text
    d.save(path)
    return path


# Worker-process targets for tests/ui/test_worker.py (must be importable by spawned processes).

def count_to(n: int, report=None) -> int:
    for i in range(n):
        report((i + 1) / n)
    return n * 10


def raise_error(report=None):
    raise ValueError("bad input")


def exit_abruptly(report=None):
    import os

    os._exit(3)


def sleep_forever(report=None):
    import time

    report(0.1)
    time.sleep(600)


# ---- form fields ------------------------------------------------------------------


def _add(page, ftype, name, rect, **kw):
    w = pymupdf.Widget()
    w.field_type, w.field_name, w.rect = ftype, name, pymupdf.Rect(rect)
    for k, v in kw.items():
        setattr(w, k, v)
    page.add_widget(w)


def _radio_group(pdf, page_xrefs, name, states, y=420):
    """A proper radio group: one parent field, one kid widget per state (with appearances)."""
    par = pdf.get_new_xref()
    pdf.update_object(par, "<<>>")
    kids = []
    for k, (page_xref, state) in enumerate(zip(page_xrefs, states)):
        on, off = pdf.get_new_xref(), pdf.get_new_xref()
        for x, data in ((on, b"0 0 1 rg 2 2 10 10 re f"), (off, b"0 g 0.5 0.5 13 13 re S")):
            pdf.update_object(x, "<</Type/XObject/Subtype/Form/BBox[0 0 14 14]>>")
            pdf.update_stream(x, data)
        kid = pdf.get_new_xref()
        x0 = 72 + 30 * k
        pdf.update_object(kid, f"<</Type/Annot/Subtype/Widget/Rect[{x0} {y} {x0 + 14} {y + 14}]/Parent {par} 0 R"
                               f"/P {page_xref} 0 R/AS/Off/F 4/AP<</N<</{state} {on} 0 R/Off {off} 0 R>>>>>>")
        kids.append(kid)
        kind, arr = pdf.xref_get_key(page_xref, "Annots")
        arr = arr[1:-1] if kind == "array" else ""
        pdf.xref_set_key(page_xref, "Annots", f"[{arr} {kid} 0 R]")
    pdf.update_object(par, f"<</FT/Btn/Ff 49152/T({name})/V/Off/Kids[{' '.join(f'{k} 0 R' for k in kids)}]>>")
    return par


def _shared_text(pdf, page_xrefs, name, value):
    """One text field shown on several pages (a parent with one kid widget per page)."""
    par = pdf.get_new_xref()
    pdf.update_object(par, "<<>>")
    kids = []
    for page_xref in page_xrefs:
        kid = pdf.get_new_xref()
        pdf.update_object(kid, f"<</Type/Annot/Subtype/Widget/Rect[300 700 500 720]/Parent {par} 0 R"
                               f"/P {page_xref} 0 R/F 4/DA(0 g /Helv 11 Tf)>>")
        kids.append(kid)
        kind, arr = pdf.xref_get_key(page_xref, "Annots")
        arr = arr[1:-1] if kind == "array" else ""
        pdf.xref_set_key(page_xref, "Annots", f"[{arr} {kid} 0 R]")
    pdf.update_object(par, f"<</FT/Tx/T({name})/V({value})/Kids[{' '.join(f'{k} 0 R' for k in kids)}]>>")
    return par


def _fields_by_name(pdf):
    kind, value = pdf.xref_get_key(pdf.pdf_catalog(), "AcroForm/Fields")
    return value


def make_form_pdf(path: Path) -> Path:
    """3 pages; page 1 has text, multi-line, checkbox, combo, read-only and a 3-button radio
    group; a text field 'ref' is shown on pages 1 and 2."""
    pdf = pymupdf.open(make_pdf(path.with_name(path.stem + "-base.pdf"), pages=3))
    p0 = pdf[0]
    T = pymupdf
    _add(p0, T.PDF_WIDGET_TYPE_TEXT, "name", (72, 150, 300, 170), field_value="")
    _add(p0, T.PDF_WIDGET_TYPE_TEXT, "notes", (72, 180, 300, 240), field_value="", field_flags=1 << 12)
    _add(p0, T.PDF_WIDGET_TYPE_CHECKBOX, "agree", (72, 250, 86, 264), field_value=False)
    _add(p0, T.PDF_WIDGET_TYPE_COMBOBOX, "size", (72, 280, 200, 300),
         choice_values=[["s", "Small"], ["m", "Medium"], ["l", "Large"]], field_value="s")
    _add(p0, T.PDF_WIDGET_TYPE_TEXT, "locked", (72, 310, 300, 330), field_value="fixed", field_flags=1)
    del p0
    x0, x1 = pdf.page_xref(0), pdf.page_xref(1)
    radio = _radio_group(pdf, [x0, x0, x0], "color", ["red", "green", "blue"])
    shared = _shared_text(pdf, [x0, x1], "ref", "old")
    fields = _fields_by_name(pdf)[1:-1]
    pdf.xref_set_key(pdf.pdf_catalog(), "AcroForm/Fields", f"[{fields} {radio} 0 R {shared} 0 R]")
    pdf.save(path)
    pdf.close()
    return path
