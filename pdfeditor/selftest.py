"""Build check: `PDFEditor --selftest [report.txt]` (or `python -m pdfeditor --selftest`).

Exercises the features that depend on bundled pieces (Tesseract data, worker processes,
openpyxl, pdf2docx/OpenCV, LibreOffice discovery) without opening a window, and writes a
report. Exit code 0 means every check passed. Meant for verifying a PyInstaller build,
where a missing module or data file only shows up at run time.
"""

from __future__ import annotations

import multiprocessing
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

RESOURCES = Path(__file__).resolve().parent / "resources"


def _scanned_invoice():
    import pymupdf

    src = pymupdf.open()
    page = src.new_page()
    page.insert_text((72, 72), "Invoice 4471", fontsize=20)
    rows = [["Item", "Qty", "Price"], ["Paper", "10", "4.50"], ["Stapler", "1", "8.99"]]
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            page.insert_text((76 + c * 110, 135 + r * 22), text, fontsize=10)
    for r in range(len(rows) + 1):
        page.draw_line((72, 120 + r * 22), (402, 120 + r * 22))
    for c in range(4):
        page.draw_line((72 + c * 110, 120), (72 + c * 110, 120 + len(rows) * 22))
    photo = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 80), False)
    photo.set_rect(photo.irect, (20, 120, 200))
    page.insert_image(pymupdf.Rect(72, 300, 192, 380), stream=photo.tobytes("jpeg"))
    scan = pymupdf.open()
    scan.new_page().insert_image(scan[0].rect, pixmap=page.get_pixmap(dpi=200))
    scan[0].insert_image(pymupdf.Rect(300, 300, 420, 380), stream=photo.tobytes("jpeg"))
    return scan


def run(report_path: str | None = None) -> int:
    lines: list[str] = []
    failures = 0

    def check(name: str, fn) -> object:
        nonlocal failures
        start = time.perf_counter()
        try:
            result = fn()
            lines.append(f"PASS  {name} ({time.perf_counter() - start:.1f}s){': ' + str(result) if result else ''}")
            return result
        except Exception:
            failures += 1
            lines.append(f"FAIL  {name}\n" + "".join("      " + ln for ln in traceback.format_exc().splitlines(True)))
            return None

    from pdfeditor import __version__
    from pdfeditor.core import AddTextLayer, Document, find_tables, list_images, extract_images, recognize, render_page, write_xlsx
    from pdfeditor.core import office
    from pdfeditor.core.word import pdf_to_docx, prepare_for_word

    lines.append(f"Void PDF {__version__} self-test, Python {sys.version.split()[0]}, frozen={getattr(sys, 'frozen', False)}")
    tessdata = str(RESOURCES / "tessdata")
    out = Path(tempfile.mkdtemp(prefix="pdfeditor-selftest-"))
    doc = Document(_scanned_invoice())

    def ocr():
        # Same path as the UI: a spawned worker process (needs freeze_support in a build).
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
            layer = pool.submit(recognize, render_page(doc, 0, 300), "eng", tessdata).result(timeout=120)
        doc.execute(AddTextLayer({0: layer}))
        assert doc.search_page(0, "Stapler"), "OCR text not found"
        return "text inside a ruled table recognised"

    def excel():
        tables = find_tables(doc, [0], detect_unruled=True)
        assert tables, "no tables found"
        path = write_xlsx(tables, out / "tables.xlsx")
        import openpyxl

        values = [c.value for row in openpyxl.load_workbook(path).active.iter_rows() for c in row]
        assert 8.99 in values, values
        return path.name

    def word():
        prepared = prepare_for_word(doc.pdf, [0])
        ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(1, mp_context=ctx) as pool:
            path = pool.submit(pdf_to_docx, prepared, str(out / "invoice.docx")).result(timeout=300)
        import docx

        text = " ".join(p.text for p in docx.Document(path).paragraphs)
        cells = " ".join(c.text for t in docx.Document(path).tables for r in t.rows for c in r.cells)
        assert "Invoice 4471" in text + cells and "Stapler" in text + cells, (text, cells)
        return Path(path).name

    def images():
        files = extract_images(doc, list_images(doc, [0], min_size=32), out / "images", "invoice")
        assert any(f.suffix == ".jpg" for f in files), files
        return f"{len(files)} files"

    def libreoffice():
        soffice = office.find_soffice()
        if soffice is None:
            return "not installed (Word/Office import unavailable; not an error)"
        import docx
        import pymupdf

        word = docx.Document()
        word.add_paragraph("Converted from Word by LibreOffice")
        word.save(out / "letter.docx")
        profile = office.default_profile_dir(Path(tempfile.gettempdir()) / "pdfeditor-selftest", soffice)
        pdf = pymupdf.open("pdf", office.convert_to_pdf(out / "letter.docx", soffice, profile))
        assert "Converted from Word" in pdf[0].get_text()
        return f"converted a .docx with {soffice}"

    check("OCR in worker process", ocr)
    check("Tables to Excel", excel)
    check("Export to Word in worker process", word)
    check("Extract embedded images", images)
    check("Word file to PDF (LibreOffice)", libreoffice)
    lines.append("RESULT: " + ("all checks passed" if not failures else f"{failures} check(s) failed"))
    lines.append(f"Output files: {out}")
    text = "\n".join(lines) + "\n"
    print(text)
    if report_path:
        Path(report_path).write_text(text, encoding="utf-8")
    return 1 if failures else 0
