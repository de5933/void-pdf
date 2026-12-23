"""Merge several PDFs into one; split one PDF into several."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Sequence

import pymupdf

from .pages import save_new


# ---- merge ------------------------------------------------------------------------


def merge_documents(sources: Sequence[tuple[str, pymupdf.Document]], bookmarks: bool = True) -> pymupdf.Document:
    """Concatenate (name, pdf) pairs into a new in-memory document.

    With `bookmarks`, each source gets a top-level outline entry named after it, with
    the source's own outline nested underneath.
    """
    if not sources:
        raise ValueError("Nothing to merge")
    out = pymupdf.open()
    toc: list[list] = []
    for name, src in sources:
        start = out.page_count
        out.insert_pdf(src)
        if bookmarks and src.page_count:
            toc.append([1, name, start + 1])
            for level, title, page, *_ in src.get_toc(simple=True):
                if page >= 1:
                    toc.append([level + 1, title, page + start])
    if toc:
        out.set_toc(toc)
    return out


def merge_files(paths: Sequence[str | os.PathLike], out_path: str | os.PathLike, bookmarks: bool = True) -> Path:
    docs = [(Path(p).stem, pymupdf.open(p)) for p in paths]
    try:
        merged = merge_documents(docs, bookmarks)
    finally:
        for _, d in docs:
            d.close()
    return save_new(merged, out_path)


# ---- split ------------------------------------------------------------------------


def parse_ranges(text: str, page_count: int) -> list[list[int]]:
    """Parse "1-3, 4-10, 12, 15-" into 0-based page groups, one group per output file.

    Raises ValueError with a user-facing message on bad input.
    """
    groups: list[list[int]] = []
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not parts:
        raise ValueError("Enter at least one page range")
    for part in parts:
        m = re.fullmatch(r"(\d+)?\s*(-)?\s*(\d+)?", part)
        if not m or (m.group(2) is None and m.group(3) is not None) or not (m.group(1) or m.group(3)):
            raise ValueError(f"Invalid range: '{part}'")
        if m.group(2) is None:
            a = b = int(m.group(1))
        else:
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(3)) if m.group(3) else page_count
        if not 1 <= a <= page_count or not 1 <= b <= page_count:
            raise ValueError(f"'{part}' is outside 1-{page_count}")
        if a > b:
            raise ValueError(f"'{part}' runs backwards")
        groups.append(list(range(a - 1, b)))
    return groups


def every_n_pages(page_count: int, n: int) -> list[list[int]]:
    if n < 1:
        raise ValueError("N must be at least 1")
    return [list(range(i, min(i + n, page_count))) for i in range(0, page_count, n)]


def one_per_page(page_count: int) -> list[list[int]]:
    return every_n_pages(page_count, 1)


def split_output_names(stem: str, groups: Sequence[Sequence[int]]) -> list[str]:
    names = []
    for g in groups:
        a, b = g[0] + 1, g[-1] + 1
        names.append(f"{stem}_p{a}.pdf" if a == b else f"{stem}_p{a}-{b}.pdf")
    # Overlapping ranges can repeat a name; disambiguate.
    seen: dict[str, int] = {}
    for i, n in enumerate(names):
        if n in seen:
            seen[n] += 1
            names[i] = n[:-4] + f"_{seen[n]}.pdf"
        else:
            seen[n] = 1
    return names


def split_document(pdf: pymupdf.Document, groups: Sequence[Sequence[int]], out_dir: str | os.PathLike,
                   stem: str) -> list[Path]:
    """Write one PDF per page group into out_dir. Returns the written paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for group, name in zip(groups, split_output_names(stem, groups)):
        part = pymupdf.open()
        if list(group) == list(range(group[0], group[-1] + 1)):
            part.insert_pdf(pdf, from_page=group[0], to_page=group[-1])
        else:
            for i in group:
                part.insert_pdf(pdf, from_page=i, to_page=i)
        written.append(save_new(part, out_dir / name))
    return written
