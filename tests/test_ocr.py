import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import pymupdf

from pdfeditor.core import AddTextLayer, Document, RotatePages, available_languages, looks_scanned, recognize, render_page
from pdfeditor.core.ocr import pages_to_ocr
from tests.helpers import TESSDATA, make_pdf, make_scanned_pdf


def _ocr(doc, indices, dpi=200):
    return {i: recognize(render_page(doc, i, dpi), "eng", TESSDATA) for i in indices}


def _keys(doc, i):
    xref = doc.pdf[i].xref
    return [doc.pdf.xref_get_key(xref, k) for k in ("Contents", "Resources")]


def test_bundled_english():
    assert "eng" in available_languages(TESSDATA)
    assert available_languages("/no/such/folder") == []


def test_looks_scanned(tmp_path):
    assert looks_scanned(Document.open(make_scanned_pdf(tmp_path / "s.pdf", ["Hello"])))
    assert not looks_scanned(Document.open(make_pdf(tmp_path / "t.pdf")))


def test_text_layer_is_searchable_invisible_and_undoable(tmp_path):
    path = make_scanned_pdf(tmp_path / "scan.pdf", ["Invoice number 4471", "Quarterly report"])
    doc = Document.open(path)
    assert doc.search_page(0, "4471") == []
    before_keys = [_keys(doc, i) for i in range(2)]
    before_px = [doc.render(i, 0.5).samples for i in range(2)]

    layers = _ocr(doc, [0, 1])
    assert all(layers.values())
    assert len(layers[0]) < 20_000  # text only: the scanned image is not copied
    doc.execute(AddTextLayer(layers))
    assert doc.search_page(0, "4471") and doc.search_page(1, "Quarterly")
    assert [doc.render(i, 0.5).samples for i in range(2)] == before_px  # looks the same

    doc.undo()
    assert [_keys(doc, i) for i in range(2)] == before_keys
    assert doc.search_page(0, "4471") == []
    doc.redo()
    assert doc.search_page(0, "4471")

    doc.save(tmp_path / "out.pdf")
    out = pymupdf.open(tmp_path / "out.pdf")
    assert "4471" in out[0].get_text()


def test_blank_page_gives_no_layer():
    doc = Document.new()
    doc.pdf.new_page()
    assert recognize(render_page(doc, 0, 100), "eng", TESSDATA) is None


def test_rotated_page_text_lands_on_the_words(tmp_path):
    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["Rotated invoice 4471"]))
    upright = _ocr(doc, [0])
    doc.execute(AddTextLayer(upright))
    expected = doc.search_page(0, "4471")[0]
    doc.undo()
    doc.execute(RotatePages([0], 90))
    doc.execute(AddTextLayer(_ocr(doc, [0])))
    hit = doc.search_page(0, "4471")[0]  # displayed coords: should match the rotated words
    rotated = pymupdf.Rect(expected) * doc.pdf[0].rotation_matrix
    assert abs(hit[0] - rotated.x0) < 4 and abs(hit[1] - rotated.y0) < 4


def test_shared_and_inherited_resources_are_not_modified(tmp_path):
    path = make_scanned_pdf(tmp_path / "scan.pdf", ["Alpha page", "Beta page"])
    doc = Document.open(path)
    pdf = doc.pdf
    # Make both pages share one indirect /Resources object (page 0's; so page 1 now
    # shows page 0's image too).
    kind, value = pdf.xref_get_key(pdf[0].xref, "Resources")
    shared = pdf.get_new_xref()
    pdf.update_object(shared, pdf.xref_object(int(value.split()[0])) if kind == "xref" else value)
    for i in range(2):
        pdf.xref_set_key(pdf[i].xref, "Resources", f"{shared} 0 R")
    shared_before = pdf.xref_object(shared)
    layers = _ocr(doc, [0])
    doc.execute(AddTextLayer(layers))
    assert pdf.xref_object(shared) == shared_before
    assert doc.search_page(0, "Alpha") and not doc.search_page(1, "Alpha")
    doc.undo()
    assert pdf.xref_get_key(pdf[0].xref, "Resources") == ("xref", f"{shared} 0 R")

    # Inherited from the page tree: move /Resources up to /Pages.
    pages_xref = int(pdf.xref_get_key(pdf[1].xref, "Parent")[1].split()[0])
    pdf.xref_set_key(pages_xref, "Resources", f"{shared} 0 R")
    pdf.xref_set_key(pdf[1].xref, "Resources", "null")
    doc.execute(AddTextLayer(_ocr(doc, [1])))
    assert pdf.xref_object(shared) == shared_before
    assert doc.search_page(1, "Alpha")
    doc.undo()
    assert pdf.xref_get_key(pdf[1].xref, "Resources")[0] == "null"
    assert doc.render(1, 0.3)  # still renders via inherited resources


def test_layer_follows_page_after_reorder(tmp_path):
    from pdfeditor.core import MovePages

    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["First sheet", "Second sheet"]))
    cmd = AddTextLayer(_ocr(doc, [0]))
    doc.execute(cmd)
    doc.execute(MovePages([0], 2))
    doc.undo()
    doc.undo()
    doc.execute(MovePages([0], 2))  # "First" is now page 2
    doc.execute(AddTextLayer(_ocr(doc, [1])))
    assert doc.search_page(1, "First")


def test_skip_pages_with_text(tmp_path):
    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["Scanned one", "Scanned two"]))
    doc.execute(AddTextLayer(_ocr(doc, [0])))
    assert pages_to_ocr(doc, [0, 1], skip_with_text=True) == [1]
    assert pages_to_ocr(doc, [0, 1], skip_with_text=False) == [0, 1]


def test_recognize_in_worker_process(tmp_path):
    doc = Document.open(make_scanned_pdf(tmp_path / "scan.pdf", ["Worker process text"]))
    image = render_page(doc, 0, 150)
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        data = pool.submit(recognize, image, "eng", TESSDATA).result(timeout=60)
    doc.execute(AddTextLayer({0: data}))
    assert doc.search_page(0, "Worker")


def test_remove_lines_keeps_letters():
    import numpy as np

    from pdfeditor.core.ocr import remove_lines

    img = np.full((400, 600), 255, np.uint8)
    img[100:103, 20:580] = 0  # thin horizontal rule
    img[20:380, 300:303] = 0  # thin vertical rule
    img[200:330, 50:80] = 0  # thick vertical stroke (a big letter)
    img[350:356, 50:70] = 0  # short dash
    out = remove_lines(img, 300)
    assert (out[100:103, 20:290] == 255).all() and (out[20:90, 300:303] == 255).all()
    assert (out[200:330, 50:80] == 0).all() and (out[350:356, 50:70] == 0).all()


def test_text_inside_ruled_table_is_recognized(tmp_path):
    """Tesseract skips ruled tables entirely unless the rules are removed first."""
    from pdfeditor.core import find_tables
    from tests.helpers import draw_table

    src = pymupdf.open()
    p = src.new_page()
    draw_table(p, [["Item", "Qty", "Price"], ["Paper", "10", "4.50"], ["Stapler", "1", "8.99"]])
    pix = p.get_pixmap(dpi=200)
    scan = pymupdf.open()
    scan.new_page().insert_image(scan[0].rect, pixmap=pix)
    doc = Document(scan)
    doc.execute(AddTextLayer(_ocr(doc, [0], dpi=300)))
    assert doc.search_page(0, "Stapler") and doc.search_page(0, "8.99")
    tables = find_tables(doc, [0], detect_unruled=True)
    assert tables and ["Paper", "10", "4.50"] in tables[0].rows
