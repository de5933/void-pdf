"""Generate a large sample PDF for manual testing: python scripts/make_sample_pdf.py out.pdf [pages]"""

import sys

import pymupdf


def main(out: str, pages: int = 150) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        w, h = (842, 595) if i % 25 == 10 else (612, 792)  # some landscape pages
        p = doc.new_page(width=w, height=h)
        p.insert_text((72, 90), f"Page {i + 1}", fontsize=36)
        for k in range(30):
            p.insert_text((72, 140 + k * 18), f"Line {k + 1}: the quick brown fox jumps over the lazy dog {i + 1}.{k + 1}", fontsize=11)
        p.draw_rect(pymupdf.Rect(60, 60, w - 60, h - 60), color=(0.2, 0.4, 0.8), width=2)
        if i == 3:
            p.set_rotation(90)
    doc.save(out)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 150)
