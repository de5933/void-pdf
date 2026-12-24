"""Write the PDFs the browser test uses: python web/tests/fixtures.py <folder>"""

import sys
from pathlib import Path

import pymupdf

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)

doc = pymupdf.open()
for i in range(12):
    p = doc.new_page(width=612, height=792)
    p.insert_text((72, 90), f"Chapter {i + 1}", fontsize=28)
    p.insert_text((72, 140), "The quick brown fox jumps over the lazy dog.", fontsize=13)
p = doc[0]
for r in range(4):
    for c in range(3):
        box = pymupdf.Rect(72 + c * 120, 300 + r * 24, 192 + c * 120, 324 + r * 24)
        p.draw_rect(box)
        p.insert_text((box.x0 + 6, box.y1 - 7), ["Item", "Qty", "Price"][c] if r == 0 else f"{r * 10 + c}.50", fontsize=11)
pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 60))
pix.set_rect(pix.irect, (30, 120, 200))
p.insert_image((72, 180, 192, 240), pixmap=pix)
doc.save(out / "sample.pdf")
pix.save(out / "picture.png")

src = pymupdf.open()
p = src.new_page()
for i, line in enumerate(("Scanned invoice number 4711", "Payment is due within thirty days")):
    p.insert_text((72, 120 + 40 * i), line, fontsize=18)
scan = pymupdf.open()
scan.new_page().insert_image(p.rect, pixmap=p.get_pixmap(dpi=150))
scan.save(out / "scan.pdf")

form = pymupdf.open()
p = form.new_page()
for name, kind, rect in (("name", pymupdf.PDF_WIDGET_TYPE_TEXT, (100, 100, 300, 124)),
                         ("city", pymupdf.PDF_WIDGET_TYPE_TEXT, (100, 140, 300, 164)),
                         ("agree", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, (100, 180, 120, 200))):
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect = name, kind, pymupdf.Rect(rect)
    p.add_widget(w)
form.save(out / "form.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
