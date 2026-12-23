"""Edit what is already in the page content: pictures (move, resize, replace, delete) and
text blocks (replace the text, reflowed in the block, in a matching font).

Pictures
    Only images drawn directly by the page's content stream can be edited (not inline
    images, nor images inside form XObjects). An image use is identified by its resource
    name and occurrence number on the page. Edits rewrite that one "/Name Do" in a copy of
    the page's content, so the same image elsewhere (a logo on every page) is untouched:
    delete drops it, move/resize puts a matrix in front of it ("q M cm /Name Do Q"),
    replace draws a new image in its place, fitted into the old area.

Text
    A text block (MuPDF's paragraph grouping) is replaced by removing its text with a
    text-only redaction (no fill, images and drawings kept) and writing the new text into
    the block's area with the block's font, size, colour, direction and line spacing. The
    original embedded font is reused when it has every character needed, otherwise the
    closest standard font (serif / sans / mono, bold, italic); characters outside Latin-1
    fall back to a wide-coverage font. Text that doesn't fit grows the block downwards.

All commands are PageEdits, so undo and redo are exact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pymupdf

from .content import (
    PageEdit,
    matrix_ops,
    operations,
    page_resources,
    read_contents,
    set_contents,
    splice,
)
from .document import Document

RectT = tuple[float, float, float, float]

# ---- pictures -----------------------------------------------------------------------


@dataclass(frozen=True)
class ImageUse:
    """One place where an image XObject is drawn by the page content."""

    name: str  # resource name, without the slash
    occurrence: int  # 0 for the first "/name Do" on the page, 1 for the second, ...
    xref: int
    transform: tuple  # unit square -> unrotated page space (MuPDF coordinates)
    rect: RectT  # displayed bounding box

    @property
    def aspect(self) -> float:
        """Width / height as drawn."""
        m = pymupdf.Matrix(self.transform)
        w, h = math.hypot(m.a, m.b), math.hypot(m.c, m.d)
        return w / h if h else 1.0


def _xobject_names(pdf: pymupdf.Document, page_xref: int) -> dict[str, int]:
    from .stamps import _xobjects

    return _xobjects(pdf, page_xref)


def image_uses(doc: Document, index: int) -> list[ImageUse]:
    """Editable images on a page, in drawing order (topmost last)."""
    pdf = doc.pdf
    page = pdf[index]
    names = {n: x for n, x in _xobject_names(pdf, page.xref).items()
             if pdf.xref_get_key(x, "Subtype")[1] == "/Image"}
    if not names:
        return []
    to_page = page.transformation_matrix
    rot = page.rotation_matrix
    stack: list[pymupdf.Matrix] = []
    ctm = pymupdf.Matrix(1, 1)
    seen: dict[str, int] = {}
    out = []
    for op in operations(read_contents(pdf, page.xref)):
        if op.name == "q":
            stack.append(pymupdf.Matrix(ctm))
        elif op.name == "Q":
            ctm = stack.pop() if stack else pymupdf.Matrix(1, 1)
        elif op.name == "cm" and len(op.operands) == 6:
            try:
                m = pymupdf.Matrix(*(float(t.text) for t in op.operands))
            except ValueError:
                continue
            ctm = m * ctm
        elif op.name == "Do" and op.operands and op.operands[-1].kind == "name":
            name = op.operands[-1].text[1:]
            if name in names:
                k = seen.get(name, 0)
                seen[name] = k + 1
                t = ctm * to_page
                r = pymupdf.Rect(0, 0, 1, 1) * t * rot
                r.normalize()
                out.append(ImageUse(name, k, names[name], tuple(t), tuple(r)))
    return out


def image_use_at(doc: Document, index: int, point: tuple[float, float]) -> ImageUse | None:
    p = pymupdf.Point(point)
    for use in reversed(image_uses(doc, index)):
        if pymupdf.Rect(use.rect).contains(p):
            return use
    return None


def _find_do(data: bytes, name: str, occurrence: int):
    k = 0
    for op in operations(data):
        if op.name == "Do" and op.operands and op.operands[-1].text == "/" + name:
            if k == occurrence:
                return op
            k += 1
    raise ValueError("The picture is no longer on the page")


class _ImageEdit(PageEdit):
    def __init__(self, page_id: int, use: ImageUse) -> None:
        super().__init__([page_id])
        self.use = use

    def _rewrite(self, doc: Document, page: pymupdf.Page, replacement: bytes) -> None:
        data = read_contents(doc.pdf, page.xref)
        op = _find_do(data, self.use.name, self.use.occurrence)
        set_contents(doc.pdf, page.xref, splice(data, [(op.start, op.end, replacement)]))


class DeleteImage(_ImageEdit):
    label = "Delete Picture"

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        self._rewrite(doc, page, b"")
        return True


def _local(use: ImageUse, delta: pymupdf.Matrix) -> pymupdf.Matrix:
    """Matrix to put before the Do so the image's placement T becomes T * delta."""
    t = pymupdf.Matrix(use.transform)
    if abs(t.a * t.d - t.b * t.c) < 1e-9:
        raise ValueError("This picture can't be moved (it has no size)")
    return t * delta * ~t


class TransformImage(_ImageEdit):
    """Move and/or resize a picture to a new displayed rect."""

    label = "Move Picture"

    def __init__(self, page_id: int, use: ImageUse, rect: RectT) -> None:
        super().__init__(page_id, use)
        self.rect = rect
        old, new = use.rect, rect
        if abs((old[2] - old[0]) - (new[2] - new[0])) > 0.01 or abs((old[3] - old[1]) - (new[3] - new[1])) > 0.01:
            self.label = "Resize Picture"

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        derot = page.derotation_matrix
        r0 = pymupdf.Rect(self.use.rect) * derot
        r1 = pymupdf.Rect(self.rect) * derot
        r0.normalize()
        r1.normalize()
        if r0.is_empty or r1.is_empty:
            raise ValueError("A picture needs a width and a height")
        sx, sy = r1.width / r0.width, r1.height / r0.height
        delta = pymupdf.Matrix(sx, 0, 0, sy, r1.x0 - r0.x0 * sx, r1.y0 - r0.y0 * sy)
        local = _local(self.use, delta)
        self._rewrite(doc, page, b"q " + matrix_ops(local) + b" /" + self.use.name.encode() + b" Do Q")
        return True


class ReplaceImage(_ImageEdit):
    """Draw a different picture in the same place, fitted into the old area (centred)."""

    label = "Replace Picture"

    def __init__(self, page_id: int, use: ImageUse, image: bytes) -> None:
        super().__init__(page_id, use)
        self.image = image

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        pdf = doc.pdf
        try:
            pix = pymupdf.Pixmap(self.image)
        except Exception as e:  # not an image MuPDF can read
            raise ValueError(f"Cannot read the picture: {e}") from e
        new_aspect = pix.width / pix.height if pix.height else 1.0
        data = read_contents(pdf, page.xref)
        op = _find_do(data, self.use.name, self.use.occurrence)
        page_resources(pdf, page)
        contents = pdf.xref_get_key(page.xref, "Contents")
        before = set(_xobject_names(pdf, page.xref))
        page.insert_image(page.rect, stream=self.image)  # only to add the image resource
        added = [n for n in _xobject_names(pdf, page.xref) if n not in before]
        pdf.xref_set_key(page.xref, "Contents", contents[1])  # drop the drawing it appended
        if not added:
            raise ValueError("Could not add the picture to the page")
        # Shrink one side in the image's own (unit) space to keep the new picture's shape.
        a0 = self.use.aspect
        sx, sy = (1.0, a0 / new_aspect) if new_aspect > a0 else (new_aspect / a0, 1.0)
        fit = pymupdf.Matrix(sx, 0, 0, sy, (1 - sx) / 2, (1 - sy) / 2)
        new = b"q " + matrix_ops(fit) + b" /" + added[0].encode() + b" Do Q"
        set_contents(pdf, page.xref, splice(data, [(op.start, op.end, new)]))
        return True


# ---- text blocks --------------------------------------------------------------------

_DIRS = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}  # line direction -> morph angle


@dataclass
class TextBlock:
    number: int  # MuPDF block number on the page
    rect: RectT  # displayed
    raw: RectT  # unrotated (MuPDF page coordinates)
    text: str  # lines joined with spaces (hyphenated line ends rejoined)
    font: str
    size: float
    color: tuple[float, float, float]
    flags: int
    angle: int  # 0, 90, 180, 270: the text direction (see _DIRS)
    line_height: float  # baseline distance / size; 0 for a single line
    align: int = 0  # 0 left, 1 centre, 2 right
    lines: list[str] = field(default_factory=list)

    @property
    def bold(self) -> bool:
        return bool(self.flags & 16) or "bold" in self.font.lower() or "black" in self.font.lower()

    @property
    def italic(self) -> bool:
        return bool(self.flags & 2) or "italic" in self.font.lower() or "oblique" in self.font.lower()

    @property
    def serif(self) -> bool:
        low = self.font.lower()
        if "sans" in low or any(s in low for s in ("arial", "helvetica", "calibri", "verdana", "segoe")):
            return False  # the name beats the font flags, which are often wrong
        return any(s in low for s in ("times", "serif", "roman", "georgia", "garamond", "cambria")) or \
            bool(self.flags & 4)

    @property
    def mono(self) -> bool:
        low = self.font.lower()
        return bool(self.flags & 8) or any(s in low for s in ("courier", "mono", "consol"))


def _join_lines(lines: list[str]) -> str:
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line  # re-join a word hyphenated at the line end
        else:
            out = f"{out} {line}" if out else line
    return out


def text_blocks(doc: Document, index: int) -> list[TextBlock]:
    page = doc.pdf[index]
    rot = page.rotation_matrix
    out = []
    for b in page.get_text("dict", flags=pymupdf.TEXT_MEDIABOX_CLIP)["blocks"]:
        if b.get("type") != 0 or not b.get("lines"):
            continue
        lines = [ln for ln in b["lines"] if "".join(s["text"] for s in ln["spans"]).strip()]
        if not lines:
            continue
        spans = [s for ln in lines for s in ln["spans"] if s["text"].strip()]
        main = max(spans, key=lambda s: len(s["text"]))  # the block's dominant style
        d = tuple(round(v) for v in lines[0]["dir"])
        if d not in _DIRS:
            continue  # slanted text can't be edited
        texts = ["".join(s["text"] for s in ln["spans"]) for ln in lines]
        raw = pymupdf.Rect(b["bbox"])
        disp = raw * rot
        disp.normalize()
        # Line spacing from consecutive baselines, along the reading direction's normal.
        lh = 0.0
        if len(lines) > 1 and main["size"]:
            o0, o1 = lines[0]["spans"][0]["origin"], lines[-1]["spans"][0]["origin"]
            dist = abs(o1[1] - o0[1]) if d[0] else abs(o1[0] - o0[0])
            lh = dist / (len(lines) - 1) / main["size"]
        align = 0
        if len(lines) > 1 and d == (1, 0):
            lefts = [ln["bbox"][0] for ln in lines]
            rights = [ln["bbox"][2] for ln in lines]
            centres = [(ln["bbox"][0] + ln["bbox"][2]) / 2 for ln in lines]
            spread = lambda v: max(v) - min(v)  # noqa: E731
            if spread(lefts) > 3 and spread(centres) <= 2:
                align = 1
            elif spread(lefts) > 3 and spread(rights) <= 2:
                align = 2
        c = main["color"]
        color = (((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255)
        out.append(TextBlock(b["number"], tuple(disp), tuple(raw), _join_lines(texts), main["font"], main["size"],
                             color, main["flags"], _DIRS[d], lh, align, texts))
    return out


def text_block_at(doc: Document, index: int, point: tuple[float, float]) -> TextBlock | None:
    p = pymupdf.Point(point)
    for b in text_blocks(doc, index):
        if pymupdf.Rect(b.rect).contains(p):
            return b
    return None


def _base14(block: TextBlock) -> str:
    fam = "co" if block.mono else ("ti" if block.serif else "he")
    style = {(False, False): {"co": "cour", "ti": "tiro", "he": "helv"}[fam],
             (True, False): fam + "bo", (False, True): fam + "it", (True, True): fam + "bi"}
    return style[(block.bold, block.italic)]


def _covers(font: pymupdf.Font, text: str) -> bool:
    return all(c.isspace() or font.has_glyph(ord(c)) for c in text)


def _font_key(name: str) -> str:
    """'ABCDEF+DejaVu Sans Book' and 'DejaVuSans' -> comparable 'dejavusans...' keys."""
    return "".join(c for c in name.split("+")[-1].lower() if c.isalnum())


def _embedded_font(pdf: pymupdf.Document, page: pymupdf.Page, name: str) -> pymupdf.Font | None:
    want = _font_key(name)
    for xref, ext, _type, basefont, *_ in page.get_fonts(full=True):
        have = _font_key(basefont)
        # Text extraction may report the PostScript name, the font list the full name.
        if not want or not have or not (have == want or have.startswith(want) or want.startswith(have)):
            continue
        if ext in ("n/a", "") or xref <= 0:
            continue
        try:
            _name, _ext, _t, buffer = pdf.extract_font(xref)
            if buffer:
                return pymupdf.Font(fontbuffer=buffer)
        except Exception:  # unreadable or Type3 font
            return None
    return None


def choose_font(pdf: pymupdf.Document, page: pymupdf.Page, block: TextBlock, text: str) -> tuple[pymupdf.Font, str]:
    """(font, description): the original embedded font if it has every character of
    `text`, else the closest standard font, else a wide-coverage fallback."""
    font = _embedded_font(pdf, page, block.font)
    if font is not None and _covers(font, text):
        return font, f"original font ({block.font.split('+')[-1]})"
    std = pymupdf.Font(_base14(block))
    if _covers(std, text):
        return std, std.name
    fallback = pymupdf.Font("cjk")
    return fallback, fallback.name


def _hide_redactions(pdf: pymupdf.Document, page: pymupdf.Page) -> list[int]:
    """Disguise the user's redaction marks while a text edit applies its own redaction, so
    they aren't applied by accident. MuPDF caches the page's annotation list but reads each
    annotation's /Subtype when redacting, so a temporary subtype change hides them."""
    marks = [a.xref for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]
    for x in marks:
        pdf.xref_set_key(x, "Subtype", "/Square")
    return marks


def _show_redactions(pdf: pymupdf.Document, marks: list[int]) -> None:
    for x in marks:
        pdf.xref_set_key(x, "Subtype", "/Redact")


class ReplaceTextBlock(PageEdit):
    label = "Edit Text"

    def __init__(self, page_id: int, block: TextBlock, text: str) -> None:
        super().__init__([page_id])
        self.block, self.text = block, text
        self.font_used = ""

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        pdf = doc.pdf
        b = self.block
        text = self.text.replace("\r\n", "\n").rstrip()
        raw = pymupdf.Rect(b.raw)
        font, self.font_used = choose_font(pdf, page, b, text)  # before the original is removed

        # Lay the text out in an upright box, then turn it into the block's direction.
        upright_w, upright_h = (raw.width, raw.height) if b.angle in (0, 180) else (raw.height, raw.width)
        fix = {0: raw.tl, 90: raw.bl, 180: raw.br, 270: raw.tr}[b.angle]
        limit = _room(page, raw, b.angle)
        lineheight = b.line_height if b.line_height > 0.8 else None
        if text:  # quick refusal for text that can't possibly fit (layout is slow on huge text)
            needed = font.text_length(text, fontsize=b.size) / max(upright_w, 1) * b.size * (lineheight or 1.2)
            if needed > limit * 1.5:
                raise ValueError("The text doesn't fit on the page; shorten it or split it into two blocks")

        marks = _hide_redactions(pdf, page)
        try:
            page.add_redact_annot(raw + (0.5, 0.5, -0.5, -0.5), fill=False, cross_out=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE, text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        finally:
            _show_redactions(pdf, marks)
        if not text:
            return True  # all text deleted

        height = upright_h
        while True:
            writer = pymupdf.TextWriter(page.rect)
            box = pymupdf.Rect(fix.x, fix.y, fix.x + upright_w, fix.y + height)
            overflow = writer.fill_textbox(box, text, font=font, fontsize=b.size, align=b.align,
                                           lineheight=lineheight)
            if not overflow:
                break
            if height >= limit:
                raise ValueError("The text doesn't fit on the page; shorten it or split it into two blocks")
            height = min(limit, height + b.size * (lineheight or 1.2) * max(1, len(overflow)))
        page_resources(pdf, page)
        writer.write_text(page, color=b.color, morph=(fix, pymupdf.Matrix(b.angle)) if b.angle else None)
        return True


def _room(page: pymupdf.Page, raw: pymupdf.Rect, angle: int) -> float:
    """How far the upright box may grow (towards the end of the page in reading direction)."""
    r = pymupdf.Rect(0, 0, page.cropbox.width, page.cropbox.height)  # unrotated page space
    margin = 18
    return max({0: r.y1 - raw.y0, 90: r.x1 - raw.x0, 180: raw.y1 - r.y0, 270: raw.x1 - r.x0}[angle] - margin,
               raw.height if angle in (0, 180) else raw.width)


__all__ = ["DeleteImage", "ImageUse", "ReplaceImage", "ReplaceTextBlock", "TextBlock", "TransformImage",
           "choose_font", "image_use_at", "image_uses", "text_block_at", "text_blocks"]
