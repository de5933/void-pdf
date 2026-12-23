"""Download Tesseract language data (tessdata_fast 4.1.0) for OCR.

    python scripts/get_tessdata.py              # English, bundled with the app
    python scripts/get_tessdata.py deu fra      # more languages into the bundle

The app can also download languages itself (Pages > Recognize Text > Add Language),
into %APPDATA%\\PDFEditor\\tessdata.
"""

import sys
import urllib.request
from pathlib import Path

URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/{}.traineddata"
DEST = Path(__file__).resolve().parent.parent / "pdfeditor" / "resources" / "tessdata"


def main(langs: list[str]) -> None:
    DEST.mkdir(parents=True, exist_ok=True)
    for lang in langs or ["eng"]:
        out = DEST / f"{lang}.traineddata"
        print(f"{lang}: {URL.format(lang)}")
        with urllib.request.urlopen(URL.format(lang), timeout=60) as r:
            out.write_bytes(r.read())
        print(f"  -> {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv[1:])
