import pymupdf
import pytest

from pdfeditor.core import (
    Document,
    RotatePages,
    SignatureStore,
    export_images,
    export_names,
    fit_signature,
    flatten_signatures,
)
from pdfeditor.core.annotations import (
    AddAnnotation,
    AnnotSpec,
    DeleteAnnotations,
    list_annotations,
    move_annotation,
    resize_annotation,
    restyle_annotation,
)


def make_signature_png(w=80, h=40) -> bytes:
    """Transparent image: red block top-left, blue stripe along the bottom."""
    data = bytearray()
    for y in range(h):
        for x in range(w):
            if x < w // 4 and y < h // 4:
                data += bytes((255, 0, 0, 255))
            elif y >= h - h // 4:
                data += bytes((0, 0, 255, 255))
            else:
                data += bytes((0, 0, 0, 0))
    return pymupdf.Pixmap(pymupdf.csRGB, w, h, bytes(data), 1).tobytes("png")


SIG = make_signature_png()


@pytest.fixture
def doc(pdf5) -> Document:
    return Document.open(pdf5)


def place(doc, index=0, rect=(100, 300, 260, 380)):
    cmd = AddAnnotation(doc.page_ids[index], AnnotSpec("signature", rect=rect, image=SIG))
    doc.execute(cmd)
    return cmd


def pixel_at(pdf_or_doc, index, x, y):
    pdf = pdf_or_doc.pdf if isinstance(pdf_or_doc, Document) else pdf_or_doc
    page = pdf[index]
    pix = page.get_pixmap(clip=(x - 0.5, y - 0.5, x + 0.5, y + 0.5), dpi=72)
    return pix.pixel(0, 0)


def assert_signature_drawn(pdf, index, rect):
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    tl = pixel_at(pdf, index, x0 + w * 0.1, y0 + h * 0.1)
    mid = pixel_at(pdf, index, x0 + w * 0.6, y0 + h * 0.45)
    bottom = pixel_at(pdf, index, x0 + w * 0.5, y1 - h * 0.1)
    assert tl[0] > 200 and tl[2] < 80, f"top-left should be red, got {tl}"
    assert bottom[2] > 200 and bottom[0] < 80, f"bottom should be blue, got {bottom}"
    assert mid[0] > 200 and mid[1] > 200 and mid[2] > 200, f"transparent area should show the page, got {mid}"


def test_signature_is_transparent_and_upright(doc):
    place(doc)
    (info,) = list_annotations(doc, 0)
    assert info.subtype == "Stamp" and info.is_signature and info.keep_aspect
    assert info.rect == pytest.approx((100, 300, 260, 380), abs=0.5)
    assert_signature_drawn(doc, 0, info.rect)


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_signature_upright_on_rotated_pages(doc, rotation):
    doc.execute(RotatePages([0], rotation))
    place(doc, rect=(100, 150, 260, 230))
    (info,) = list_annotations(doc, 0)
    assert info.rect == pytest.approx((100, 150, 260, 230), abs=0.5)
    assert_signature_drawn(doc, 0, info.rect)


def test_signature_round_trip(doc, tmp_path):
    place(doc)
    out = doc.save(tmp_path / "signed.pdf")
    with pymupdf.open(out) as d:
        page = d[0]
        (a,) = page.annots()
        assert a.type[1] == "Stamp"
        assert a.info["id"].startswith("pdfed-sig-")
        del a, page
        assert_signature_drawn(d, 0, (100, 300, 260, 380))


def test_move_resize_delete_signature(doc):
    cmd = place(doc)
    pid = doc.page_ids[0]
    doc.execute(move_annotation(pid, cmd.nm, 40, 20))
    (info,) = list_annotations(doc, 0)
    assert info.rect == pytest.approx((140, 320, 300, 400), abs=0.5)
    assert_signature_drawn(doc, 0, info.rect)
    doc.execute(resize_annotation(pid, cmd.nm, info.rect, (140, 320, 460, 480)))
    (info,) = list_annotations(doc, 0)
    assert info.rect == pytest.approx((140, 320, 460, 480), abs=0.5)
    assert_signature_drawn(doc, 0, info.rect)  # resize must not regenerate it as a text stamp
    doc.execute(DeleteAnnotations([(pid, cmd.nm)]))
    assert list_annotations(doc, 0) == []
    doc.undo()
    doc.undo()
    doc.undo()
    assert_signature_drawn(doc, 0, (100, 300, 260, 380))


def test_restyle_signature_rejected(doc):
    cmd = place(doc)
    with pytest.raises(ValueError):
        doc.execute(restyle_annotation(doc.page_ids[0], cmd.nm, color=(1, 0, 0)))
    assert doc.history.undo_label == "Signature"


def test_flatten_on_save_keeps_other_annotations(doc, tmp_path):
    place(doc)
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("rect", rect=(300, 500, 400, 600))))
    doc.execute(AddAnnotation(doc.page_ids[2], AnnotSpec("ellipse", rect=(300, 500, 400, 600))))
    out = doc.save(tmp_path / "flat.pdf", flatten_signatures=True)
    with pymupdf.open(out) as d:
        p0, p2 = d[0], d[2]
        assert [a.type[1] for a in p0.annots()] == ["Square"]
        assert [a.type[1] for a in p2.annots()] == ["Circle"]
        del p0, p2
        assert_signature_drawn(d, 0, (100, 300, 260, 380))  # now part of the page content
        page = d[0]
        pix = page.get_pixmap(clip=(100, 300, 260, 380), annots=False)
        del page
        assert pix.pixel(10, 10)[0] > 200  # drawn even with annotations hidden
    # The open document still has a movable signature.
    assert [a.subtype for a in list_annotations(doc, 0)] == ["Stamp", "Square"]


def test_flatten_rotated_page(doc, tmp_path):
    doc.execute(RotatePages([0], 90))
    place(doc, rect=(100, 150, 260, 230))
    out = doc.save(tmp_path / "flat.pdf", flatten_signatures=True)
    with pymupdf.open(out) as d:
        page = d[0]
        assert list(page.annots()) == []
        del page
        assert_signature_drawn(d, 0, (100, 150, 260, 230))


def test_flatten_without_signatures_is_noop():
    d = pymupdf.open()
    page = d.new_page()
    page.add_rect_annot((10, 10, 50, 50))
    del page
    assert flatten_signatures(d) == 0
    page = d[0]
    assert len(list(page.annots())) == 1


def test_store(tmp_path):
    store = SignatureStore(tmp_path / "sigs")
    a = store.add(SIG)
    b = store.add(SIG)
    assert set(store.list()) == {a, b}
    assert pymupdf.Pixmap(a.read_bytes()).alpha  # transparency kept
    store.delete(a)
    assert store.list() == [b]
    with pytest.raises(ValueError):
        store.add(b"not an image")
    with pytest.raises(ValueError):
        store.delete(tmp_path / "elsewhere.png")


def test_fit_signature():
    rect = fit_signature(SIG, (100, 100), width=160)
    assert rect == pytest.approx((20, 60, 180, 140))  # 2:1 image
    assert fit_signature(SIG, (5, 5), width=160, bounds=(612, 792))[:2] == (0, 0)


def test_export_png_and_jpeg(doc, tmp_path):
    from pdfeditor.core.annotations import AnnotSpec as Spec

    doc.execute(AddAnnotation(doc.page_ids[1], Spec("rect", rect=(0, 0, 300, 300))))
    paths = export_images(doc, [1, 3], tmp_path / "png", "five", fmt="png", dpi=72)
    assert [p.name for p in paths] == ["five_p2.png", "five_p4.png"]
    pix = pymupdf.Pixmap(str(paths[0]))
    assert (pix.width, pix.height) == (612, 792)
    jpgs = export_images(doc, [0], tmp_path / "jpg", "five", fmt="jpg", dpi=144, jpeg_quality=80)
    assert jpgs[0].read_bytes()[:3] == b"\xff\xd8\xff"
    assert pymupdf.Pixmap(str(jpgs[0])).width == 1224


def test_export_names_pad_and_validation(doc, tmp_path):
    assert export_names("doc", [0, 9, 119], "jpeg") == ["doc_p001.jpg", "doc_p010.jpg", "doc_p120.jpg"]
    with pytest.raises(ValueError):
        export_images(doc, [0], tmp_path, "x", fmt="gif")
    with pytest.raises(ValueError):
        export_images(doc, [0], tmp_path, "x", dpi=5000)


def test_export_cancel(doc, tmp_path):
    paths = export_images(doc, [0, 1, 2], tmp_path, "x", dpi=36, progress=lambda n: n < 2)
    assert len(paths) == 2
