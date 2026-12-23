"""Page content streams: a tokenizer, and a base command for edits to page content.

PageEdit gives content-changing commands (redaction, stamps, image and text edits) exact
undo. Before the change it snapshots the page's /Contents, /Resources and /Annots keys and
every object they lead to that an edit might rewrite in place (content streams, resource
dictionaries, image and form XObjects). Undo writes the snapshot back; redo writes back the
snapshot taken after the change. Objects are never freed in the live document (Document.save
compacts a clone), so references kept in a snapshot stay valid.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

import pymupdf

from .commands import Command
from .document import Document

# ---- tokenizer ----------------------------------------------------------------------

_WS = b" \t\r\n\f\x00"
_DELIM = b"()<>[]{}/%"


@dataclass
class Token:
    kind: str  # num, name, str, hex, op, array, dict, inline (a whole BI ... EI image)
    start: int
    end: int
    raw: bytes

    @property
    def text(self) -> str:
        return self.raw.decode("latin-1")


@dataclass
class Op:
    """An operator with its operands; start/end span the operands and the operator."""

    name: str
    operands: list[Token]
    start: int
    end: int


def _skip_string(data: bytes, i: int) -> int:
    """i at '(': index after the matching ')'."""
    depth, n = 0, len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:  # backslash escapes the next byte
            i += 2
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def tokenize(data: bytes) -> list[Token]:
    """Top-level tokens of a content stream. Arrays and dictionaries are single tokens;
    an inline image (BI ... ID data EI) is one 'inline' token."""
    out: list[Token] = []
    i, n = 0, len(data)
    while i < n:
        c = data[i:i + 1]
        if c in (b" ", b"\t", b"\r", b"\n", b"\f", b"\x00"):
            i += 1
        elif c == b"%":
            while i < n and data[i] not in (10, 13):
                i += 1
        elif c == b"(":
            j = _skip_string(data, i)
            out.append(Token("str", i, j, data[i:j]))
            i = j
        elif c == b"<" and data[i:i + 2] == b"<<" or c == b"[":
            j = _skip_compound(data, i)
            out.append(Token("dict" if c == b"<" else "array", i, j, data[i:j]))
            i = j
        elif c == b"<":
            j = data.find(b">", i)
            j = n if j < 0 else j + 1
            out.append(Token("hex", i, j, data[i:j]))
            i = j
        elif c == b"/":
            j = i + 1
            while j < n and data[j] not in _WS and data[j] not in _DELIM:
                j += 1
            out.append(Token("name", i, j, data[i:j]))
            i = j
        elif c in (b"]", b">", b")", b"{", b"}"):
            i += 1  # stray delimiter: skip
        else:
            j = i
            while j < n and data[j] not in _WS and data[j] not in _DELIM:
                j += 1
            word = data[i:j]
            if word == b"BI":
                k = _inline_image_end(data, j)
                out.append(Token("inline", i, k, data[i:k]))
                i = k
                continue
            kind = "num" if re.fullmatch(rb"[+-]?(\d+\.?\d*|\.\d+)", word) else "op"
            out.append(Token(kind, i, j, word))
            i = j
    return out


def _skip_compound(data: bytes, i: int) -> int:
    """i at '[' or '<<': index after the matching close (nesting, strings respected)."""
    depth, n = 0, len(data)
    while i < n:
        if data[i] == 0x28:
            i = _skip_string(data, i)
            continue
        two = data[i:i + 2]
        if two == b"<<":
            depth += 1
            i += 2
        elif two == b">>":
            depth -= 1
            i += 2
            if depth == 0:
                return i
        elif data[i] == 0x5B:
            depth += 1
            i += 1
        elif data[i] == 0x5D:
            depth -= 1
            i += 1
            if depth == 0:
                return i
        else:
            i += 1
    return n


def _inline_image_end(data: bytes, i: int) -> int:
    """After 'BI': index after the closing 'EI' (EI must stand alone as a word)."""
    m = re.search(rb"\sID\s", data[i:])
    j = i + (m.end() if m else 0)
    while True:
        k = data.find(b"EI", j)
        if k < 0:
            return len(data)
        before = data[k - 1:k]
        after = data[k + 2:k + 3]
        if before in (b" ", b"\n", b"\r", b"\t") and (after == b"" or after in (b" ", b"\n", b"\r", b"\t")):
            return k + 2
        j = k + 2


def operations(data: bytes) -> list[Op]:
    """The stream as a list of operators with their operands."""
    ops: list[Op] = []
    operands: list[Token] = []
    for t in tokenize(data):
        if t.kind == "op":
            start = operands[0].start if operands else t.start
            ops.append(Op(t.text, operands, start, t.end))
            operands = []
        elif t.kind == "inline":
            ops.append(Op("BI", [t], t.start, t.end))
            operands = []
        else:
            operands.append(t)
    return ops


def splice(data: bytes, edits: Sequence[tuple[int, int, bytes]]) -> bytes:
    """Replace data[start:end] with new bytes, for non-overlapping (start, end, new) edits."""
    out, pos = [], 0
    for start, end, new in sorted(edits):
        out += [data[pos:start], new]
        pos = end
    out.append(data[pos:])
    return b"".join(out)


def fmt(x: float) -> str:
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def matrix_ops(m: pymupdf.Matrix) -> bytes:
    return " ".join(fmt(v) for v in (m.a, m.b, m.c, m.d, m.e, m.f)).encode() + b" cm"


# ---- page content -------------------------------------------------------------------


def _xrefs(value: str) -> list[int]:
    return [int(x) for x in re.findall(r"(\d+)\s+0\s+R", value)]


def content_xrefs(pdf: pymupdf.Document, page_xref: int) -> list[int]:
    kind, value = pdf.xref_get_key(page_xref, "Contents")
    if kind == "xref":
        x = _xrefs(value)[0]
        # /Contents may be an indirect *array* of streams.
        if pdf.xref_is_stream(x):
            return [x]
        return _xrefs(pdf.xref_object(x, compressed=True))
    return _xrefs(value) if kind == "array" else []


def read_contents(pdf: pymupdf.Document, page_xref: int) -> bytes:
    return b"\n".join(pdf.xref_stream(x) or b"" for x in content_xrefs(pdf, page_xref))


def set_contents(pdf: pymupdf.Document, page_xref: int, data: bytes) -> int:
    """Point the page at one new content stream holding `data` (old streams untouched)."""
    xref = pdf.get_new_xref()
    pdf.update_object(xref, "<<>>")
    pdf.update_stream(xref, data, compress=True)
    pdf.xref_set_key(page_xref, "Contents", f"{xref} 0 R")
    return xref


def page_resources(pdf: pymupdf.Document, page: pymupdf.Page) -> None:
    """Make the page's /Resources (and its /XObject and /Font) private direct dicts, so an
    edit that adds resources can't change other pages (see ocr._private_resources)."""
    from .ocr import _private_resources

    _private_resources(pdf, page)
    kind, value = pdf.xref_get_key(page.xref, "Resources/Font")
    if kind == "xref":
        pdf.xref_set_key(page.xref, "Resources/Font", pdf.xref_object(int(value.split()[0]), compressed=True))


# ---- snapshots ----------------------------------------------------------------------

_PAGE_KEYS = ("Contents", "Resources", "Annots")


@dataclass
class _Obj:
    source: str
    raw: bytes | None  # stream bytes as stored (still compressed), or None


@dataclass
class PageState:
    keys: dict[str, tuple[str, str]]
    objects: dict[int, _Obj] = field(default_factory=dict)


def _reachable(pdf: pymupdf.Document, page_xref: int) -> list[int]:
    """Objects an edit may rewrite in place: content streams, resource dicts, XObjects
    (and their own resources, one level down), annotation dicts and their appearances."""
    found: list[int] = []
    seen: set[int] = set()

    def add(x: int) -> None:
        if x not in seen and 0 < x < pdf.xref_length():
            seen.add(x)
            found.append(x)

    for x in content_xrefs(pdf, page_xref):
        add(x)
    for key in ("Resources", "Annots", "Contents"):
        kind, value = pdf.xref_get_key(page_xref, key)
        if kind == "xref":
            add(_xrefs(value)[0])
    for sub in ("XObject", "Font", "ExtGState"):
        kind, value = pdf.xref_get_key(page_xref, f"Resources/{sub}")
        if kind == "xref":
            add(_xrefs(value)[0])
            value = pdf.xref_object(_xrefs(value)[0], compressed=True)
        if sub == "XObject" and kind in ("xref", "dict"):
            for x in _xrefs(value):
                add(x)
                kind2, smask = pdf.xref_get_key(x, "SMask")
                if kind2 == "xref":
                    add(_xrefs(smask)[0])
    kind, value = pdf.xref_get_key(page_xref, "Annots")
    if kind == "xref":
        value = pdf.xref_object(_xrefs(value)[0], compressed=True)
    if kind in ("xref", "array"):
        for x in _xrefs(value):
            add(x)
            k, ap = pdf.xref_get_key(x, "AP/N")
            if k == "xref":
                add(_xrefs(ap)[0])
    return found


def snapshot_page(pdf: pymupdf.Document, page_xref: int) -> PageState:
    state = PageState({k: pdf.xref_get_key(page_xref, k) for k in _PAGE_KEYS})
    for x in _reachable(pdf, page_xref):
        raw = pdf.xref_stream_raw(x) if pdf.xref_is_stream(x) else None
        state.objects[x] = _Obj(pdf.xref_object(x, compressed=True), raw)
    return state


def restore_page(pdf: pymupdf.Document, page_xref: int, state: PageState) -> None:
    for x, obj in state.objects.items():
        pdf.update_object(x, obj.source)
        if obj.raw is not None:
            pdf.update_stream(x, obj.raw, compress=False)
            pdf.update_object(x, obj.source)  # update_stream may have touched /Filter, /Length
    for k, (kind, value) in state.keys.items():
        pdf.xref_set_key(page_xref, k, "null" if kind == "null" else value)


def reload_page(pdf: pymupdf.Document, index: int) -> None:
    """Make MuPDF drop its cached view of the page (annotation list) after xref edits.
    PyMuPDF refuses while other Python references to the page exist; the cache is then
    refreshed when those go away, so that case is harmless."""
    try:
        pdf.reload_page(pdf[index])
    except AssertionError:
        pass


class PageEdit(Command):
    """Base for commands that change page content. Subclasses implement apply(); this class
    snapshots the touched pages so undo and redo are exact.

    apply(doc, index, page) is called once per page; it may raise ValueError to refuse
    (the pages already changed are rolled back)."""

    label = "Edit Page"
    catalog_keys: tuple[str, ...] = ()  # document-level keys the edit may change (e.g. AcroForm/Fields)

    def __init__(self, page_ids: Sequence[int]) -> None:
        self.page_ids = list(page_ids)
        self._before: dict[int, PageState] = {}
        self._after: dict[int, PageState] = {}
        self._cat_before: dict[str, tuple[str, str]] = {}
        self._cat_after: dict[str, tuple[str, str]] = {}

    def apply(self, doc: Document, index: int, page: pymupdf.Page) -> bool:
        """Change one page. Return False if nothing changed."""
        raise NotImplementedError

    def do(self, doc: Document) -> None:
        pdf = doc.pdf
        self._before, self._after = {}, {}
        cat = pdf.pdf_catalog()
        self._cat_before = {k: pdf.xref_get_key(cat, k) for k in self.catalog_keys}
        changed: list[int] = []
        try:
            for pid in self.page_ids:
                index = doc.index_of(pid)
                page = pdf[index]
                # Recorded first, so a failure part-way through apply() is rolled back too.
                self._before[pid] = snapshot_page(pdf, page.xref)
                if self.apply(doc, index, page):
                    del page
                    reload_page(pdf, index)
                    changed.append(index)
                else:
                    del self._before[pid]
        except BaseException:
            self._rollback(doc)
            raise
        if not changed:
            raise ValueError(self.nothing_message())
        for pid in self._before:
            self._after[pid] = snapshot_page(pdf, pdf.page_xref(doc.index_of(pid)))
        self._cat_after = {k: pdf.xref_get_key(cat, k) for k in self.catalog_keys}
        doc.notify_content_changed(sorted(changed))

    def nothing_message(self) -> str:
        return "Nothing to change"

    def _rollback(self, doc: Document) -> None:
        for pid, state in self._before.items():
            index = doc.index_of(pid)
            restore_page(doc.pdf, doc.pdf.page_xref(index), state)
            reload_page(doc.pdf, index)
        self._set_catalog(doc, self._cat_before)
        self._before = {}

    @staticmethod
    def _set_catalog(doc: Document, keys: dict[str, tuple[str, str]]) -> None:
        cat = doc.pdf.pdf_catalog()
        for k, (kind, value) in keys.items():
            if kind == "null" and doc.pdf.xref_get_key(cat, k.split("/")[0])[0] == "null":
                continue  # the parent dictionary doesn't exist (any more): nothing to clear
            doc.pdf.xref_set_key(cat, k, "null" if kind == "null" else value)

    def _apply_states(self, doc: Document, states: dict[int, PageState]) -> None:
        self._set_catalog(doc, self._cat_before if states is self._before else self._cat_after)
        indices = []
        for pid, state in states.items():
            index = doc.index_of(pid)
            restore_page(doc.pdf, doc.pdf.page_xref(index), state)
            reload_page(doc.pdf, index)
            indices.append(index)
        doc.notify_content_changed(sorted(indices))

    def undo(self, doc: Document) -> None:
        self._apply_states(doc, self._before)

    def redo(self, doc: Document) -> None:
        self._apply_states(doc, self._after)
