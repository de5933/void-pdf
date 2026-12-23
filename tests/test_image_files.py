"""Image files as pages, and pictures placed on pages."""

import struct

import pymupdf
import pytest

from pdfeditor.core import Document, flatten_signatures
from pdfeditor.core.annotations import AddAnnotation, AnnotSpec, list_annotations, resize_annotation
from pdfeditor.core.image_files import (
    fit_page_size,
    images_to_pdf,
    is_image_file,
    natural_size,
    upright_image,
)
from pdfeditor.core.office import OPEN_FILTER, is_openable
from tests.test_signatures_export import SIG, assert_signature_drawn, pixel_at


def red_blue(w=400, h=200, dpi=None) -> pymupdf.Pixmap:
    """Left half red, right half blue."""
    row = b"\xff\x00\x00" * (w // 2) + b"\x00\x00\xff" * (w - w // 2)
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, row * h, 0)  # (set_rect is very slow on big pixmaps)
    if dpi:
        pix.set_dpi(dpi, dpi)
    return pix


def with_orientation(jpeg: bytes, orientation: int) -> bytes:
    """Add an EXIF block with the given orientation, as phone cameras do."""
    ifd = b"MM\x00\x2a\x00\x00\x00\x08" + struct.pack(">H", 1) + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + b"\0" * 4
    app1 = b"Exif\x00\x00" + ifd
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + jpeg[2:]


def test_suffixes_and_filter():
    assert is_image_file("scan.JPG") and is_image_file("a.tiff") and is_image_file("b.png")
    assert not is_image_file("a.pdf") and not is_image_file("a.docx")
    assert is_openable("photo.jpeg") and is_openable("x.pdf") and is_openable("y.docx")
    assert "*.png" in OPEN_FILTER.split(";;")[0] and "*.docx" in OPEN_FILTER.split(";;")[0]


def test_fit_page_size():
    assert fit_page_size(300, 150) == (300, 150)  # small: unchanged
    w, h = fit_page_size(4000, 3000)  # landscape photo -> landscape A4
    assert (round(w), round(h)) == (793, 595)
    w, h = fit_page_size(3000, 4000)
    assert (round(w), round(h)) == (595, 793)


def test_images_to_pdf_sizes_and_jpeg_passthrough(tmp_path):
    photo = red_blue(4000, 3000, dpi=72).tobytes("jpeg")
    (tmp_path / "photo.jpg").write_bytes(photo)
    (tmp_path / "small.png").write_bytes(red_blue(400, 200, dpi=144).tobytes("png"))
    pdf = images_to_pdf([tmp_path / "photo.jpg", tmp_path / "small.png"])
    assert pdf.page_count == 2
    assert (round(pdf[0].rect.width), round(pdf[0].rect.height)) == (793, 595)  # fitted to A4
    assert (pdf[1].rect.width, pdf[1].rect.height) == (200, 100)  # 400 px at 144 dpi
    xref = pdf[0].get_images(full=True)[0][0]
    assert pdf.xref_stream_raw(xref) == photo  # the JPEG itself, not re-compressed
    assert pixel_at(pdf, 0, 100, 300)[0] > 200 and pixel_at(pdf, 0, 700, 300)[2] > 200


@pytest.mark.parametrize("orientation, top_left", [(1, "red"), (3, "blue"), (6, "red"), (8, "blue")])
def test_phone_photo_orientation(orientation, top_left):
    data = with_orientation(red_blue().tobytes("jpeg"), orientation)
    pdf = images_to_pdf([("photo.jpg", data)])
    page = pdf[0]
    assert (page.rect.width > page.rect.height) == (orientation in (1, 3))
    r, _g, b = pixel_at(pdf, 0, 10, 10)
    assert (r > 200) if top_left == "red" else (b > 200)
    placed = pymupdf.Pixmap(upright_image(data, "photo.jpg"))
    assert (placed.width > placed.height) == (orientation in (1, 3))
    r, _g, b = placed.pixel(5, 5)[:3]
    assert (r > 200) if top_left == "red" else (b > 200)


def test_upright_image_unchanged_when_nothing_to_do():
    data = red_blue().tobytes("jpeg")
    assert upright_image(data, "a.jpg") is data
    assert upright_image(SIG, "sig.png") is SIG


def test_unreadable_image(tmp_path):
    (tmp_path / "bad.png").write_bytes(b"this is not a picture")
    with pytest.raises(ValueError, match="bad.png"):
        images_to_pdf([tmp_path / "bad.png"])


def test_natural_size():
    assert natural_size(red_blue(400, 200, dpi=144).tobytes("png")) == (200, 100)
    assert natural_size(red_blue(96, 48).tobytes("png")) == (72, 36)  # no dpi: 96


def test_place_image_annotation(pdf5):
    doc = Document.open(pdf5)
    cmd = AddAnnotation(doc.page_ids[0], AnnotSpec("image", rect=(100, 300, 260, 380), image=SIG))
    doc.execute(cmd)
    (a,) = list_annotations(doc, 0)
    assert a.is_image and not a.is_signature and a.keep_aspect and a.subtype == "Stamp"
    assert doc.history.undo_label == "Image"
    assert_signature_drawn(doc.pdf, 0, (100, 300, 260, 380))
    doc.execute(resize_annotation(doc.page_ids[0], a.nm, a.rect, (100, 300, 420, 460)))
    assert_signature_drawn(doc.pdf, 0, (100, 300, 420, 460))
    doc.undo()
    doc.undo()
    assert list_annotations(doc, 0) == []


def test_placed_jpeg_is_not_recompressed(pdf5, tmp_path):
    doc = Document.open(pdf5)
    jpeg = red_blue().tobytes("jpeg")
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("image", rect=(100, 100, 300, 200), image=jpeg)))
    out = doc.save(tmp_path / "out.pdf")
    with pymupdf.open(out) as pdf:
        annot = pdf[0].first_annot
        assert annot is not None
        streams = [pdf.xref_stream_raw(x) for x in range(1, pdf.xref_length()) if pdf.xref_is_stream(x)]
        assert jpeg in streams
        assert pixel_at(pdf, 0, 120, 150)[0] > 200 and pixel_at(pdf, 0, 280, 150)[2] > 200


def test_flatten_includes_placed_images(pdf5):
    doc = Document.open(pdf5)
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("image", rect=(100, 300, 260, 380), image=SIG)))
    pdf = pymupdf.open("pdf", doc.pdf.tobytes())
    assert flatten_signatures(pdf) == 1
    assert list(pdf[0].annots()) == []
    assert_signature_drawn(pdf, 0, (100, 300, 260, 380))


# ---- recognising text in one picture ----------------------------------------------

from pdfeditor.core import (  # noqa: E402
    AddTextLayer,
    FlattenAnnotation,
    MacroCommand,
    RotatePages,
    annotation_image,
    encode_image,
    image_at,
    recognize,
    render_region,
)
from tests.helpers import TESSDATA  # noqa: E402


def text_picture() -> bytes:
    src = pymupdf.open()
    page = src.new_page(width=400, height=120)
    page.insert_text((20, 70), "Hello Image 123", fontsize=32)
    return page.get_pixmap(dpi=150).tobytes("png")


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_recognize_placed_image(pdf5, rotation):
    doc = Document.open(pdf5)
    if rotation:
        doc.execute(RotatePages([0], rotation))
    rect = (100, 150, 500, 270)
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("image", rect=rect, image=text_picture())))
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("rect", rect=(10, 10, 50, 50))))
    image = [a for a in list_annotations(doc, 0) if a.is_image][0]
    before = doc.pdf[0].get_text()
    picture, region = render_region(doc, 0, image.rect)
    layer = recognize(picture, "eng", TESSDATA)
    assert layer is not None
    doc.execute(MacroCommand("Recognize Text in Image", [
        FlattenAnnotation(doc.page_ids[0], image.nm), AddTextLayer({0: layer}, regions={0: region})]))
    assert [a.subtype for a in list_annotations(doc, 0)] == ["Square"]  # image fixed in, others live
    page = doc.pdf[0]
    hit = page.search_for("Image 123")[0] * page.rotation_matrix  # where it shows on screen
    assert tuple(round(v) for v in hit) == pytest.approx((205, 197, 351, 227), abs=3)
    del page
    doc.undo()
    assert [a.subtype for a in list_annotations(doc, 0)] == ["Stamp", "Square"]
    assert doc.pdf[0].get_text() == before
    doc.redo()
    assert "Image 123" in doc.pdf[0].get_text()


def test_picture_hit_test_and_export(pdf5):
    doc = Document.open(pdf5)
    page = doc.pdf[1]
    photo = red_blue().tobytes("jpeg")
    page.insert_image(pymupdf.Rect(100, 100, 300, 200), stream=photo)
    del page
    assert image_at(doc, 1, (50, 50)) is None
    image, rect = image_at(doc, 1, (150, 150))
    assert rect == pytest.approx((100, 100, 300, 200))
    assert encode_image(doc, image) == (photo, "jpg")
    doc.execute(RotatePages([1], 90))
    _image, rect = image_at(doc, 1, (792 - 150, 150))
    assert rect == pytest.approx((592, 100, 692, 300))


def test_annotation_image(pdf5):
    doc = Document.open(pdf5)
    doc.execute(AddAnnotation(doc.page_ids[0], AnnotSpec("image", rect=(100, 300, 260, 380), image=SIG)))
    (a,) = list_annotations(doc, 0)
    data, ext = encode_image(doc, annotation_image(doc, 0, a.nm))
    pix = pymupdf.Pixmap(data)
    assert ext == "png" and (pix.width, pix.height, pix.alpha) == (80, 40, 1)
