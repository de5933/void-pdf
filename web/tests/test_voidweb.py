"""The browser bridge, run with ordinary CPython (no browser or Pyodide needed)."""

import io
import sys
import zipfile
from pathlib import Path

import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py"))

import voidweb  # noqa: E402

from tests.helpers import make_pdf  # noqa: E402


def call(method, *args):
    r = voidweb.dispatch(method, list(args))
    assert "ok" in r, r["error"].get("trace") or r["error"]
    return r["ok"]


def error(method, *args):
    return voidweb.dispatch(method, list(args))["error"]


def text(data: bytes) -> str:
    with pymupdf.open("pdf", data) as d:
        return "\n".join(p.get_text() for p in d)


def png(w=60, h=30) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h))
    pix.set_rect(pix.irect, (200, 30, 30))
    return pix.tobytes("png")


@pytest.fixture
def pdf_bytes(tmp_path):
    return make_pdf(tmp_path / "x.pdf", 5).read_bytes()


@pytest.fixture
def st(pdf_bytes):
    s = call("open_file", "five.pdf", memoryview(pdf_bytes))
    yield s
    call("close", s["doc"])


def test_open_render_info(st):
    assert st["name"] == "five.pdf" and len(st["pages"]) == 5 and not st["dirty"]
    d, pid = st["doc"], st["pages"][0][0]
    r = call("render", d, pid, 0.5)
    assert len(r["rgb"]) == r["stride"] * r["height"]
    info = call("page_info", d, pid)
    n = len(info["chars"])
    assert "".join(info["chars"]).startswith("Page 1")
    assert len(info["boxes"]) == n * 8 * 4 and len(info["lines"]) == n * 4


def test_save_only_becomes_clean_when_confirmed(st):
    d, pid = st["doc"], st["pages"][0][0]
    s = call("annotate", d, pid, {"kind": "rect", "rect": [10, 10, 90, 60], "style": {"color": [1, 0, 0], "width": 2}})
    assert s["dirty"] and s["undo"] == "Rectangle"
    assert s["pages"][0][1] != st["pages"][0][1]
    data = call("save", d)
    assert call("state", d)["dirty"]
    s = call("mark_saved", d, "renamed.pdf")
    assert not s["dirty"] and s["name"] == "renamed.pdf"
    with pymupdf.open("pdf", data) as pdf:
        assert [a.type[1] for a in pdf[0].annots()] == ["Square"]


def test_annotation_edit_and_undo(st):
    d, pid = st["doc"], st["pages"][1][0]
    nm = call("annotate", d, pid, {"kind": "textbox", "rect": [50, 200, 250, 240], "text": "hi"})["created"]
    call("move_annot", d, pid, nm, 10, 5)
    call("set_annot_text", d, pid, nm, "hello")
    a = call("page_info", d, pid)["annots"][0]
    assert a["contents"] == "hello" and a["rect"][0] == pytest.approx(60, abs=1)
    for _ in range(3):
        s = call("undo", d)
    assert s["undo"] is None and not s["dirty"] and call("page_info", d, pid)["annots"] == []


def test_place_picture_and_read_it_back(st):
    d, pid = st["doc"], st["pages"][0][0]
    img = call("prepare_image", "a.png", png())
    assert img["aspect"] == pytest.approx(2)
    nm = call("annotate", d, pid, {"kind": "image", "rect": [100, 300, 200, 350], "image": img["data"]})["created"]
    assert call("picture_data", d, pid, 0, 0, nm)["data"][:4] == b"\x89PNG"
    assert call("prepare_signature", png())[:4] == b"\x89PNG"


def test_pages(st, pdf_bytes):
    d = st["doc"]
    ids = [p[0] for p in st["pages"]]
    s = call("move_pages", d, [ids[0]], 5)
    assert [p[0] for p in s["pages"]] == ids[1:] + ids[:1]
    s = call("rotate_pages", d, [ids[0]], 90)
    assert s["pages"][-1][2:4] == [792, 612]
    s = call("delete_pages", d, ids[1:3])
    assert len(s["pages"]) == 3
    s = call("insert_blank", d, 1)
    s = call("insert_files", d, 0, [{"name": "a.pdf", "data": pdf_bytes}, {"name": "b.png", "data": png()}])
    assert len(s["pages"]) == 10
    s = call("undo", d)
    assert len(s["pages"]) == 4
    with pymupdf.open("pdf", call("extract", d, [ids[3]])) as out:
        assert out.page_count == 1 and "Page 4" in out[0].get_text()


def test_split_merge_and_ranges(st, pdf_bytes):
    d = st["doc"]
    r = call("split", d, "ranges", "1-2, 3-")
    assert r["name"] == "five_split.zip"
    assert zipfile.ZipFile(io.BytesIO(r["data"])).namelist() == ["five_p1-2.pdf", "five_p3-5.pdf"]
    assert "outside" in error("split", d, "ranges", "9")["message"]
    assert call("parse_pages", d, "2, 4-5") == [st["pages"][i][0] for i in (1, 3, 4)]
    m = call("merge", [{"name": "a.pdf", "data": pdf_bytes}, {"name": "b.pdf", "data": pdf_bytes}])
    assert len(m["pages"]) == 10 and m["dirty"] and m["name"] == "Merged.pdf"
    assert [b["title"] for b in call("get_bookmarks", m["doc"])] == ["a", "b"]
    call("close", m["doc"])


def test_passwords(tmp_path, st):
    src = pymupdf.open()
    src.new_page().insert_text((72, 72), "secret")
    data = src.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    e = error("open_file", "s.pdf", data)
    assert e["kind"] == "password" and not e["wrong"]
    assert error("open_file", "s.pdf", data, "no")["wrong"]
    s = call("open_file", "s.pdf", data, "pw")
    with pymupdf.open("pdf", call("save", s["doc"])) as again:
        assert again.needs_pass  # stays protected
    e = error("insert_files", st["doc"], 0, [{"name": "p.png", "data": png()}, {"name": "s.pdf", "data": data}])
    assert e["kind"] == "password" and e["file"] == 1
    call("close", s["doc"])


def test_unreadable_file_is_a_user_error():
    assert error("open_file", "junk.pdf", b"not a pdf")["kind"] == "user"
    assert error("open_file", "junk.png", b"not a png")["kind"] == "user"


def test_labels_and_bookmarks(st):
    d = st["doc"]
    ids = [p[0] for p in st["pages"]]
    s = call("set_labels", d, [{"start": 0, "style": "r", "prefix": "", "first": 1},
                               {"start": 2, "style": "D", "prefix": "", "first": 1}])
    assert [p[4] for p in s["pages"]] == ["i", "ii", "1", "2", "3"]
    assert call("find_page", d, "ii") == ids[1] and call("find_page", d, "zz") is None
    call("set_bookmarks", d, [{"title": "One", "page": ids[0], "y": 40,
                               "children": [{"title": "Sub", "page": ids[2], "y": 0}]}])
    tree = call("get_bookmarks", d)
    assert tree[0]["title"] == "One" and tree[0]["children"][0]["page"] == ids[2]
    tree[0]["title"] = "Uno"
    call("set_bookmarks", d, tree)
    again = call("get_bookmarks", d)
    assert again[0]["title"] == "Uno" and again[0]["y"] == pytest.approx(tree[0]["y"])


def test_redaction_removes_text(st):
    d = st["doc"]
    assert call("mark_text", d, "nowhere")["count"] == 0
    assert call("mark_text", d, "quick")["count"] == 5
    call("mark_redactions", d, st["pages"][0][0], [[60, 40, 300, 90]])
    assert call("count_redactions", d) == [6, 5]
    call("apply_redactions", d)
    out = text(call("save", d))
    assert "quick" not in out and "Page 1" not in out and "Page 2" in out


def test_stamps(st):
    d = st["doc"]
    style = {"family": "Helvetica", "bold": False, "size": 10, "color": [0, 0, 0], "opacity": 1}
    call("add_watermark", d, None, {"text": "DRAFT", "style": {**style, "size": 0}, "angle": 45, "behind": False})
    call("add_header_footer", d, None, {
        "texts": {"br": "{bates}", "tl": "{file}"}, "style": style, "marginX": 36, "marginY": 28,
        "prefix": "C-", "suffix": "", "start": 7, "digits": 4, "dateFormat": "%d/%m/%Y"})
    out = text(call("save", d))
    assert "C-0011" in out and "five.pdf" in out
    call("remove_stamps", d, None, ["HeaderFooter", "Watermark"])
    assert "C-0011" not in text(call("save", d))


def test_edit_content(st):
    d, pid = st["doc"], st["pages"][0][0]
    b = next(b for b in call("content_info", d, pid)["blocks"] if "quick" in b["text"])
    call("replace_text", d, pid, b["number"], b["text"], "A slow turtle.")
    assert "slow turtle" in text(call("save", d))
    assert "changed" in error("replace_text", d, pid, b["number"], b["text"], "x")["message"]


def test_edit_picture():
    src = pymupdf.open()
    src.new_page().insert_image((100, 100, 200, 150), stream=png())
    s = call("open_file", "p.pdf", src.tobytes())
    d, pid = s["doc"], s["pages"][0][0]
    u = call("content_info", d, pid)["images"][0]
    call("transform_picture", d, pid, u["name"], u["occurrence"], [200, 200, 400, 300])
    assert call("picture_at", d, pid, 300, 250) == pytest.approx([200, 200, 400, 300], abs=0.5)
    call("replace_picture", d, pid, u["name"], u["occurrence"], "n.png", png(30, 30))
    assert call("picture_data", d, pid, 300, 250)["name"] == "p_p1_image.png"
    u = call("content_info", d, pid)["images"][0]
    call("delete_picture", d, pid, u["name"], u["occurrence"])
    assert call("content_info", d, pid)["images"] == []
    call("close", d)


def test_form_field():
    src = pymupdf.open()
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect = "name", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(50, 50, 250, 75)
    src.new_page().add_widget(w)
    s = call("open_file", "f.pdf", src.tobytes())
    assert s["forms"]
    d, pid = s["doc"], s["pages"][0][0]
    call("set_field", d, pid, 0, "Ada")
    assert call("page_info", d, pid)["fields"][0]["value"] == "Ada"
    with pymupdf.open("pdf", call("save", d, False, True)) as flat:
        assert not flat[0].first_widget and "Ada" in flat[0].get_text()
    call("close", d)


def _scan() -> bytes:
    src = pymupdf.open()
    p = src.new_page()
    p.insert_text((72, 120), "Scanned words", fontsize=20)
    pix = p.get_pixmap(dpi=100)
    out = pymupdf.open()
    out.new_page().insert_image(p.rect, pixmap=pix)
    return out.tobytes()


def _layer(w=595, h=842) -> bytes:
    """What Tesseract returns: a page with only invisible text."""
    out = pymupdf.open()
    out.new_page(width=w, height=h).insert_text((72, 120), "Scanned words", fontsize=20, render_mode=3)
    return out.tobytes()


def test_ocr_layer():
    s = call("open_file", "scan.pdf", _scan())
    d, pid = s["doc"], s["pages"][0][0]
    assert s["scanned"] and call("pages_without_text", d, [pid]) == [pid]
    assert call("ocr_page", d, pid, 100)[:4] == b"\x89PNG"
    empty = pymupdf.open()
    empty.new_page()
    assert call("ocr_apply", d, [[pid, empty.tobytes()]])["count"] == 0
    assert call("ocr_apply", d, [[pid, _layer()]])["count"] == 1
    assert call("search", d, "scanned", [pid])[0][0] == pid
    call("undo", d)
    assert call("search", d, "scanned", [pid]) == []
    r = call("ocr_region", d, pid, [50, 80, 300, 200], 100)
    assert call("ocr_apply_region", d, pid, _layer(), r["region"])["words"] == ["Scanned", "words"]
    call("close", d)


def test_conversions(st):
    snap = call("snapshot", st["doc"])
    seen = []
    voidweb.progress = seen.append
    r = call("to_images", snap, [0, 1], "five", "png", 50)
    assert r["name"] == "five_pages.zip" and r["count"] == 2 and seen
    assert "No tables" in error("to_excel", snap, [0], "five", False, False, True)["message"]
    assert "no pictures" in error("to_embedded_images", snap, [0], "five", False, True, 0)["message"]


def test_word(st):
    docx = pytest.importorskip("docx")
    pytest.importorskip("pdf2docx")
    r = call("to_word", call("snapshot", st["doc"]), [0], "five", True)
    assert "Page 1" in "\n".join(p.text for p in docx.Document(io.BytesIO(r["data"])).paragraphs)
