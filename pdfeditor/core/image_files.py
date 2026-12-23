"""Picture files (photos, scans, screenshots) as PDF pages, or prepared for placing on one.

Each image becomes one page (a multi-page TIFF, one page per frame) sized from the
image's resolution, scaled down to fit A4 if it would be bigger: a phone photo at 72 dpi
would otherwise make a page over a metre wide. JPEGs are embedded as they are, without
re-compression, and the EXIF orientation of phone photos is respected.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

import pymupdf

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".jpe", ".png", ".tif", ".tiff", ".bmp", ".gif", ".jp2", ".jpx", ".jxr"}
IMAGE_FILTER = "Images (" + " ".join(f"*{s}" for s in sorted(IMAGE_SUFFIXES)) + ")"
A4 = (595.0, 842.0)


def is_image_file(path: str | os.PathLike) -> bool:
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


def _open_image(data: bytes, name: str) -> pymupdf.Document:
    """The image as a PDF: one page per frame, at the image's resolution, upright."""
    try:
        img = pymupdf.open(stream=data, filetype=Path(name).suffix.lstrip(".").lower() or "png")
        try:
            pdf = pymupdf.open("pdf", img.convert_to_pdf())
        finally:
            img.close()
    except Exception as e:  # MuPDF raises various types for unreadable images
        raise ValueError(f"{name} isn't a readable image.") from e
    if pdf.page_count == 0:
        raise ValueError(f"{name} isn't a readable image.")
    return pdf


def fit_page_size(width: float, height: float, limit: tuple[float, float] = A4) -> tuple[float, float]:
    """(width, height) scaled down, keeping the aspect, to fit `limit` in the image's own
    orientation (landscape pictures get a landscape page)."""
    lw, lh = sorted(limit, reverse=width > height)
    scale = min(1.0, lw / width, lh / height)
    return width * scale, height * scale


def images_to_pdf(files: Sequence[str | os.PathLike | tuple[str, bytes]]) -> pymupdf.Document:
    """A new PDF with a page per image (files as paths, or (name, bytes) pairs)."""
    out = pymupdf.open()
    try:
        for f in files:
            name, data = (f if isinstance(f, tuple) else (Path(f).name, Path(f).read_bytes()))
            src = _open_image(data, name)
            try:
                for i, page in enumerate(src):
                    w, h = fit_page_size(page.rect.width, page.rect.height)
                    if (w, h) == (page.rect.width, page.rect.height):
                        out.insert_pdf(src, from_page=i, to_page=i)
                    else:
                        out.new_page(width=w, height=h).show_pdf_page(pymupdf.Rect(0, 0, w, h), src, i)
            finally:
                src.close()
    except BaseException:
        out.close()
        raise
    return out


def _is_jpeg(data: bytes) -> bool:
    return data[:2] == b"\xff\xd8"


def upright_image(data: bytes, name: str = "image.png") -> bytes:
    """Image bytes ready to place on a page: the first frame, turned upright if the file
    has an EXIF orientation (phone photos). Unchanged when nothing needs doing."""
    pdf = _open_image(data, name)
    try:
        page = pdf[0]
        # convert_to_pdf draws the image with one `cm`; anything but a plain scale means
        # MuPDF is rotating or mirroring it for the EXIF orientation.
        ops = page.read_contents().split()
        upright = len(ops) > 8 and ops[2:4] == [b"0", b"0"] and float(ops[1]) > 0 and float(ops[4]) > 0
        if upright:
            return data
        xref, smask, width, height = page.get_images(full=True)[0][:4]
        zoom = max(width, height) / max(page.rect.width, page.rect.height)  # full resolution
        rendered = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=bool(smask))
        return rendered.tobytes("jpeg", jpg_quality=92) if _is_jpeg(data) and not smask else rendered.tobytes("png")
    finally:
        pdf.close()


def natural_size(data: bytes) -> tuple[float, float]:
    """Size in points at the image's own resolution (96 dpi when it doesn't say)."""
    pix = pymupdf.Pixmap(data)
    xres = pix.xres if pix.xres and pix.xres > 1 else 96
    yres = pix.yres if pix.yres and pix.yres > 1 else 96
    return pix.width * 72 / xres, pix.height * 72 / yres
