"""Find tables in PDF pages and write them to an Excel workbook (.xlsx, via openpyxl).

Detection uses PyMuPDF's table finder: "lines" finds ruled tables (cell borders drawn
as vector lines) reliably; "text" also finds tables laid out only by alignment, which
is a heuristic and may pull in surrounding text. Scanned pages have no text, so they
need OCR first.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import pymupdf

from .document import Document

pymupdf.no_recommend_layout()  # find_tables otherwise prints an advert to stdout

Cell = str | int | float | None


@dataclass
class FoundTable:
    page: int  # 0-based page index
    number: int  # 1-based table number on that page
    rows: list[list[str]]

    @property
    def caption(self) -> str:
        return f"Page {self.page + 1}, table {self.number}"


def find_tables(doc: Document, indices: Sequence[int], detect_unruled: bool = False,
                progress: Callable[[int], bool] | None = None) -> list[FoundTable]:
    """Tables on the given pages, in page order. With detect_unruled, pages where no ruled
    table is found are also searched for tables aligned only by whitespace.
    `progress(n_done)` may return False to stop early."""
    found: list[FoundTable] = []
    for n, index in enumerate(indices):
        page = doc.pdf[index]
        tables = page.find_tables(strategy="lines").tables
        if not tables and detect_unruled:
            tables = page.find_tables(strategy="text").tables
        number = 0
        for table in tables:
            rows = _clean(table.extract())
            if rows and (len(rows) > 1 or len(rows[0]) > 1):  # a lone cell isn't a table
                number += 1
                found.append(FoundTable(index, number, rows))
        if progress is not None and progress(n + 1) is False:
            break
    return found


def _clean(rows: list[list[str | None]]) -> list[list[str]]:
    """Normalise cell text and drop rows/columns that are entirely empty (the text
    strategy produces many)."""
    rows = [[(c or "").strip() for c in row] for row in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    keep = [c for c in range(width) if any(r[c] for r in rows)]
    return [[r[c] for c in keep] for r in rows]


_NUMBER = re.compile(r"""^(?P<neg>-|\()?\s*(?P<cur>[$€£¥])?\s*
                         (?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)
                         \s*(?P<pct>%)?\s*(?P<close>\))?$""", re.X)


def to_number(text: str) -> tuple[int | float, str] | None:
    """Parse "1,250.00", "(450)", "-3", "12%", "€1,250" into (value, Excel number format).
    None if the text isn't a plain number (dates, codes with letters, etc. stay text)."""
    m = _NUMBER.match(text.strip())
    if not m or (m["neg"] == "(") != bool(m["close"]):
        return None
    raw = m["num"].replace(",", "")
    # Leading zeros usually mean an ID ("007", "0123"), not a quantity.
    if len(raw) > 1 and raw[0] == "0" and raw[1] != ".":
        return None
    value: int | float = float(raw) if "." in raw else int(raw)
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    if m["neg"]:
        value = -value
    fmt = ("#,##0" if "," in m["num"] or m["cur"] else "0") + ("." + "0" * decimals if decimals else "")
    if m["cur"]:
        fmt = f'"{m["cur"]}"{fmt}'
    if m["pct"]:
        value = value / 100
        fmt = "0" + ("." + "0" * decimals if decimals else "") + "%"
    if m["neg"] == "(":
        fmt = f"{fmt};({fmt})"
    return value, fmt


def write_xlsx(tables: Sequence[FoundTable], path: str | os.PathLike, one_sheet: bool = False,
               convert_numbers: bool = True) -> Path:
    """Write tables to `path`: one worksheet per table, or all on one sheet separated by
    captions. Written to a temp file first, then moved into place."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    if not tables:
        raise ValueError("No tables to export")
    wb = Workbook()
    bold, wrap = Font(bold=True), Alignment(wrap_text=True, vertical="top")

    def put(ws, row0: int, table: FoundTable) -> int:
        for r, values in enumerate(table.rows):
            for c, text in enumerate(values):
                cell = ws.cell(row=row0 + r, column=c + 1)
                parsed = to_number(text) if convert_numbers and r > 0 else None
                if parsed is not None:
                    cell.value, cell.number_format = parsed
                else:
                    cell.value = text or None
                    if "\n" in text:
                        cell.alignment = wrap
                if r == 0:
                    cell.font = bold  # first row is usually the header
        return row0 + len(table.rows)

    if one_sheet:
        ws = wb.active
        ws.title = "Tables"
        row = 1
        for t in tables:
            ws.cell(row=row, column=1, value=t.caption).font = Font(bold=True, italic=True)
            row = put(ws, row + 1, t) + 1
        _fit_columns(ws, get_column_letter)
    else:
        wb.remove(wb.active)
        for t in tables:
            ws = wb.create_sheet(f"p{t.page + 1} t{t.number}")  # short, unique, valid
            put(ws, 1, t)
            ws.freeze_panes = "A2"
            _fit_columns(ws, get_column_letter)

    target = Path(path).resolve()
    fd, tmp = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".xlsx", dir=target.parent)
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


def _fit_columns(ws, get_column_letter) -> None:
    widths: dict[int, int] = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None:
                longest = max(len(line) for line in str(cell.value).split("\n"))
                widths[cell.column] = max(widths.get(cell.column, 0), longest)
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = min(max(w + 2, 8), 60)
