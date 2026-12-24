"""Build the browser version of Void PDF into web/dist (static files; host them anywhere).

    python web/build.py            build
    python web/build.py --serve    build, then serve at http://localhost:8000

Needs only Python: third-party files are downloaded once into web/.cache, checked against
the SHA-256 pinned below, and copied into the site, so the app never loads anything from
another server. pdfeditor/core is shared with the desktop app and packed as it is.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import io
import json
import shutil
import tarfile
import urllib.request
import zipfile
from pathlib import Path

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
CACHE = WEB / ".cache"
DIST = WEB / "dist"

PYODIDE = "0.29.5"  # its Python/Emscripten ABI (cp313, 2025_0) must match PyMuPDF's wasm wheel
TESSERACT = "7.0.0"
NPM = "https://registry.npmjs.org"
PYPI = "https://files.pythonhosted.org/packages"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full"

# npm tarballs: folder in vendor/ -> (url, sha256, files to keep)
TARBALLS = {
    f"pyodide-{PYODIDE}": (
        f"{NPM}/pyodide/-/pyodide-{PYODIDE}.tgz",
        "6749b10ee515a1458ecea36d860c8ce2a48366e85b3f92d749ad1840e4aff181",
        ["pyodide.mjs", "pyodide.asm.js", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip"]),
    f"tesseract-{TESSERACT}": (
        f"{NPM}/tesseract.js/-/tesseract.js-{TESSERACT}.tgz",
        "9a93bf51c3387f945d10a24bf8b3a4bf2e45c7c7161b8242aafbaf9d3c4b606a",
        ["dist/tesseract.esm.min.js", "dist/worker.min.js"]),
    f"tesseract-core-{TESSERACT}": (
        f"{NPM}/tesseract.js-core/-/tesseract.js-core-{TESSERACT}.tgz",
        "ba584355515eaff877552022853c0e71f2cb70466e759d1d6940484929718ee0",
        ["tesseract-core-lstm.wasm.js", "tesseract-core-simd-lstm.wasm.js",
         "tesseract-core-relaxedsimd-lstm.wasm.js"]),
}

# Python wheels: url -> sha256. PyMuPDF, pdf2docx, python-docx and openpyxl match pyproject.toml.
WHEELS = {
    f"{PYPI}/58/8c/d897dcd32a25b58186c968b15ce4324ca029e9d96460de12325314e390be/"
    "pymupdf-1.28.2-cp313-abi3-pyemscripten_2025_0_wasm32.whl":
        "2e1b574c0fd2cb238021033fd3c0f9c4388816638df064e4bfb56d9d81736dc8",
    f"{PYPI}/71/4d/4041fddff079a2cd0c87612afe74a16d2cf032b2aa73ecddbc6bca2a04fe/pdf2docx-0.5.13-py3-none-any.whl":
        "a293e9e78d89b12a4a43fcefba1346de220681c3daf20b8a7d3e1fce77f0fe97",
    f"{PYPI}/d0/00/1e03a4989fa5795da308cd774f05b704ace555a70f9bf9d3be057b680bcf/python_docx-1.2.0-py3-none-any.whl":
        "3fd478f3250fbbbfd3b94fe1e985955737c145627498896a8a6bf81f4baf66c7",
    f"{PYPI}/c0/da/977ded879c29cbd04de313843e76868e6e13408a94ed6b987245dc7c8506/openpyxl-3.1.5-py2.py3-none-any.whl":
        "5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2",
    f"{PYPI}/c1/8b/5fe2cc11fee489817272089c4203e679c63b570a5aaeb18d852ae3cbba6a/et_xmlfile-2.0.0-py3-none-any.whl":
        "7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa",
    f"{PYPI}/e5/4c/93d0f85318da65923e4b91c1c2ff03d8a458cbefebe3bc612a6693c7906d/fire-0.7.1-py3-none-any.whl":
        "e43fd8a5033a9001e7e2973bab96070694b9f12f2e0ecf96d4683971b5ab1882",
    f"{PYPI}/4f/bd/de8d508070629b6d84a30d01d57e4a65c69aa7f5abe7560b8fad3b50ea59/termcolor-3.1.0-py3-none-any.whl":
        "591dd26b5c2ce03b9e43f391264626557873ce1d379019786f99b0c2bee140aa",
    # Compiled for Pyodide by the Pyodide project (hashes from its pyodide-lock.json).
    f"{CDN}/numpy-2.2.5-cp313-cp313-pyemscripten_2025_0_wasm32.whl":
        "800c98edc0c864dfa49f07005680c699b4b42b84eae1f8cb19d35b3634e7f05c",
    f"{CDN}/lxml-6.0.2-cp313-cp313-pyemscripten_2025_0_wasm32.whl":
        "726fd93726e98fb9472d6ded592bc1a564e7e1bf1895bd51fb86cd0b03aac43f",
    f"{CDN}/fonttools-4.56.0-py3-none-any.whl":
        "30d4590e0bac3ef0445a4e0fa25600e8b4fff54bb028b02666013c26fde42965",
    f"{CDN}/opencv_python-4.11.0.86-cp313-cp313-pyemscripten_2025_0_wasm32.whl":
        "eb9feb15145b633f2bdc7e9a4758d73dab5be2904d34433391c86e8734c033d9",
    f"{CDN}/typing_extensions-4.15.0-py3-none-any.whl":
        "42190f892f6219350c50e107954f57cb6196acac818fece4a7d21689c94f71de",
}

# What the worker loads: "base" at start, the others when first needed.
PACKS = {
    "base": ["pymupdf"],
    "ocr": ["numpy"],
    "excel": ["openpyxl", "et_xmlfile"],
    "word": ["numpy", "lxml", "fonttools", "opencv_python", "typing_extensions", "pdf2docx", "python_docx", "fire",
             "termcolor"],
}


def fetch(url: str, sha256: str) -> bytes:
    path = CACHE / url.rsplit("/", 1)[1]
    if path.exists():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha256:
            return data
    print("Downloading", path.name)
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"{url}\n  has SHA-256 {got}, expected {sha256}")
    CACHE.mkdir(exist_ok=True)
    path.write_bytes(data)
    return data


def core_zip() -> bytes:
    """pdfeditor/core and the bridge, as one archive for Pyodide to unpack."""
    files = [ROOT / "pdfeditor" / "__init__.py", *sorted((ROOT / "pdfeditor" / "core").glob("*.py"))]
    entries = [(p.relative_to(ROOT).as_posix(), p) for p in files]
    entries += [(p.name, p) for p in sorted((WEB / "py").glob("*.py"))]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, p in entries:  # fixed dates and line ends: same sources, same bytes
            z.writestr(zipfile.ZipInfo(name), p.read_bytes().replace(b"\r\n", b"\n"), zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def build() -> None:
    if DIST.exists():
        shutil.rmtree(DIST)
    vendor = DIST / "vendor"
    vendor.mkdir(parents=True)

    for folder, (url, sha, names) in TARBALLS.items():
        out = vendor / folder
        out.mkdir()
        with tarfile.open(fileobj=io.BytesIO(fetch(url, sha))) as tar:
            for name in names:
                (out / Path(name).name).write_bytes(tar.extractfile(f"package/{name}").read())
    wheels = {}
    (vendor / "wheels").mkdir()
    for url, sha in WHEELS.items():
        name = url.rsplit("/", 1)[1]
        (vendor / "wheels" / name).write_bytes(fetch(url, sha))
        wheels[name.split("-")[0]] = f"vendor/wheels/{name}"
    shutil.copytree(ROOT / "pdfeditor" / "resources" / "tessdata", vendor / "tessdata")

    for name in ("index.html", "style.css", "manifest.webmanifest", "licenses.html"):
        shutil.copy(WEB / name, DIST / name)
    shutil.copytree(WEB / "js", DIST / "js")
    shutil.copy(ROOT / "pdfeditor" / "resources" / "icon.png", DIST / "icon.png")
    (DIST / "core.zip").write_bytes(core_zip())
    config = {
        "pyodide": f"vendor/pyodide-{PYODIDE}/",
        "tesseract": f"vendor/tesseract-{TESSERACT}/",
        "tesseractCore": f"vendor/tesseract-core-{TESSERACT}/",
        "packs": {pack: [wheels[w] for w in names] for pack, names in PACKS.items()},
    }
    (DIST / "js" / "config.js").write_text(f"export default {json.dumps(config, indent=2)};\n", encoding="utf-8")
    (DIST / ".nojekyll").touch()

    # Service worker: the app and the PDF engine are stored on the first visit; the rest of
    # vendor/ (Word, Excel, OCR) when first used. Vendor paths carry versions, so an app
    # update doesn't download the engine again.
    app = sorted(p.relative_to(DIST).as_posix() for p in DIST.rglob("*")
                 if p.is_file() and vendor not in p.parents and p.name != ".nojekyll")
    digest = hashlib.sha256()
    for name in app:
        digest.update(name.encode() + (DIST / name).read_bytes())
    digest.update((WEB / "sw.js").read_bytes())
    engine = [f"vendor/pyodide-{PYODIDE}/{n}" for n in TARBALLS[f"pyodide-{PYODIDE}"][2]] + config["packs"]["base"]
    current = sorted(p.relative_to(DIST).as_posix() for p in vendor.rglob("*") if p.is_file())
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    for key, value in (("VERSION", digest.hexdigest()[:12]), ("APP", app), ("ENGINE", engine), ("VENDOR", current)):
        sw = sw.replace(f"__{key}__", json.dumps(value))
    (DIST / "sw.js").write_text(sw, encoding="utf-8")

    size = sum(p.stat().st_size for p in DIST.rglob("*") if p.is_file())
    print(f"Built {DIST} ({size / 1e6:.0f} MB)")


class _Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript",
                      ".mjs": "text/javascript", ".wasm": "application/wasm", ".webmanifest": "application/manifest+json"}

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--serve", action="store_true", help="serve the site locally after building")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    build()
    if args.serve:
        handler = functools.partial(_Handler, directory=str(DIST))
        with http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            print(f"Serving http://localhost:{args.port} (Ctrl+C to stop)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
