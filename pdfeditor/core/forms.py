"""Fillable form fields (AcroForm): listing, filling with undo, flattening.

Fields are addressed by (page_id, ordinal), where ordinal is the widget's position among
its page's widgets. Object numbers can't be used: undoing a page delete re-inserts copies
of the page's objects, but keeps the widget order.

A field can have several widgets (the same name printed on two pages, or the buttons of a
radio group); they share a parent dictionary that holds the value (/V). Filling a field
updates every widget of the field so all copies show the new value.

Undo snapshots the keys of every widget and field dictionary a change touches (except the
structural /P, /Parent and /Kids links). PyMuPDF writes appearance streams as new objects
and objects are never freed in the live document, so restoring the keys restores the old
appearance exactly.

Coordinates are displayed page coordinates (rotation applied), as in annotations.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

from .annotations import RectT, _to_display_rect
from .commands import Command
from .document import Document

FF_READONLY = 1 << 0
FF_MULTILINE = 1 << 12
FF_PASSWORD = 1 << 13
FF_EDIT = 1 << 18  # combo box that also accepts typed text

_KINDS = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text",
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "listbox",
    pymupdf.PDF_WIDGET_TYPE_BUTTON: "button",
    pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
}
FILLABLE_KINDS = ("text", "checkbox", "radio", "combobox", "listbox")
_SKIP = {"P", "Parent", "Kids"}


@dataclass
class FieldInfo:
    ordinal: int  # position among the page's widgets
    name: str
    kind: str  # one of _KINDS' values, or "unknown"
    rect: RectT  # displayed coords
    value: str = ""  # text / export value of the chosen option; "" when empty
    checked: bool = False  # checkbox and radio: this widget is on
    options: list[tuple[str, str]] = field(default_factory=list)  # (export value, display text)
    flags: int = 0
    max_len: int = 0
    fontsize: float = 0.0  # 0 = auto

    @property
    def readonly(self) -> bool:
        return bool(self.flags & FF_READONLY)

    @property
    def fillable(self) -> bool:
        return self.kind in FILLABLE_KINDS and not self.readonly

    @property
    def multiline(self) -> bool:
        return self.kind == "text" and bool(self.flags & FF_MULTILINE)

    @property
    def password(self) -> bool:
        return self.kind == "text" and bool(self.flags & FF_PASSWORD)

    @property
    def editable_choice(self) -> bool:
        return self.kind == "combobox" and bool(self.flags & FF_EDIT)

    def display_value(self) -> str:
        return next((d for e, d in self.options if e == self.value), self.value)


# ---- low-level helpers --------------------------------------------------------------


def _widgets(page: pymupdf.Page) -> list[pymupdf.Widget]:
    return list(page.widgets())


def _widget(page: pymupdf.Page, ordinal: int) -> pymupdf.Widget:
    for k, w in enumerate(page.widgets()):
        if k == ordinal:
            return w
    raise KeyError("Form field not found on page")


def _ref(pdf: pymupdf.Document, xref: int, key: str) -> int | None:
    kind, value = pdf.xref_get_key(xref, key)
    return int(value.split()[0]) if kind == "xref" else None


def _field_xref(pdf: pymupdf.Document, xref: int) -> int:
    """The dictionary holding the field's value: the widget itself, or the nearest
    ancestor with a name (/T) when the widget is a nameless kid."""
    seen = {xref}
    while pdf.xref_get_key(xref, "T")[0] == "null":
        parent = _ref(pdf, xref, "Parent")
        if parent is None or parent in seen:
            break
        seen.add(parent)
        xref = parent
    return xref


def _state(pdf: pymupdf.Document, xref: int) -> str:
    kind, value = pdf.xref_get_key(xref, "AS")
    return value.lstrip("/") if kind == "name" else "Off"


def _pdf_name(s: str) -> str:
    """'/'-prefixed PDF name, with delimiters and non-printing bytes #-escaped."""
    out = []
    for b in s.encode("utf-8"):
        c = chr(b)
        out.append(f"#{b:02X}" if b < 33 or b > 126 or c in "#/()<>[]{}%" else c)
    return "/" + "".join(out)


def _options(w: pymupdf.Widget) -> list[tuple[str, str]]:
    out = []
    for v in w.choice_values or []:
        if isinstance(v, (list, tuple)):
            export, shown = (str(v[0]), str(v[1])) if len(v) > 1 else (str(v[0]), str(v[0]))
        else:
            export = shown = str(v)
        out.append((export, shown))
    return out


def _info(pdf: pymupdf.Document, page: pymupdf.Page, k: int, w: pymupdf.Widget) -> FieldInfo:
    kind = _KINDS.get(w.field_type, "unknown")
    value, checked = "", False
    if kind in ("checkbox", "radio"):
        checked = _state(pdf, w.xref) != "Off"
    elif kind in ("text", "combobox", "listbox"):
        v = w.field_value
        if isinstance(v, (list, tuple)):  # multi-select list box: first choice
            v = v[0] if v else ""
        value = "" if v in (None, False) else str(v)
    return FieldInfo(k, w.field_name or "", kind, _to_display_rect(page, w.rect), value, checked,
                     _options(w) if kind in ("combobox", "listbox") else [], int(w.field_flags or 0),
                     int(w.text_maxlen or 0) if kind == "text" else 0, float(w.text_fontsize or 0))


def list_fields(doc: Document, index: int) -> list[FieldInfo]:
    """Form fields on a page, in the page's widget order."""
    page = doc.pdf[index]
    if not page.first_widget:
        return []
    return [_info(doc.pdf, page, k, w) for k, w in enumerate(page.widgets())]


def has_form_fields(doc: Document) -> bool:
    return any(doc.pdf[i].first_widget for i in range(doc.page_count))


# ---- the widgets of one field ------------------------------------------------------


@dataclass
class _Member:
    page_id: int
    ordinal: int
    xref: int


def _members(doc: Document, page_id: int, ordinal: int) -> tuple[list[_Member], list[int]]:
    """All widgets of the field (the clicked one first) and the distinct value holders."""
    pdf = doc.pdf
    index = doc.index_of(page_id)
    page = pdf[index]
    target = _widget(page, ordinal)
    holder = _field_xref(pdf, target.xref)
    name, ftype, target_xref = target.field_name, target.field_type, target.xref

    # Pages to search: this one, plus those of the holder's kids (found through /P).
    pages = {index}
    if holder != target_xref:
        kids_kind, kids = pdf.xref_get_key(holder, "Kids")
        if kids_kind == "array":
            by_xref = {pdf.page_xref(i): i for i in range(doc.page_count)}
            for kid in (int(x) for x in kids.strip("[]").split()[::3] if x.isdigit()):
                p = _ref(pdf, kid, "P")
                if p in by_xref:
                    pages.add(by_xref[p])

    members = [_Member(page_id, ordinal, target_xref)]
    holders = [holder]
    ids = doc.page_ids
    for i in sorted(pages):
        for k, w in enumerate(_widgets(pdf[i])):
            if w.xref == target_xref:
                continue
            h = _field_xref(pdf, w.xref)
            # Same parent, or (a common malformation) same-named separate fields of one type.
            if h == holder or (holder == target_xref and h == w.xref and w.field_name == name
                               and w.field_type == ftype):
                members.append(_Member(ids[i], k, w.xref))
                if h not in holders:
                    holders.append(h)
    return members, holders


# ---- the fill command ---------------------------------------------------------------


def _snap(pdf: pymupdf.Document, xref: int) -> dict[str, tuple[str, str]]:
    return {k: pdf.xref_get_key(xref, k) for k in pdf.xref_get_keys(xref) if k not in _SKIP}


def _put(pdf: pymupdf.Document, xref: int, keys: dict[str, tuple[str, str]]) -> None:
    for k in pdf.xref_get_keys(xref):
        if k not in _SKIP and k not in keys:
            pdf.xref_set_key(xref, k, "null")
    for k, (kind, value) in keys.items():
        pdf.xref_set_key(xref, k, pymupdf.get_pdf_str(value) if kind == "string" else value)


class SetFieldValue(Command):
    """Fill one field. `value` is text (text field), the export value (combo/list box),
    or a bool (checkbox; for a radio button True selects it)."""

    def __init__(self, page_id: int, ordinal: int, value: str | bool, label: str = "Fill Form Field") -> None:
        self.page_id, self.ordinal, self.value, self.label = page_id, ordinal, value, label
        # (page_id, ordinal, holder?) -> keys; holder? means the widget's value dictionary.
        self._before: dict[tuple[int, int, bool], dict] = {}
        self._after: dict[tuple[int, int, bool], dict] = {}

    def _xref(self, doc: Document, key: tuple[int, int, bool]) -> int:
        page_id, ordinal, holder = key
        page = doc.pdf[doc.index_of(page_id)]
        xref = _widget(page, ordinal).xref
        return _field_xref(doc.pdf, xref) if holder else xref

    def do(self, doc: Document) -> None:
        pdf = doc.pdf
        members, holders = _members(doc, self.page_id, self.ordinal)
        keys: dict[tuple[int, int, bool], int] = {}
        for m in members:
            keys[(m.page_id, m.ordinal, False)] = m.xref
            h = _field_xref(pdf, m.xref)
            if h != m.xref and h not in keys.values():
                keys[(m.page_id, m.ordinal, True)] = h
        self._before = {k: _snap(pdf, x) for k, x in keys.items()}
        try:
            self._fill(doc, members, holders)
        except BaseException:
            self._restore(doc, self._before)
            raise
        self._after = {k: _snap(pdf, x) for k, x in keys.items()}
        self._finish(doc)

    def _fill(self, doc: Document, members: list[_Member], holders: list[int]) -> None:
        pdf = doc.pdf
        # Widgets only hold a weak reference to their page: keep the pages alive.
        pages = {pid: pdf[doc.index_of(pid)] for pid in {self.page_id, *(m.page_id for m in members)}}
        target = _widget(pages[self.page_id], self.ordinal)
        kind = _KINDS.get(target.field_type, "unknown")
        if kind not in FILLABLE_KINDS:
            raise ValueError("This kind of form field can't be filled in")
        if kind in ("checkbox", "radio"):
            on = target.on_state()
            if not isinstance(on, str) or on in ("", "Off"):
                raise ValueError("This check box has no 'on' appearance")
            chosen = on if self.value else "Off"
            for m in members:
                w = _widget(pages[m.page_id], m.ordinal)
                if kind == "radio":
                    state = chosen if w.on_state() == chosen else "Off"
                else:  # a checkbox's widgets may name their 'on' state differently
                    state = (w.on_state() or "Off") if self.value else "Off"
                pdf.xref_set_key(m.xref, "AS", _pdf_name(state))
            for h in holders:
                pdf.xref_set_key(h, "V", _pdf_name(chosen))
        else:
            text = str(self.value)
            for m in members:
                w = _widget(pages[m.page_id], m.ordinal)
                w.field_value = text
                w.update()

    def _restore(self, doc: Document, snaps: dict) -> None:
        # Value holders last: a widget's snapshot never contains its parent's keys.
        for key in sorted(snaps, key=lambda k: k[2]):
            _put(doc.pdf, self._xref(doc, key), snaps[key])

    def _finish(self, doc: Document) -> None:
        indices = sorted({doc.index_of(pid) for pid, _, _ in self._before})
        for i in indices:
            doc.pdf.reload_page(doc.pdf[i])
        doc.notify_content_changed(indices)

    def undo(self, doc: Document) -> None:
        self._restore(doc, self._before)
        self._finish(doc)

    def redo(self, doc: Document) -> None:
        self._restore(doc, self._after)
        self._finish(doc)


# ---- deleting and restoring pages ---------------------------------------------------


def _refs(value: str) -> list[int]:
    nums = value.strip("[]").split()
    return [int(nums[i]) for i in range(0, len(nums) - 2, 3) if nums[i + 2] == "R"]


def _ref_array(xrefs: list[int]) -> str:
    return "[" + " ".join(f"{x} 0 R" for x in xrefs) + "]"


@dataclass
class DetachedFields:
    """What detach_page_fields() changed, so reattach_page_fields() can undo it."""

    widgets: list[list[int]]  # per deleted page (ascending), its widget xrefs in order
    arrays: dict[tuple[int, str], str]  # (xref, key) -> original /Fields or /Kids array


def detach_page_fields(pdf: pymupdf.Document, indices: list[int]) -> DetachedFields | None:
    """Before deleting pages: take their widgets out of the form's field tree.

    MuPDF leaves a deleted page's fields in /AcroForm/Fields, so the saved file keeps
    orphan fields, and putting the page back (undo) makes MuPDF rename the restored
    copies ("name [14]"), which splits them from the original field.
    """
    widgets = []
    for i in indices:
        page = pdf[i]
        widgets.append([w.xref for w in page.widgets()])
    gone = {x for page in widgets for x in page}
    if not gone:
        return None
    arrays: dict[tuple[int, str], str] = {}

    def prune(xref: int, key: str) -> list[int]:
        kind, value = pdf.xref_get_key(xref, key)
        if kind != "array":
            return []
        refs = _refs(value)
        keep = [x for x in refs if x not in gone]
        if len(keep) != len(refs):
            arrays.setdefault((xref, key), value)
            pdf.xref_set_key(xref, key, _ref_array(keep))
        return keep

    # Bottom-up: a parent left without kids is removed from its own parent too.
    todo = list(gone)
    while todo:
        x = todo.pop()
        parent = _ref(pdf, x, "Parent")
        if parent is not None and parent not in gone and not prune(parent, "Kids"):
            gone.add(parent)
            todo.append(parent)
    prune(pdf.pdf_catalog(), "AcroForm/Fields")
    return DetachedFields(widgets, arrays)


def reattach_page_fields(pdf: pymupdf.Document, state: DetachedFields | None, indices: list[int]) -> None:
    """After undo re-inserted copies of the pages at `indices`: put the copies' widgets
    where the originals were in the field tree, with the originals' exact keys."""
    if state is None:
        return
    mapping: dict[int, int] = {}
    for i, old in zip(indices, state.widgets):
        page = pdf[i]
        new = [w.xref for w in page.widgets()]
        if len(new) == len(old):  # otherwise not a faithful copy: leave MuPDF's result
            mapping.update(zip(old, new))
    for old, new in mapping.items():
        for k in pdf.xref_get_keys(new):
            if k != "P":
                pdf.xref_set_key(new, k, "null")
        for k in pdf.xref_get_keys(old):
            if k != "P":
                kind, value = pdf.xref_get_key(old, k)
                pdf.xref_set_key(new, k, pymupdf.get_pdf_str(value) if kind == "string" else value)
    for (xref, key), value in state.arrays.items():
        pdf.xref_set_key(xref, key, _ref_array([mapping.get(x, x) for x in _refs(value)]))


# ---- flattening ---------------------------------------------------------------------


def flatten_forms(pdf: pymupdf.Document) -> int:
    """Burn every form field's current appearance into its page and drop the form, so
    the saved values can no longer be changed. Other annotations stay live. Meant for
    the throwaway copy Document.save() writes, never the live document."""
    count = sum(1 for i in range(pdf.page_count) for _ in pdf[i].widgets())
    if count:
        pdf.bake(annots=False, widgets=True)
    return count
