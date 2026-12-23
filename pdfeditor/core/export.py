"""Export pages as PNG/JPEG images."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Sequence

from .document import Document

FORMATS = {"png": "png", "jpg": "jpg", "jpeg": "jpg"}


def export_names(stem: str, indices: Sequence[int], fmt: str) -> list[str]:
    ext = FORMATS[fmt.lower()]
    width = max(len(str(max(indices) + 1)), 1)
    return [f"{stem}_p{i + 1:0{width}d}.{ext}" for i in indices]


def export_images(doc: Document, indices: Sequence[int], out_dir: str | os.PathLike, stem: str,
                  fmt: str = "png", dpi: int = 150, jpeg_quality: int = 90,
                  progress: Callable[[int], bool] | None = None) -> list[Path]:
    """Render pages to image files. `progress(n_done)` may return False to cancel."""
    fmt = fmt.lower()
    if fmt not in FORMATS:
        raise ValueError(f"Unsupported format: {fmt}")
    if not 18 <= dpi <= 1200:
        raise ValueError("DPI must be between 18 and 1200")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for n, (i, name) in enumerate(zip(indices, export_names(stem, indices, fmt))):
        if progress and progress(n) is False:
            break
        pix = doc.pdf[i].get_pixmap(dpi=dpi, alpha=False, annots=True)
        target = out_dir / name
        if FORMATS[fmt] == "jpg":
            pix.save(target, output="jpeg", jpg_quality=jpeg_quality)
        else:
            pix.save(target, output="png")
        written.append(target)
    return written
