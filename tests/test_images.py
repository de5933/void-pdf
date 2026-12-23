import pymupdf
import pytest

from pdfeditor.core import Document, extract_images, list_images


@pytest.fixture
def pictures_pdf(tmp_path):
    d = pymupdf.open()
    p = d.new_page()
    photo = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 300, 200), False)
    photo.set_rect(photo.irect, (200, 50, 50))
    jpeg = photo.tobytes("jpeg")
    p.insert_image(pymupdf.Rect(50, 50, 350, 250), stream=jpeg)
    alpha = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), True)
    alpha.set_rect(alpha.irect, (0, 0, 255, 128))
    p.insert_image(pymupdf.Rect(50, 300, 150, 400), stream=alpha.tobytes("png"))
    cmyk = pymupdf.Pixmap(pymupdf.csCMYK, pymupdf.IRect(0, 0, 80, 80), False)
    cmyk.set_rect(cmyk.irect, (0, 255, 255, 0))
    p.insert_image(pymupdf.Rect(200, 300, 280, 380), pixmap=cmyk)
    p.insert_image(pymupdf.Rect(400, 50, 405, 55), pixmap=pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False))
    d.new_page().insert_text((72, 72), "No pictures here")
    d.new_page().insert_image(pymupdf.Rect(50, 50, 350, 250), stream=jpeg)  # the logo again
    path = tmp_path / "pictures.pdf"
    d.save(path, garbage=3, deflate=True)
    return path, jpeg


def test_list_images(pictures_pdf):
    doc = Document.open(pictures_pdf[0])
    found = list_images(doc, range(3))
    assert [(i.page, i.width, i.height) for i in found] == [(0, 300, 200), (0, 100, 100), (0, 80, 80), (0, 8, 8)]
    assert len(list_images(doc, range(3), once=False)) == 5
    assert len(list_images(doc, range(3), min_size=16)) == 3
    assert [i.page for i in list_images(doc, [2])] == [2]


def test_extract_original_formats(pictures_pdf, tmp_path):
    path, jpeg = pictures_pdf
    doc = Document.open(path)
    out = tmp_path / "out"
    files = extract_images(doc, list_images(doc, range(3), min_size=16), out, "pictures")
    assert [f.name for f in files] == ["pictures_p1_1.jpg", "pictures_p1_2.png", "pictures_p1_3.png"]
    assert files[0].read_bytes() == jpeg  # JPEG saved untouched
    with_alpha = pymupdf.Pixmap(str(files[1]))
    assert with_alpha.alpha and with_alpha.pixel(10, 10)[3] == 128
    cmyk = pymupdf.Pixmap(str(files[2]))
    assert cmyk.n == 3 and cmyk.pixel(5, 5)[0] > 200 and cmyk.pixel(5, 5)[1] < 100  # red, as RGB


def test_extract_png_only_and_stop(pictures_pdf, tmp_path):
    doc = Document.open(pictures_pdf[0])
    images = list_images(doc, range(3))
    files = extract_images(doc, images, tmp_path, "x", png_only=True, progress=lambda n: n < 2)
    assert [f.suffix for f in files] == [".png", ".png"]
