"""Extract the pictures embedded in PDF pages (photos, logos, scans) as image files.

JPEG and JPEG 2000 images are saved as they are stored, without re-compression, unless
PNG is asked for. Everything else (and anything with transparency) becomes PNG; CMYK is
converted to RGB, since most viewers can't show CMYK PNGs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import pymupdf

from .document import Document

PASSTHROUGH = {"jpeg": "jpg", "jpx": "jp2"}  # formats kept byte-for-byte in "original" mode


@dataclass(frozen=True)
class EmbeddedImage:
    page: int  # first page it appears on (0-based)
    xref: int
    smask: int
    width: int
    height: int


def list_images(doc: Document, indices: Sequence[int], min_size: int = 0, once: bool = True) -> list[EmbeddedImage]:
    """Images used on the given pages, in page order. With `once`, an image used on several
    pages (a logo in every header) is listed only the first time. Images smaller than
    `min_size` pixels in both dimensions (icons, bullets, spacers) are skipped."""
    seen: set[int] = set()
    found = []
    for index in indices:
        for item in doc.pdf[index].get_images(full=True):
            xref, smask, width, height = item[0], item[1], item[2], item[3]
            if xref == 0 or (once and xref in seen):
                continue
            seen.add(xref)
            if width < min_size and height < min_size:
                continue
            found.append(EmbeddedImage(index, xref, smask, width, height))
    return found


def image_name(stem: str, page: int, number: int, ext: str) -> str:
    """stem_p3_1.jpg: page (1-based), then the image's number on that page."""
    return f"{stem}_p{page + 1}_{number}.{ext}"


def _encode(pdf: pymupdf.Document, img: EmbeddedImage, png_only: bool) -> tuple[bytes, str]:
    if not png_only and not img.smask:
        info = pdf.extract_image(img.xref)
        if info and info.get("ext") in PASSTHROUGH:
            return info["image"], PASSTHROUGH[info["ext"]]
    pix = pymupdf.Pixmap(pdf, img.xref)
    if img.smask:
        try:
            pix = pymupdf.Pixmap(pix, pymupdf.Pixmap(pdf, img.smask))  # add the transparency mask
        except (RuntimeError, ValueError):
            pass  # mask doesn't match (rare); save without transparency
    if pix.colorspace is not None and pix.colorspace.n not in (1, 3):  # CMYK, or other
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    elif pix.colorspace is None and not pix.alpha:  # a stencil mask on its own
        pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
    return pix.tobytes("png"), "png"


def extract_images(doc: Document, images: Sequence[EmbeddedImage], out_dir: str | os.PathLike, stem: str,
                   png_only: bool = False, progress: Callable[[int], bool] | None = None) -> list[Path]:
    """Write the images to out_dir; returns the files written. `progress(n_done)` may
    return False to stop early."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    per_page: dict[int, int] = {}
    for n, img in enumerate(images):
        data, ext = _encode(doc.pdf, img, png_only)
        per_page[img.page] = per_page.get(img.page, 0) + 1
        path = out / image_name(stem, img.page, per_page[img.page], ext)
        path.write_bytes(data)
        written.append(path)
        if progress is not None and progress(n + 1) is False:
            break
    return written


def encode_image(doc: Document, img: EmbeddedImage, png_only: bool = False) -> tuple[bytes, str]:
    """The image's file bytes and extension ("jpg", "jp2" or "png"), as extract_images writes."""
    return _encode(doc.pdf, img, png_only)


def image_at(doc: Document, index: int, point: tuple[float, float]) -> tuple[EmbeddedImage, tuple] | None:
    """The topmost picture in the page content under a point (displayed coordinates), with
    its displayed rect; None if there is none (or it is an inline image, which has no xref)."""
    page = doc.pdf[index]
    p = pymupdf.Point(point)
    for info in reversed(page.get_image_info(xrefs=True)):
        rect = pymupdf.Rect(info["bbox"]) * page.rotation_matrix
        if info.get("xref") and rect.contains(p):
            xref = info["xref"]
            smask = next((i[1] for i in page.get_images(full=True) if i[0] == xref), 0)
            return EmbeddedImage(index, xref, smask, info["width"], info["height"]), tuple(rect)
    return None


def annotation_image(doc: Document, index: int, nm: str) -> EmbeddedImage | None:
    """The picture shown by an image or signature annotation this app placed (its
    appearance is a form that draws one image, /Im)."""
    from .annotations import _annot_by_nm

    pdf = doc.pdf
    xref = _annot_by_nm(pdf[index], nm).xref
    kind, ap = pdf.xref_get_key(xref, "AP/N")
    if kind != "xref":
        return None
    form = int(ap.split()[0])
    kind, im = pdf.xref_get_key(form, "Resources/XObject/Im")
    if kind != "xref":
        return None
    im = int(im.split()[0])
    kind, sm = pdf.xref_get_key(im, "SMask")
    smask = int(sm.split()[0]) if kind == "xref" else 0
    width, height = (int(pdf.xref_get_key(im, k)[1]) for k in ("Width", "Height"))
    return EmbeddedImage(index, im, smask, width, height)
