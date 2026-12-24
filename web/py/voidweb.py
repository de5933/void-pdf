"""The browser app's door into pdfeditor.core.

Runs inside a Web Worker under Pyodide. The page calls `dispatch(method, args)`; arguments
and results are plain data (dicts, lists, strings, numbers, bytes), so nothing here depends
on Pyodide and the whole module is tested with ordinary CPython (web/tests).

Pages are always addressed by the Document's stable page ids, never by index, so a request
queued behind a page move or delete still hits the page the user meant.
"""

from __future__ import annotations

import array
import io
import itertools
import os
import sys
import tempfile
import traceback
import zipfile
from pathlib import Path
from typing import Any, Callable

import pymupdf

from pdfeditor.core import (
    AddAnnotation,
    AddTextLayer,
    AnnotSpec,
    AnnotStyle,
    Command,
    DeleteAnnotations,
    DeletePages,
    Document,
    DocumentError,
    FlattenAnnotation,
    InsertBlankPage,
    InsertPages,
    MacroCommand,
    MovePages,
    PageImage,
    PasswordRequired,
    RotatePages,
    SetFieldValue,
    TextLayout,
    annotation_image,
    encode_image,
    every_n_pages,
    export_images,
    extract_images,
    extract_pages,
    find_tables,
    has_form_fields,
    image_at,
    list_annotations,
    list_fields,
    list_images,
    looks_scanned,
    merge_documents,
    move_annotation,
    one_per_page,
    parse_ranges,
    render_page,
    render_region,
    resize_annotation,
    restyle_annotation,
    set_annotation_text,
    split_document,
    write_xlsx,
)
from pdfeditor.core.bookmarks import Bookmark, SetBookmarks, new_bookmark, read_bookmarks
from pdfeditor.core.content_edit import (
    DeleteImage,
    ReplaceImage,
    ReplaceTextBlock,
    TransformImage,
    image_uses,
    text_blocks,
)
from pdfeditor.core.image_files import images_to_pdf, is_image_file, natural_size, upright_image
from pdfeditor.core.ocr import _grayscale, page_has_text, remove_lines
from pdfeditor.core.page_labels import LabelRange, SetPageLabels, find_label, get_label_ranges
from pdfeditor.core.redaction import ApplyRedactions, mark_areas, redaction_counts, search_areas
from pdfeditor.core.stamps import (
    AddHeaderFooter,
    AddWatermark,
    HeaderFooter,
    RemoveStamps,
    TextStyle,
    Watermark,
)

if sys.platform == "emscripten":
    # Emscripten's made-up account ("web_user") would become every comment's author.
    for _name in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        os.environ.pop(_name, None)


class NeedPassword(Exception):
    """An encrypted file: `file` is its position in the list of files being read."""

    def __init__(self, name: str, file: int = 0, wrong: bool = False) -> None:
        super().__init__(name)
        self.name, self.file, self.wrong = name, file, wrong


progress: Callable[[float], None] = lambda fraction: None  # replaced by the worker

_docs: dict[int, Document] = {}
_marks: dict[int, dict[int, Bookmark]] = {}  # doc -> bookmark id -> the bookmark it stood for
_doc_ids = itertools.count(1)
_mark_ids = itertools.count(1)


# ---- helpers ------------------------------------------------------------------------


def _doc(d: int) -> Document:
    return _docs[d]


def _indices(doc: Document, pages: list[int] | None) -> list[int]:
    if pages is None:
        return list(range(doc.page_count))
    return sorted(doc.index_of(p) for p in pages)


def _state(d: int, **extra: Any) -> dict:
    """What the page needs to redraw after any change."""
    doc = _docs[d]
    h = doc.history
    pages = []
    for i in range(doc.page_count):
        pid, rev = doc.page_key(i)
        w, ht = doc.page_size(i)
        pages.append([pid, rev, w, ht, doc.page_label(i)])
    return {"doc": d, "name": doc.display_name, "pages": pages, "dirty": doc.is_dirty,
            "undo": h.undo_label if h.can_undo else None, "redo": h.redo_label if h.can_redo else None, **extra}


def _run(d: int, cmd: Command, **extra: Any) -> dict:
    _docs[d].execute(cmd)
    return _state(d, **extra)


def _add(doc: Document, **extra: Any) -> dict:
    d = next(_doc_ids)
    _docs[d] = doc
    return _state(d, forms=has_form_fields(doc), scanned=looks_scanned(doc), repaired=doc.repaired,
                  showBookmarks=doc.pdf.pagemode == "UseOutlines", **extra)


def _spec(s: dict) -> AnnotSpec:
    st = s.get("style") or {}
    return AnnotSpec(
        s["kind"],
        AnnotStyle(tuple(st.get("color", (1.0, 0.0, 0.0))), float(st.get("width", 2)),
                   float(st.get("opacity", 1)), float(st.get("fontsize", 12))),
        rect=tuple(s["rect"]) if s.get("rect") else None,
        rects=[tuple(r) for r in s.get("rects") or []],
        paths=[[tuple(p) for p in path] for path in s.get("paths") or []],
        text=s.get("text") or "",
        image=s.get("image"),
    )


def _text_style(s: dict) -> TextStyle:
    return TextStyle(s["family"], bool(s["bold"]), float(s["size"]), tuple(s["color"]), float(s["opacity"]))


def _source(f: dict, position: int) -> pymupdf.Document:
    """A PDF or picture file, given as {name, data, password?}, as a PDF."""
    name, data = f["name"], f["data"]
    if is_image_file(name):
        return images_to_pdf([(name, data)])
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # PyMuPDF raises various types for unreadable files
        raise DocumentError(f"Cannot open {name}: {e}") from e
    password = f.get("password")
    if pdf.needs_pass and not (password and pdf.authenticate(password)):
        raise NeedPassword(name, position, wrong=bool(password))
    if not pdf.page_count:
        raise DocumentError(f"Cannot open {name}: it has no readable pages")
    return pdf


def _collect(paths: list[Path], zip_name: str) -> dict:
    """Written files as one download: the file itself, or a zip of several."""
    if len(paths) == 1:
        return {"name": paths[0].name, "data": paths[0].read_bytes(), "count": 1}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, p.name)
    return {"name": zip_name, "data": buf.getvalue(), "count": len(paths)}


# ---- opening, saving ----------------------------------------------------------------


def open_file(name: str, data: bytes, password: str | None = None) -> dict:
    if is_image_file(name):
        return _add(Document(images_to_pdf([(name, data)]), modified=True, name_hint=Path(name).stem + ".pdf"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / Path(name).name
        path.write_bytes(data)
        try:
            doc = Document.open(path, password)
        except PasswordRequired as e:
            raise NeedPassword(name, wrong=bool(password)) from e
    return _add(doc)


def close(d: int) -> None:
    _docs.pop(d).close()
    _marks.pop(d, None)


def state(d: int) -> dict:
    return _state(d)


def save(d: int, flatten_signatures: bool = False, flatten_forms: bool = False) -> bytes:
    """The file's bytes. The page calls mark_saved() once they are safely written."""
    with tempfile.TemporaryDirectory() as tmp:
        return _doc(d).save_copy(Path(tmp) / "out.pdf", flatten_signatures, flatten_forms).read_bytes()


def mark_saved(d: int, name: str) -> dict:
    doc = _doc(d)
    doc.path = Path(name)
    doc.history.set_clean()
    return _state(d)


def snapshot(d: int) -> bytes:
    """The document as it is now, unencrypted, for a conversion worker."""
    return _doc(d).pdf.tobytes(garbage=0)


# ---- viewing ------------------------------------------------------------------------


def render(d: int, page: int, scale: float, clip: list[float] | None = None) -> dict:
    doc = _doc(d)
    index = doc.index_of(page)
    rev = doc.page_key(index)[1]
    img = doc.render(index, scale, tuple(clip) if clip else None)
    return {"width": img.width, "height": img.height, "stride": img.stride, "rgb": img.samples, "rev": rev}


def page_info(d: int, page: int) -> dict:
    """Everything the page view needs for hit-testing without another round trip."""
    doc = _doc(d)
    index = doc.index_of(page)
    chars = TextLayout(doc, index).chars
    return {
        "rev": doc.page_key(index)[1],
        "annots": [{"nm": a.nm, "subtype": a.subtype, "rect": list(a.rect), "contents": a.contents,
                    "paths": [[list(p) for p in path] for path in a.paths], "resizable": a.resizable,
                    "textEditable": a.text_editable, "keepAspect": a.keep_aspect,
                    "picture": a.is_image or a.is_signature, "placedImage": a.is_image}
                   for a in list_annotations(doc, index)],
        "fields": [{"ordinal": f.ordinal, "name": f.name, "kind": f.kind, "rect": list(f.rect), "value": f.value,
                    "checked": f.checked, "options": [list(o) for o in f.options], "fillable": f.fillable,
                    "multiline": f.multiline, "password": f.password, "editable": f.editable_choice,
                    "maxLen": f.max_len, "fontsize": f.fontsize}
                   for f in list_fields(doc, index)],
        "chars": [c.c for c in chars],
        # Per character: displayed rect, then unrotated rect (both x0 y0 x1 y1), as float32.
        "boxes": array.array("f", (v for c in chars for v in (*c.rect, *c.hit))).tobytes(),
        "lines": array.array("i", (c.line for c in chars)).tobytes(),
        "derotate": list(doc.pdf[index].derotation_matrix),
    }


def content_info(d: int, page: int) -> dict:
    """Editable pictures and paragraphs, for the Edit Content tool."""
    doc = _doc(d)
    index = doc.index_of(page)
    rotation = doc.pdf[index].rotation
    return {
        "rev": doc.page_key(index)[1],
        "images": [{"name": u.name, "occurrence": u.occurrence, "rect": list(u.rect)}
                   for u in image_uses(doc, index)],
        "blocks": [{"number": b.number, "rect": list(b.rect), "text": b.text, "size": b.size, "color": list(b.color),
                    "bold": b.bold, "italic": b.italic, "serif": b.serif, "mono": b.mono,
                    "sideways": bool((b.angle + rotation) % 180)}
                   for b in text_blocks(doc, index)],
    }


def search(d: int, text: str, pages: list[int]) -> list:
    """[[page id, [rect, ...]], ...] for the given pages that have a hit."""
    doc = _doc(d)
    out = []
    for p in pages:
        hits = doc.search_page(doc.index_of(p), text)
        if hits:
            out.append([p, [list(r) for r in hits]])
    return out


def find_page(d: int, text: str) -> int | None:
    """Page id for a page label or number typed by the user."""
    doc = _doc(d)
    index = find_label(doc, text)
    return None if index is None else doc.page_ids[index]


# ---- undo ---------------------------------------------------------------------------


def undo(d: int) -> dict:
    _doc(d).undo()
    return _state(d)


def redo(d: int) -> dict:
    _doc(d).redo()
    return _state(d)


# ---- annotations --------------------------------------------------------------------


def annotate(d: int, page: int, spec: dict) -> dict:
    cmd = AddAnnotation(page, _spec(spec))
    _doc(d).execute(cmd)
    return _state(d, created=cmd.nm)


def delete_annotation(d: int, page: int, nm: str) -> dict:
    return _run(d, DeleteAnnotations([(page, nm)]))


def move_annot(d: int, page: int, nm: str, dx: float, dy: float) -> dict:
    return _run(d, move_annotation(page, nm, dx, dy))


def resize_annot(d: int, page: int, nm: str, old: list[float], new: list[float]) -> dict:
    return _run(d, resize_annotation(page, nm, tuple(old), tuple(new)))


def restyle_annot(d: int, page: int, nm: str, color: list[float] | None = None, width: float | None = None) -> dict:
    return _run(d, restyle_annotation(page, nm, tuple(color) if color else None, width))


def set_annot_text(d: int, page: int, nm: str, text: str) -> dict:
    return _run(d, set_annotation_text(page, nm, text))


def prepare_image(name: str, data: bytes) -> dict:
    """A picture ready to place: upright, with its natural width in points."""
    data = upright_image(data, name)
    pix = pymupdf.Pixmap(data)
    return {"data": data, "aspect": pix.width / pix.height, "width": natural_size(data)[0]}


def prepare_signature(data: bytes) -> bytes:
    """Any readable picture as PNG, keeping transparency (as the desktop signature store)."""
    try:
        pix = pymupdf.Pixmap(data)
    except Exception as e:
        raise ValueError(f"Not a readable image: {e}") from e
    if pix.colorspace is None or pix.colorspace.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return pix.tobytes("png")


# ---- form fields --------------------------------------------------------------------


def set_field(d: int, page: int, ordinal: int, value: str | bool) -> dict:
    return _run(d, SetFieldValue(page, ordinal, value))


# ---- redaction ----------------------------------------------------------------------


def mark_redactions(d: int, page: int, rects: list[list[float]]) -> dict:
    doc = _doc(d)
    index = doc.index_of(page)
    return _run(d, mark_areas(doc, [(index, tuple(r)) for r in rects]))


def mark_text(d: int, text: str) -> dict:
    doc = _doc(d)
    areas = search_areas(doc, text)
    if not areas:
        return _state(d, count=0)
    return _run(d, mark_areas(doc, areas), count=len(areas))


def count_redactions(d: int) -> list[int]:
    """[marks, pages]"""
    counts = redaction_counts(_doc(d))
    return [sum(counts.values()), len(counts)]


def apply_redactions(d: int) -> dict:
    doc = _doc(d)
    ids = doc.page_ids
    return _run(d, ApplyRedactions([ids[i] for i in redaction_counts(doc)]))


# ---- pages --------------------------------------------------------------------------


def move_pages(d: int, pages: list[int], dest: int) -> dict:
    return _run(d, MovePages(_indices(_doc(d), pages), dest))


def rotate_pages(d: int, pages: list[int], delta: int) -> dict:
    return _run(d, RotatePages(_indices(_doc(d), pages), delta))


def delete_pages(d: int, pages: list[int]) -> dict:
    return _run(d, DeletePages(_indices(_doc(d), pages)))


def insert_blank(d: int, at: int) -> dict:
    doc = _doc(d)
    w, h = doc.page_size(min(max(at - 1, 0), doc.page_count - 1))
    return _run(d, InsertBlankPage(at, w, h))


def insert_files(d: int, at: int, files: list[dict]) -> dict:
    cmds: list[Command] = []
    sources = [_source(f, k) for k, f in enumerate(files)]
    for f, src in zip(files, sources):
        cmd = InsertPages(at, src, name=f["name"])
        src.close()
        at += cmd.count
        cmds.append(cmd)
    cmd = cmds[0] if len(cmds) == 1 else MacroCommand(f"Insert {len(cmds)} Files", cmds)
    return _run(d, cmd)


def extract(d: int, pages: list[int]) -> bytes:
    doc = _doc(d)
    with tempfile.TemporaryDirectory() as tmp:
        return extract_pages(doc, _indices(doc, pages), Path(tmp) / "out.pdf").read_bytes()


def split(d: int, mode: str, value: str = "") -> dict:
    """mode: "ranges" (value "1-3, 4-"), "every" (value "5") or "single"."""
    doc = _doc(d)
    n = doc.page_count
    if mode == "ranges":
        groups = parse_ranges(value, n)
    elif mode == "every":
        groups = every_n_pages(n, int(value))
    else:
        groups = one_per_page(n)
    stem = Path(doc.display_name).stem
    with tempfile.TemporaryDirectory() as tmp:
        return _collect(split_document(doc.pdf, groups, tmp, stem), f"{stem}_split.zip")


def merge(files: list[dict], bookmarks: bool = True) -> dict:
    sources = [(Path(f["name"]).stem, _source(f, k)) for k, f in enumerate(files)]
    merged = merge_documents(sources, bookmarks)
    for _name, src in sources:
        src.close()
    return _add(Document(merged, modified=True, name_hint="Merged.pdf"))


def parse_pages(d: int, text: str) -> list[int]:
    """Page ids for a typed range such as "1-3, 7"."""
    ids = _doc(d).page_ids
    return [ids[i] for i in sorted({i for g in parse_ranges(text, len(ids)) for i in g})]


# ---- labels, bookmarks --------------------------------------------------------------


def get_labels(d: int) -> list[dict]:
    return [{"start": r.start, "style": r.style, "prefix": r.prefix, "first": r.first}
            for r in get_label_ranges(_doc(d))]


def set_labels(d: int, ranges: list[dict]) -> dict:
    return _run(d, SetPageLabels([LabelRange(int(r["start"]), r["style"], r["prefix"], int(r["first"]))
                                  for r in ranges]))


def get_bookmarks(d: int) -> list[dict]:
    """The outline as a tree. Ids let set_bookmarks keep each target's exact details."""
    doc = _doc(d)
    ids = doc.page_ids
    known: dict[int, Bookmark] = {}
    _marks[d] = known

    def walk(items: list[Bookmark]) -> list[dict]:
        out = []
        for bm in items:
            k = next(_mark_ids)
            known[k] = bm
            out.append({"id": k, "title": bm.title, "page": ids[bm.page] if 0 <= bm.page < len(ids) else None,
                        "y": bm.y or 0.0, "children": walk(bm.children)})
        return out

    return walk(read_bookmarks(doc))


def set_bookmarks(d: int, tree: list[dict], label: str = "Edit Bookmarks") -> dict:
    """Replace the outline. Entries with an `id` from get_bookmarks keep their target
    unless `moved`; the others need a page id and y."""
    doc = _doc(d)
    known = _marks.get(d, {})

    def build(items: list[dict]) -> list[Bookmark]:
        out = []
        for item in items:
            old = known.get(item.get("id") or 0)
            if old is not None and not item.get("moved"):
                bm = Bookmark(item["title"], old.page, dict(old.dest))
            else:
                bm = new_bookmark(item["title"], doc.index_of(item["page"]), float(item.get("y") or 0))
            bm.children = build(item.get("children") or [])
            out.append(bm)
        return out

    return _run(d, SetBookmarks(build(tree), label))


# ---- watermarks, headers, footers ---------------------------------------------------


def _page_ids(d: int, pages: list[int] | None) -> list[int]:
    return _doc(d).page_ids if pages is None else pages


def add_watermark(d: int, pages: list[int] | None, spec: dict) -> dict:
    return _run(d, AddWatermark(_page_ids(d, pages), Watermark(
        spec["text"], _text_style(spec["style"]), float(spec["angle"]), bool(spec["behind"]))))


def add_header_footer(d: int, pages: list[int] | None, spec: dict) -> dict:
    hf = HeaderFooter(spec["texts"], _text_style(spec["style"]), float(spec["marginX"]), float(spec["marginY"]),
                      spec["prefix"], spec["suffix"], int(spec["start"]), int(spec["digits"]), spec["dateFormat"])
    return _run(d, AddHeaderFooter(_page_ids(d, pages), hf, _doc(d).display_name))


def remove_stamps(d: int, pages: list[int] | None, kinds: list[str]) -> dict:
    return _run(d, RemoveStamps(_page_ids(d, pages), set(kinds)))


# ---- page content -------------------------------------------------------------------


def _use(d: int, page: int, name: str, occurrence: int):
    doc = _doc(d)
    for u in image_uses(doc, doc.index_of(page)):
        if u.name == name and u.occurrence == occurrence:
            return u
    raise ValueError("The picture is no longer on the page")


def transform_picture(d: int, page: int, name: str, occurrence: int, rect: list[float]) -> dict:
    return _run(d, TransformImage(page, _use(d, page, name, occurrence), tuple(rect)))


def delete_picture(d: int, page: int, name: str, occurrence: int) -> dict:
    return _run(d, DeleteImage(page, _use(d, page, name, occurrence)))


def replace_picture(d: int, page: int, name: str, occurrence: int, file_name: str, data: bytes) -> dict:
    return _run(d, ReplaceImage(page, _use(d, page, name, occurrence), upright_image(data, file_name)))


def replace_text(d: int, page: int, number: int, old: str, text: str) -> dict:
    doc = _doc(d)
    block = next((b for b in text_blocks(doc, doc.index_of(page)) if b.number == number and b.text == old), None)
    if block is None:
        raise ValueError("That text has changed; try again")
    cmd = ReplaceTextBlock(page, block, text)
    doc.execute(cmd)
    used = cmd.font_used
    return _state(d, substitute=used if used and not used.startswith("original") else None)


def picture_at(d: int, page: int, x: float, y: float) -> list[float] | None:
    """Displayed rect of the topmost picture in the page content under a point."""
    doc = _doc(d)
    found = image_at(doc, doc.index_of(page), (x, y))
    return list(found[1]) if found else None


def picture_data(d: int, page: int, x: float = 0, y: float = 0, nm: str | None = None, png: bool = False) -> dict:
    """File bytes of a placed picture (nm), or of the page picture under a point."""
    doc = _doc(d)
    index = doc.index_of(page)
    img = annotation_image(doc, index, nm) if nm else (image_at(doc, index, (x, y)) or (None,))[0]
    if img is None:
        raise ValueError("There is no picture there")
    data, ext = encode_image(doc, img, png)
    return {"data": data, "name": f"{Path(doc.display_name).stem}_p{index + 1}_image.{ext}"}


# ---- OCR ----------------------------------------------------------------------------


def pages_without_text(d: int, pages: list[int]) -> list[int]:
    doc = _doc(d)
    return [p for p in pages if not page_has_text(doc, doc.index_of(p))]


def _ocr_png(image: PageImage) -> bytes:
    gray = remove_lines(_grayscale(image), image.dpi)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, image.width, image.height, gray.tobytes(), False)
    return pix.tobytes("png")


def ocr_page(d: int, page: int, dpi: int) -> bytes:
    """The page as the cleaned-up picture Tesseract should read."""
    doc = _doc(d)
    return _ocr_png(render_page(doc, doc.index_of(page), dpi))


def ocr_region(d: int, page: int, rect: list[float], dpi: int) -> dict:
    doc = _doc(d)
    image, region = render_region(doc, doc.index_of(page), rect, dpi)
    return {"png": _ocr_png(image), "region": list(region)}


def _layer_words(data: bytes) -> list[str]:
    with pymupdf.open("pdf", data) as pdf:
        return pdf[0].get_text("text").split()


def ocr_apply(d: int, layers: list[list]) -> dict:
    """layers: [[page id, text-only PDF from Tesseract], ...]"""
    doc = _doc(d)
    found = {doc.index_of(p): data for p, data in layers if _layer_words(data)}
    if not found:
        return _state(d, count=0)
    return _run(d, AddTextLayer(found), count=len(found))


def ocr_apply_region(d: int, page: int, layer: bytes, region: list, nm: str | None = None) -> dict:
    """Text found in one picture. A placed picture (nm) is fixed to the page in the same step."""
    words = _layer_words(layer)
    if not words:
        return _state(d, words=[])
    index = _doc(d).index_of(page)
    cmd: Command = AddTextLayer({index: layer}, regions={index: tuple(region)})
    if nm:
        cmd = MacroCommand("Recognize Text in Image", [FlattenAnnotation(page, nm), cmd])
    return _run(d, cmd, words=words)


# ---- conversions --------------------------------------------------------------------
# These run in their own worker on a snapshot of the document, so they can be cancelled
# (by ending the worker) and never hold up the page view. Pages are indices here.


def to_word(pdf: bytes, pages: list[int], stem: str, annotations: bool) -> dict:
    from pdfeditor.core.word import is_scan_without_text, pdf_to_docx, prepare_for_word

    with tempfile.TemporaryDirectory() as tmp:
        with pymupdf.open("pdf", pdf) as src:
            scans = sum(is_scan_without_text(src[i]) for i in pages)
            prepared = prepare_for_word(src, pages, annotations)
        out = pdf_to_docx(prepared, Path(tmp) / "out.docx", lambda f: progress(f))
        return {"name": f"{stem}.docx", "data": out.read_bytes(), "count": len(pages), "scans": scans}


def to_excel(pdf: bytes, pages: list[int], stem: str, unruled: bool, one_sheet: bool, numbers: bool) -> dict:
    doc = Document(pymupdf.open("pdf", pdf))
    tables = find_tables(doc, pages, unruled, lambda n: progress(n / len(pages)))
    if not tables:
        raise ValueError("No tables were found on those pages. Scanned pages need Recognize Text (OCR) first.")
    with tempfile.TemporaryDirectory() as tmp:
        out = write_xlsx(tables, Path(tmp) / "out.xlsx", one_sheet, numbers)
        return {"name": f"{stem}.xlsx", "data": out.read_bytes(), "count": len(tables)}


def to_images(pdf: bytes, pages: list[int], stem: str, fmt: str, dpi: int) -> dict:
    doc = Document(pymupdf.open("pdf", pdf))
    with tempfile.TemporaryDirectory() as tmp:
        return _collect(export_images(doc, pages, tmp, stem, fmt, dpi, progress=lambda n: progress(n / len(pages))),
                        f"{stem}_pages.zip")


def to_embedded_images(pdf: bytes, pages: list[int], stem: str, png: bool, once: bool, min_size: int) -> dict:
    doc = Document(pymupdf.open("pdf", pdf))
    images = list_images(doc, pages, min_size, once)
    if not images:
        raise ValueError("There are no pictures to extract on those pages.")
    with tempfile.TemporaryDirectory() as tmp:
        return _collect(extract_images(doc, images, tmp, stem, png, lambda n: progress(n / len(images))),
                        f"{stem}_images.zip")


# ---- entry point --------------------------------------------------------------------

_METHODS = {f.__name__: f for f in (
    open_file, close, state, save, mark_saved, snapshot, render, page_info, content_info, search, find_page, undo,
    redo, annotate, delete_annotation, move_annot, resize_annot, restyle_annot, set_annot_text, prepare_image,
    prepare_signature, set_field, mark_redactions, mark_text, count_redactions, apply_redactions, move_pages,
    rotate_pages, delete_pages, insert_blank, insert_files, extract, split, merge, parse_pages, get_labels,
    set_labels, get_bookmarks, set_bookmarks, add_watermark, add_header_footer, remove_stamps, transform_picture,
    delete_picture, replace_picture, replace_text, picture_at, picture_data, pages_without_text, ocr_page,
    ocr_region, ocr_apply, ocr_apply_region, to_word, to_excel, to_images, to_embedded_images,
)}


def _plain(v: Any) -> Any:
    """Pyodide hands JS typed arrays over as memoryviews; the core wants bytes."""
    if isinstance(v, memoryview):
        return v.tobytes()
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def dispatch(method: str, args: list) -> dict:
    """{"ok": result} or {"error": {kind, message, ...}}. Kinds: "password", "user" (a message
    meant for the user) and "internal" (a bug; message includes the traceback)."""
    try:
        return {"ok": _METHODS[method](*_plain(args))}
    except NeedPassword as e:
        return {"error": {"kind": "password", "message": f"{e.name} is protected by a password.", "file": e.file,
                          "name": e.name, "wrong": e.wrong}}
    except (ValueError, IndexError, KeyError, DocumentError) as e:
        return {"error": {"kind": "user", "message": str(e.args[0]) if e.args else str(e),
                          "trace": traceback.format_exc()}}
    except MemoryError:
        return {"error": {"kind": "user", "message": "The browser ran out of memory for this document."}}
    except Exception as e:
        return {"error": {"kind": "internal", "message": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}}
