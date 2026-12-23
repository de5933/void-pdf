"""Make the app icon  ->  pdfeditor/resources/icon.{png,ico}

    python scripts/make_icon.py logo.png   from an image (transparent margins are trimmed
                                           and it is centred on a square)
    python scripts/make_icon.py            draw the original built-in icon
"""

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QPolygonF  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "pdfeditor" / "resources"
SIZES = [16, 24, 32, 48, 64, 128, 256]


def pen(color: QColor, width: float) -> QPen:
    p = QPen(color, width)
    p.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return p


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 256, size / 256)
    # Page with a folded corner.
    fold = 56
    page = QPainterPath()
    page.moveTo(44, 16)
    page.lineTo(212 - fold, 16)
    page.lineTo(212, 16 + fold)
    page.lineTo(212, 240)
    page.lineTo(44, 240)
    page.closeSubpath()
    p.setPen(pen(QColor(70, 80, 95), 8))
    p.setBrush(QColor("white"))
    p.drawPath(page)
    p.setBrush(QColor(215, 222, 232))
    p.drawPolygon(QPolygonF([QPointF(212 - fold, 16), QPointF(212 - fold, 16 + fold), QPointF(212, 16 + fold)]))
    # Text lines (dropped at tiny sizes where they'd just be noise).
    if size >= 32:
        p.setPen(pen(QColor(160, 170, 185), 10))
        for y in (84, 112, 140):
            p.drawLine(72, y, 184 if y != 140 else 150, y)
    # Red "PDF" band.
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(210, 40, 40))
    p.drawRoundedRect(QRectF(20, 160, 150, 64), 12, 12)
    p.setPen(QColor("white"))
    font = QFont("DejaVu Sans")
    font.setBold(True)
    font.setPixelSize(46)
    p.setFont(font)
    p.drawText(QRectF(20, 160, 150, 64), Qt.AlignmentFlag.AlignCenter, "PDF")
    # Pen nib, for "editor".
    p.translate(184, 172)
    p.rotate(35)
    p.setPen(pen(QColor(30, 60, 140), 4))
    p.setBrush(QColor(40, 100, 210))
    p.drawRoundedRect(QRectF(-14, -84, 28, 86), 6, 6)
    p.setBrush(QColor(245, 200, 120))
    p.drawPolygon(QPolygonF([QPointF(-14, 2), QPointF(14, 2), QPointF(0, 34)]))
    p.end()
    return img


def from_image(path: Path, size: int) -> QImage:
    """`path` trimmed to its visible pixels, centred on a transparent square, scaled to `size`."""
    src = QImage(str(path))
    if src.isNull():
        raise SystemExit(f"Cannot read image {path}")
    src = src.convertToFormat(QImage.Format.Format_ARGB32)
    if src.hasAlphaChannel():
        xs, ys = [], []
        step = max(1, min(src.width(), src.height()) // 512)  # sample big images
        for y in range(0, src.height(), step):
            for x in range(0, src.width(), step):
                if src.pixelColor(x, y).alpha() > 8:
                    xs.append(x)
                    ys.append(y)
        if xs:
            x0, y0 = max(min(xs) - step, 0), max(min(ys) - step, 0)
            x1, y1 = min(max(xs) + step, src.width() - 1), min(max(ys) + step, src.height() - 1)
            src = src.copy(x0, y0, x1 - x0 + 1, y1 - y0 + 1)
    side = max(src.width(), src.height())
    margin = round(side * 0.03)  # a little air so it doesn't touch the taskbar tile's edge
    square = QImage(side + 2 * margin, side + 2 * margin, QImage.Format.Format_ARGB32)
    square.fill(Qt.GlobalColor.transparent)
    p = QPainter(square)
    p.drawImage(margin + (side - src.width()) // 2, margin + (side - src.height()) // 2, src)
    p.end()
    return square.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path: Path, images: list[QImage]) -> None:
    """ICO with PNG-compressed entries (supported since Windows Vista)."""
    pngs = [png_bytes(i) for i in images]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries = b""
    for img, data in zip(images, pngs):
        dim = img.width() if img.width() < 256 else 0  # 0 means 256
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(header + entries + b"".join(pngs))


def main() -> None:
    _app = QGuiApplication(sys.argv)  # noqa: F841 (fonts need an app)
    OUT.mkdir(parents=True, exist_ok=True)
    if len(sys.argv) > 1:
        source = Path(sys.argv[1])
        images = [from_image(source, s) for s in SIZES]
    else:
        images = [draw(s) for s in SIZES]
    images[-1].save(str(OUT / "icon.png"))
    write_ico(OUT / "icon.ico", images)
    print(f"Wrote {OUT / 'icon.png'} and {OUT / 'icon.ico'}")


if __name__ == "__main__":
    main()
