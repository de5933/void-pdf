# Void PDF in the browser

A static web app: no server, no uploads. It runs the desktop app's own PDF code
(`pdfeditor/core`, unchanged) in the browser with [Pyodide](https://pyodide.org) and the
WebAssembly build of PyMuPDF, under a separate interface written in plain JavaScript.

```
python web/build.py --serve      # build into web/dist and open http://localhost:8000
```

The first build downloads the third-party files (pinned by SHA-256 in `build.py`) into
`web/.cache`. `web/dist` can be hosted on any static host, in any folder.

## How it fits together

| File | Role |
|---|---|
| `py/voidweb.py` | The bridge: plain-data functions over `pdfeditor.core`, called from the page |
| `js/worker.js`, `js/engine.js` | Run Pyodide in a Web Worker; promise interface to it |
| `js/view.js` | Scrolling page view, zoom, rendering |
| `js/controller.js` | Tools, selection, form fields, editing on the page |
| `js/sidebar.js`, `js/dialogs.js`, `js/ocr.js` | Thumbnails and bookmarks, dialogs, text recognition |
| `js/app.js` | Documents, menus, toolbar, keyboard |
| `sw.js` | Offline use |
| `build.py` | Builds `dist/` |

A change to `pdfeditor/core` reaches both versions. Core code must therefore stay free of Qt
and import heavy packages (numpy, openpyxl, pdf2docx) inside functions, as it does now.
When updating PyMuPDF in `pyproject.toml`, update its wheel in `build.py` too; its
`pyemscripten_*` tag must match the Pyodide version.

## Differences from the desktop app

- No Word/Excel/PowerPoint **import**: that needs LibreOffice. (Export to Word and Excel works.)
- OCR uses tesseract.js, because the WebAssembly build of MuPDF has no Tesseract. Languages
  other than English are downloaded from GitHub when added.
- Chrome and Edge save back to the opened file. Firefox and Safari can't, so Save downloads.
- Fit page / fit width are Shift+1 / Shift+2, and there is no shortcut to close a tab:
  browsers keep Ctrl+1, Ctrl+2 and Ctrl+W for themselves.
- No recent-files list. Very large files are limited by the browser's memory (about 2–4 GB).

The first visit downloads about 30 MB, after which the app works offline. The parts for Word
(17 MB), OCR and Excel are fetched when first used, and work offline from then on.

## Tests

```
python -m pytest web/tests                         # the bridge, with ordinary Python
python web/build.py
python web/tests/fixtures.py web/.cache/fixtures
npm install --prefix web
node web/tests/e2e.mjs msedge                      # the built site in a real browser (or: chrome)
```

## Publishing

`.github/workflows/web.yml` tests every change and publishes `main` to GitHub Pages
(repository Settings → Pages → Source: GitHub Actions). PyMuPDF is licensed under the
GNU AGPL; `licenses.html` lists every component.
