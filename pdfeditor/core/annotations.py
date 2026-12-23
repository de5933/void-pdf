"""Annotations: creation, editing commands, hit-test info and text selection.

All coordinates taken and returned here are *displayed* page coordinates (points,
rotation applied, origin top-left), matching what the UI shows. PDF annotation
geometry lives in unrotated space; conversion happens at this boundary.

Undo strategy
- Add/Delete: the annotation object is detached from / re-attached to the page's
  /Annots array. Objects are never freed in the live document (Document.save
  compacts a clone), so a detached annotation can always be restored exactly,
  including annotations created by other applications.
- Modify: the annotation dictionary and its appearance stream are snapshotted
  before and after; undo/redo restore the snapshot.
Annotations are identified by (page_id, /NM), both stable across page moves,
deletes and re-inserts.
"""

from __future__ import annotations

import getpass
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Callable, Sequence

import pymupdf

from .commands import Command
from .document import Document

Color = tuple[float, float, float]
PointT = tuple[float, float]
RectT = tuple[float, float, float, float]

NM_PREFIX = "pdfed-"
SIGNATURE_PREFIX = NM_PREFIX + "sig-"  # signatures are Stamp annotations with this /NM
IMAGE_PREFIX = NM_PREFIX + "img-"  # so are pictures placed with Insert Image

# Our tool names -> PDF annotation subtypes
KIND_SUBTYPE = {
    "highlight": "Highlight",
    "underline": "Underline",
    "strikeout": "StrikeOut",
    "ink": "Ink",
    "rect": "Square",
    "ellipse": "Circle",
    "line": "Line",
    "arrow": "Line",
    "textbox": "FreeText",
    "note": "Text",
    "signature": "Stamp",
    "image": "Stamp",
    "redact": "Redact",
}
MARKUP_KINDS = ("highlight", "underline", "strikeout")
# Subtypes we never treat as user annotations.
IGNORED_SUBTYPES = {"Popup", "Link", "Widget"}


def _author() -> str:
    try:
        return getpass.getuser()
    except Exception:  # getuser can raise on odd environments
        return ""


@dataclass
class AnnotStyle:
    color: Color = (1.0, 0.0, 0.0)
    width: float = 2.0
    opacity: float = 1.0
    fontsize: float = 12.0


# ---- geometry helpers ---------------------------------------------------------------


def _to_pdf_point(page: pymupdf.Page, p: PointT) -> pymupdf.Point:
    return pymupdf.Point(p) * page.derotation_matrix


def _to_pdf_rect(page: pymupdf.Page, r: RectT) -> pymupdf.Rect:
    rect = pymupdf.Rect(r) * page.derotation_matrix
    rect.normalize()
    return rect


def _to_display_rect(page: pymupdf.Page, r) -> RectT:
    rect = pymupdf.Rect(r) * page.rotation_matrix
    rect.normalize()
    return tuple(rect)


# ---- low-level object helpers -------------------------------------------------------


def _annot_by_nm(page: pymupdf.Page, nm: str) -> pymupdf.Annot:
    for a in page.annots():
        if a.info.get("id") == nm:
            return a
    raise KeyError(f"Annotation {nm} not found on page")


def _set_nm(doc: pymupdf.Document, xref: int, nm: str) -> None:
    doc.xref_set_key(xref, "NM", pymupdf.get_pdf_str(nm))


def _annots_array(doc: pymupdf.Document, page_xref: int) -> list[int]:
    kind, value = doc.xref_get_key(page_xref, "Annots")
    if kind == "xref":  # indirect array
        value = doc.xref_object(int(value.split()[0]), compressed=True)
    elif kind != "array":
        return []
    return [int(x) for x in re.findall(r"(\d+)\s+0\s+R", value)]


def _write_annots_array(doc: pymupdf.Document, page_xref: int, xrefs: list[int]) -> None:
    doc.xref_set_key(page_xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in xrefs) + "]")


def _popup_xref(doc: pymupdf.Document, xref: int) -> int | None:
    kind, value = doc.xref_get_key(xref, "Popup")
    return int(value.split()[0]) if kind == "xref" else None


# ---- listing / hit-testing ----------------------------------------------------------


@dataclass
class AnnotInfo:
    nm: str
    subtype: str
    rect: RectT  # displayed coords
    contents: str = ""
    # Line: [[p1, p2]]; Ink: strokes. Displayed coords; empty for other types.
    paths: list[list[PointT]] = field(default_factory=list)
    ours: bool = False  # created by this app (appearance can be regenerated)

    @property
    def is_signature(self) -> bool:
        return self.nm.startswith(SIGNATURE_PREFIX)

    @property
    def is_image(self) -> bool:
        return self.nm.startswith(IMAGE_PREFIX)

    @property
    def keep_aspect(self) -> bool:
        return self.is_signature or self.is_image

    @property
    def resizable(self) -> bool:
        return self.subtype not in ("Text", "Highlight", "Underline", "StrikeOut", "Squiggly")

    @property
    def text_editable(self) -> bool:
        return self.subtype in ("FreeText", "Text")


def list_annotations(doc: Document, index: int) -> list[AnnotInfo]:
    """User-visible annotations on a page, topmost last. Assigns /NM where missing.

    The /NM fix-up is an invisible metadata change and is not recorded as an edit.
    """
    page = doc.pdf[index]
    seen: set[str] = set()
    out = []
    for a in page.annots():
        subtype = a.type[1]
        if subtype in IGNORED_SUBTYPES:
            continue
        nm = a.info.get("id") or ""
        if not nm or nm in seen:
            nm = NM_PREFIX + uuid.uuid4().hex
            _set_nm(doc.pdf, a.xref, nm)
        seen.add(nm)
        paths: list[list[PointT]] = []
        rot = page.rotation_matrix
        if subtype == "Line" and a.vertices:
            paths = [[tuple(pymupdf.Point(p) * rot) for p in a.vertices[:2]]]
        elif subtype == "Ink" and a.vertices:
            paths = [[tuple(pymupdf.Point(p) * rot) for p in stroke] for stroke in a.vertices]
        out.append(AnnotInfo(nm, subtype, _to_display_rect(page, a.rect), a.info.get("content", ""),
                             paths, nm.startswith(NM_PREFIX)))
    return out


# ---- text selection -----------------------------------------------------------------


@dataclass
class _Char:
    rect: RectT  # displayed coords, for drawing and annotation geometry
    hit: RectT  # unrotated coords, where text lines are horizontal: for hit-testing
    c: str
    line: int


class TextLayout:
    """Characters of a page in reading order, for cursor-style text selection."""

    def __init__(self, doc: Document, index: int) -> None:
        page = doc.pdf[index]
        rot = page.rotation_matrix
        self._derot = pymupdf.Matrix(page.derotation_matrix)
        self.chars: list[_Char] = []
        line_no = 0
        data = page.get_text("rawdict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
        for block in data["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    for ch in span["chars"]:
                        hit = pymupdf.Rect(ch["bbox"])
                        if hit.is_empty:
                            continue
                        r = hit * rot
                        r.normalize()
                        self.chars.append(_Char(tuple(r), tuple(hit), ch["c"], line_no))
                line_no += 1

    def __bool__(self) -> bool:
        return bool(self.chars)

    def char_at(self, p: PointT) -> int | None:
        """Index of the character at or nearest to p (None if the page has no text)."""
        if not self.chars:
            return None
        x, y = pymupdf.Point(p) * self._derot
        best, best_d = None, None
        for i, ch in enumerate(self.chars):
            x0, y0, x1, y1 = ch.hit
            dx = 0 if x0 <= x <= x1 else min(abs(x - x0), abs(x - x1))
            dy = 0 if y0 <= y <= y1 else min(abs(y - y0), abs(y - y1))
            if dx == 0 and dy == 0:
                return i
            d = dy * 4 + dx  # prefer the right line over the nearest glyph
            if best_d is None or d < best_d:
                best, best_d = i, d
        return best

    def hit(self, p: PointT) -> bool:
        """True if p is over a character (for an I-beam cursor)."""
        x, y = pymupdf.Point(p) * self._derot
        return any(c.hit[0] <= x <= c.hit[2] and c.hit[1] <= y <= c.hit[3] for c in self.chars)

    def select(self, p0: PointT, p1: PointT) -> tuple[int, int] | None:
        a, b = self.char_at(p0), self.char_at(p1)
        if a is None or b is None:
            return None
        return (a, b) if a <= b else (b, a)

    def rects(self, sel: tuple[int, int]) -> list[RectT]:
        """One rect per line covered by the selection (inclusive char range)."""
        i0, i1 = sel
        out: list[list[float]] = []
        cur_line = None
        for ch in self.chars[i0 : i1 + 1]:
            if ch.c.isspace() and (cur_line is None or ch.line != cur_line):
                continue  # don't start a line's rect on whitespace
            x0, y0, x1, y1 = ch.rect
            if ch.line != cur_line:
                out.append([x0, y0, x1, y1])
                cur_line = ch.line
            else:
                r = out[-1]
                r[0], r[1], r[2], r[3] = min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1)
        return [tuple(r) for r in out]

    def text(self, sel: tuple[int, int]) -> str:
        i0, i1 = sel
        parts = []
        prev_line = None
        for ch in self.chars[i0 : i1 + 1]:
            if prev_line is not None and ch.line != prev_line:
                parts.append("\n")
            parts.append(ch.c)
            prev_line = ch.line
        return "".join(parts)


# ---- creation -----------------------------------------------------------------------


@dataclass
class AnnotSpec:
    """Everything needed to create one annotation. Geometry is in displayed coords.

    kind        geometry
    highlight/underline/strikeout   rects: one rect per text line
    ink         paths: list of strokes (lists of points)
    rect/ellipse/textbox            rect
    line/arrow  paths: [[p1, p2]]
    note        rect: (x, y, x, y) icon position (top-left)
    signature   rect, image: PNG/JPEG bytes (alpha respected)
    image       same as signature (a placed picture)
    redact      rect: an area marked for redaction (see redaction.py)
    """

    kind: str
    style: AnnotStyle = field(default_factory=AnnotStyle)
    rect: RectT | None = None
    rects: list[RectT] = field(default_factory=list)
    paths: list[list[PointT]] = field(default_factory=list)
    text: str = ""
    image: bytes | None = None


def _image_xobject(doc: pymupdf.Document, data: bytes) -> int:
    """Add an image XObject (with an SMask if the image has alpha) and return its xref.
    RGB and grey JPEGs are embedded as they are, without re-compression."""
    pix = pymupdf.Pixmap(data)
    if data[:2] == b"\xff\xd8" and not pix.alpha and pix.colorspace is not None and pix.colorspace.n in (1, 3):
        im = doc.get_new_xref()
        space = "DeviceRGB" if pix.colorspace.n == 3 else "DeviceGray"
        doc.update_object(im, f"<</Type/XObject/Subtype/Image/Width {pix.width}/Height {pix.height}"
                              f"/ColorSpace/{space}/BitsPerComponent 8>>")
        doc.update_stream(im, data, compress=False)
        doc.xref_set_key(im, "Filter", "/DCTDecode")  # after update_stream, which drops it
        return im
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    w, h, s = pix.width, pix.height, pix.samples
    smask = ""
    if pix.alpha:
        rgb = bytearray(w * h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = s[0::4], s[1::4], s[2::4]
        sm = doc.get_new_xref()
        doc.update_object(sm, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace/DeviceGray/BitsPerComponent 8>>")
        doc.update_stream(sm, bytes(s[3::4]), compress=True)
        smask = f"/SMask {sm} 0 R"
        samples = bytes(rgb)
    else:
        samples = bytes(s)
    im = doc.get_new_xref()
    doc.update_object(im, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace/DeviceRGB/BitsPerComponent 8{smask}>>")
    doc.update_stream(im, samples, compress=True)
    return im


def _set_image_appearance(doc: pymupdf.Document, page: pymupdf.Page, xref: int, rect: RectT, data: bytes,
                          name: str = "Signature") -> None:
    """Give annotation `xref` an appearance showing the image upright in displayed rect.

    PyMuPDF's image stamps drop transparency and ignore page rotation, so the
    appearance is built by hand: a form XObject whose /Matrix counter-rotates
    for the page's /Rotate.
    """
    im = _image_xobject(doc, data)
    disp = pymupdf.Rect(rect)
    dw, dh = disp.width, disp.height
    a = math.radians(page.rotation)
    c, sn = round(math.cos(a)), round(math.sin(a))
    form = doc.get_new_xref()
    doc.update_object(form, f"<</Type/XObject/Subtype/Form/BBox[0 0 {dw:g} {dh:g}]/Matrix[{c} {sn} {-sn} {c} 0 0]"
                            f"/Resources<</XObject<</Im {im} 0 R>>>>>>")
    # Uncompressed on purpose: a tiny content stream; compressing it here proved unreliable.
    doc.update_stream(form, f"q {dw:g} 0 0 {dh:g} 0 0 cm /Im Do Q".encode())
    raw = _to_pdf_rect(page, rect) * page.transformation_matrix
    raw.normalize()
    doc.xref_set_key(xref, "AP", f"<</N {form} 0 R>>")
    doc.xref_set_key(xref, "Rect", f"[{raw.x0:g} {raw.y0:g} {raw.x1:g} {raw.y1:g}]")
    doc.xref_set_key(xref, "Name", f"/{name}")
    doc.xref_set_key(xref, "Contents", pymupdf.get_pdf_str(name))


def create_annotation(doc: Document, index: int, spec: AnnotSpec, nm: str | None = None) -> str:
    """Create the annotation on the page and return its /NM. Low level: no undo."""
    page = doc.pdf[index]
    st = spec.style
    kind = spec.kind
    if kind in MARKUP_KINDS:
        if not spec.rects:
            raise ValueError("No text selected")
        quads = [pymupdf.Rect(r).quad * page.derotation_matrix for r in spec.rects]
        add = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
               "strikeout": page.add_strikeout_annot}[kind]
        annot = add(quads=quads)
        annot.set_colors(stroke=st.color)
        annot.set_opacity(st.opacity)
    elif kind == "ink":
        strokes = [[tuple(_to_pdf_point(page, p)) for p in path] for path in spec.paths if len(path) >= 2]
        if not strokes:
            raise ValueError("Stroke too short")
        annot = page.add_ink_annot(strokes)
        annot.set_border(width=st.width)
        annot.set_colors(stroke=st.color)
        annot.set_opacity(st.opacity)
    elif kind in ("rect", "ellipse"):
        r = _to_pdf_rect(page, spec.rect)
        annot = page.add_rect_annot(r) if kind == "rect" else page.add_circle_annot(r)
        annot.set_border(width=st.width)
        annot.set_colors(stroke=st.color)
        annot.set_opacity(st.opacity)
    elif kind in ("line", "arrow"):
        p1, p2 = spec.paths[0][0], spec.paths[0][-1]
        annot = page.add_line_annot(_to_pdf_point(page, p1), _to_pdf_point(page, p2))
        annot.set_border(width=st.width)
        annot.set_colors(stroke=st.color)
        if kind == "arrow":
            annot.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
        annot.set_opacity(st.opacity)
    elif kind == "textbox":
        annot = page.add_freetext_annot(
            _to_pdf_rect(page, spec.rect), spec.text, fontsize=st.fontsize, fontname="helv",
            text_color=st.color, rotate=page.rotation,
        )
    elif kind in ("signature", "image"):
        if not spec.image:
            raise ValueError(f"No {kind} image")
        annot = page.add_stamp_annot(_to_pdf_rect(page, spec.rect))
        xref = annot.xref
        annot.set_info(title=_author())
        del annot
        _set_image_appearance(doc.pdf, page, xref, spec.rect, spec.image, kind.capitalize())
        nm = nm or (SIGNATURE_PREFIX if kind == "signature" else IMAGE_PREFIX) + uuid.uuid4().hex
        _set_nm(doc.pdf, xref, nm)
        doc.pdf.reload_page(page)
        return nm
    elif kind == "redact":
        annot = page.add_redact_annot(_to_pdf_rect(page, spec.rect).quad, fill=(0, 0, 0), cross_out=False)
        annot.set_colors(stroke=(0.85, 0.0, 0.0))
    elif kind == "note":
        x, y = spec.rect[:2]
        annot = page.add_text_annot(_to_pdf_point(page, (x, y)), spec.text, icon="Note")
        annot.set_colors(stroke=st.color)
    else:
        raise ValueError(f"Unknown annotation kind: {kind}")

    annot.set_info(title=_author(), content=spec.text if kind in ("textbox", "note") else None)
    if kind != "textbox":  # FreeText already has its appearance; update() would reset font/colour
        annot.update()
    nm = nm or NM_PREFIX + uuid.uuid4().hex
    _set_nm(doc.pdf, annot.xref, nm)
    return nm


# ---- attach / detach ----------------------------------------------------------------


@dataclass
class _Detached:
    page_id: int
    xrefs: list[int]  # annotation + popup, if any
    positions: list[int]  # their indices in /Annots before removal


def _detach(doc: Document, page_id: int, nm: str) -> _Detached:
    index = doc.index_of(page_id)
    page = doc.pdf[index]
    annot = _annot_by_nm(page, nm)
    xrefs = [annot.xref]
    popup = _popup_xref(doc.pdf, annot.xref)
    if popup:
        xrefs.append(popup)
    arr = _annots_array(doc.pdf, page.xref)
    positions = [arr.index(x) for x in xrefs if x in arr]
    xrefs = [x for x in xrefs if x in arr]
    _write_annots_array(doc.pdf, page.xref, [x for x in arr if x not in xrefs])
    doc.pdf.reload_page(page)
    return _Detached(page_id, xrefs, positions)


def _attach(doc: Document, d: _Detached) -> None:
    index = doc.index_of(d.page_id)
    page = doc.pdf[index]
    arr = _annots_array(doc.pdf, page.xref)
    for x, pos in sorted(zip(d.xrefs, d.positions), key=lambda t: t[1]):
        arr.insert(min(pos, len(arr)), x)
        # The page object may be a different one now (page deleted and restored).
        doc.pdf.xref_set_key(x, "P", f"{page.xref} 0 R")
    _write_annots_array(doc.pdf, page.xref, arr)
    doc.pdf.reload_page(page)


# ---- snapshots ----------------------------------------------------------------------

_SNAPSHOT_SKIP = {"P", "Popup", "Parent"}


@dataclass
class _Snapshot:
    keys: dict[str, tuple[str, str]]
    ap: tuple[int, str, bytes] | None  # (xref, object source, stream data)


def _snapshot(doc: pymupdf.Document, xref: int) -> _Snapshot:
    keys = {k: doc.xref_get_key(xref, k) for k in doc.xref_get_keys(xref) if k not in _SNAPSHOT_SKIP}
    ap = None
    kind, value = doc.xref_get_key(xref, "AP/N")
    if kind == "xref":
        ap_xref = int(value.split()[0])
        ap = (ap_xref, doc.xref_object(ap_xref, compressed=True), doc.xref_stream(ap_xref) or b"")
    return _Snapshot(keys, ap)


def _restore(doc: pymupdf.Document, xref: int, snap: _Snapshot) -> None:
    for k in doc.xref_get_keys(xref):
        if k not in _SNAPSHOT_SKIP and k not in snap.keys:
            doc.xref_set_key(xref, k, "null")
    for k, (kind, value) in snap.keys.items():
        doc.xref_set_key(xref, k, pymupdf.get_pdf_str(value) if kind == "string" else value)
    if snap.ap is not None:
        ap_xref, src, data = snap.ap
        doc.update_object(ap_xref, src)
        doc.update_stream(ap_xref, data)


# ---- geometry transforms ------------------------------------------------------------

_NUM = r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?|-?\.\d+"


def _transform_number_pairs(text: str, m: pymupdf.Matrix) -> str:
    nums = [float(x) for x in re.findall(_NUM, text)]
    out = []
    for i in range(0, len(nums) - 1, 2):
        p = pymupdf.Point(nums[i], nums[i + 1]) * m
        out += [p.x, p.y]
    return " ".join(f"{v:g}" for v in out)


def _transform_geometry(doc: pymupdf.Document, xref: int, m: pymupdf.Matrix) -> None:
    """Apply an affine map (unrotated page space) to every coordinate key of an annotation."""
    kind, value = doc.xref_get_key(xref, "Rect")
    nums = [float(x) for x in re.findall(_NUM, value)]
    r = pymupdf.Rect(nums) * m
    r.normalize()
    doc.xref_set_key(xref, "Rect", f"[{r.x0:g} {r.y0:g} {r.x1:g} {r.y1:g}]")
    for key in ("L", "Vertices", "QuadPoints", "CL"):
        kind, value = doc.xref_get_key(xref, key)
        if kind == "array":
            doc.xref_set_key(xref, key, "[" + _transform_number_pairs(value, m) + "]")
    kind, value = doc.xref_get_key(xref, "InkList")
    if kind == "array":
        strokes = re.findall(r"\[([^\[\]]*)\]", value)
        doc.xref_set_key(xref, "InkList", "[" + " ".join(f"[{_transform_number_pairs(s, m)}]" for s in strokes) + "]")


def _display_affine_to_raw(page: pymupdf.Page, d: pymupdf.Matrix) -> pymupdf.Matrix:
    """Conjugate a displayed-space affine map into raw PDF object space.

    raw -> (~T) unrotated top-left -> (rotation) displayed -> d -> back again.
    Raw annotation keys (/Rect, /InkList...) use PDF's y-up MediaBox coordinates.
    """
    t = pymupdf.Matrix(page.transformation_matrix)
    return ~t * page.rotation_matrix * d * page.derotation_matrix * t


# ---- commands -----------------------------------------------------------------------


class AddAnnotation(Command):
    def __init__(self, page_id: int, spec: AnnotSpec) -> None:
        self.page_id = page_id
        self.spec = spec
        self.nm: str | None = None
        self._detached: _Detached | None = None
        self.label = {
            "highlight": "Highlight", "underline": "Underline", "strikeout": "Strikethrough",
            "ink": "Pen", "rect": "Rectangle", "ellipse": "Ellipse", "line": "Line",
            "arrow": "Arrow", "textbox": "Text Box", "note": "Sticky Note", "signature": "Signature",
            "image": "Image",
        }.get(spec.kind, "Annotation")

    def do(self, doc: Document) -> None:
        index = doc.index_of(self.page_id)
        self.nm = create_annotation(doc, index, self.spec)
        doc.notify_content_changed([index])

    def undo(self, doc: Document) -> None:
        self._detached = _detach(doc, self.page_id, self.nm)
        doc.notify_content_changed([doc.index_of(self.page_id)])

    def redo(self, doc: Document) -> None:
        _attach(doc, self._detached)
        doc.notify_content_changed([doc.index_of(self.page_id)])


class DeleteAnnotations(Command):
    def __init__(self, items: Sequence[tuple[int, str]]) -> None:
        self.items = list(items)  # (page_id, nm)
        self._detached: list[_Detached] = []
        self.label = "Delete Annotation" if len(self.items) == 1 else f"Delete {len(self.items)} Annotations"

    def do(self, doc: Document) -> None:
        self._detached = [_detach(doc, pid, nm) for pid, nm in self.items]
        doc.notify_content_changed(sorted({doc.index_of(pid) for pid, _ in self.items}))

    def undo(self, doc: Document) -> None:
        for d in reversed(self._detached):
            _attach(doc, d)
        doc.notify_content_changed(sorted({doc.index_of(pid) for pid, _ in self.items}))


class ModifyAnnotation(Command):
    """Generic edit: `change(page, annot)` mutates the annotation; undo restores a snapshot."""

    def __init__(self, page_id: int, nm: str, label: str,
                 change: Callable[[pymupdf.Document, pymupdf.Page, pymupdf.Annot], None]) -> None:
        self.page_id, self.nm, self.label, self.change = page_id, nm, label, change
        self._before: _Snapshot | None = None
        self._after: _Snapshot | None = None

    def _xref(self, doc: Document) -> tuple[int, pymupdf.Page]:
        page = doc.pdf[doc.index_of(self.page_id)]
        return _annot_by_nm(page, self.nm).xref, page

    def do(self, doc: Document) -> None:
        xref, page = self._xref(doc)
        self._before = _snapshot(doc.pdf, xref)
        self.change(doc.pdf, page, _annot_by_nm(page, self.nm))
        self._after = _snapshot(doc.pdf, xref)
        doc.pdf.reload_page(page)
        doc.notify_content_changed([doc.index_of(self.page_id)])

    def _apply(self, doc: Document, snap: _Snapshot) -> None:
        xref, page = self._xref(doc)
        _restore(doc.pdf, xref, snap)
        doc.pdf.reload_page(page)
        doc.notify_content_changed([doc.index_of(self.page_id)])

    def undo(self, doc: Document) -> None:
        self._apply(doc, self._before)

    def redo(self, doc: Document) -> None:
        self._apply(doc, self._after)


def _regenerate(annot: pymupdf.Annot) -> None:
    """Rebuild the appearance for annotations we created (others keep theirs)."""
    # Never for stamps: update() would replace a signature image with a text stamp.
    if (annot.info.get("id") or "").startswith(NM_PREFIX) and annot.type[1] not in ("FreeText", "Stamp"):
        annot.update()


def move_annotation(page_id: int, nm: str, dx: float, dy: float) -> ModifyAnnotation:
    def change(pdf, page, annot):
        m = _display_affine_to_raw(page, pymupdf.Matrix(1, 0, 0, 1, dx, dy))
        _transform_geometry(pdf, annot.xref, m)
        # Moving keeps the existing appearance: it is mapped onto the new /Rect.
    return ModifyAnnotation(page_id, nm, "Move Annotation", change)


def resize_annotation(page_id: int, nm: str, old: RectT, new: RectT) -> ModifyAnnotation:
    def change(pdf, page, annot):
        o, n = pymupdf.Rect(old), pymupdf.Rect(new)
        sx = n.width / o.width if o.width else 1.0
        sy = n.height / o.height if o.height else 1.0
        d = pymupdf.Matrix(sx, 0, 0, sy, n.x0 - o.x0 * sx, n.y0 - o.y0 * sy)
        _transform_geometry(pdf, annot.xref, _display_affine_to_raw(page, d))
        # The Annot wrapper reads geometry from the PDF object, so update() sees the edits.
        if annot.type[1] == "FreeText" and (annot.info.get("id") or "").startswith(NM_PREFIX):
            annot.update(rotate=page.rotation)  # re-flow text into the new box
        else:
            _regenerate(annot)
    return ModifyAnnotation(page_id, nm, "Resize Annotation", change)


def restyle_annotation(page_id: int, nm: str, color: Color | None = None, width: float | None = None) -> ModifyAnnotation:
    def change(pdf, page, annot):
        subtype = annot.type[1]
        if subtype == "Stamp":
            raise ValueError("Signatures, images and stamps don't have a colour or width")
        if subtype == "FreeText":
            if color is not None:
                annot.update(text_color=color, rotate=page.rotation)
            return
        if color is not None:
            annot.set_colors(stroke=color)
        if width is not None and subtype in ("Ink", "Square", "Circle", "Line", "Polygon", "PolyLine"):
            annot.set_border(width=width)
        annot.update()
    return ModifyAnnotation(page_id, nm, "Change Style", change)


def set_annotation_text(page_id: int, nm: str, text: str) -> ModifyAnnotation:
    def change(pdf, page, annot):
        annot.set_info(content=text)
        if annot.type[1] == "FreeText":
            annot.update(rotate=page.rotation)
        else:
            annot.update()
    return ModifyAnnotation(page_id, nm, "Edit Text", change)
