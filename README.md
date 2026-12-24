# Void PDF

Void PDF is a personal desktop PDF editor for Windows 10/11, built with PyMuPDF and PySide6.
A version that runs entirely in the browser, sharing the same PDF code, lives in
[`web/`](web/README.md).
See `PLAN.md` for architecture and milestones, and `ROADMAP.md` for future tiers.

## Install the built app (Windows)

Antivirus note: each build is a brand-new, unsigned exe, so Avast (CyberCapture) and similar
products hold it for a few seconds of "unknown file" analysis the first time it runs, and again
when OCR or Word export start their worker processes (they relaunch the exe). Add the app's
folder to the antivirus exceptions to skip that. Code signing would build reputation instead,
but costs money every year and isn't needed for a personal tool.

Build it (see [Build](#build)), then copy the whole `dist/windows/PDFEditor` folder somewhere
permanent, e.g. `%LOCALAPPDATA%\Programs\PDFEditor`, and run `PDFEditor.exe` from there (a
local folder starts faster than the WSL share). Optional extras:

- **Start menu / taskbar:** right-click `PDFEditor.exe` → Pin to Start / Show more options →
  Pin to taskbar.
- **Default PDF app:** right-click any PDF → Open with → Choose another app → *Choose an app
  on your PC* → pick `PDFEditor.exe`, tick *Always*. Double-clicking PDFs, or dropping them
  on the exe, then opens them as tabs in the running window (a second launch hands its files
  to the first and exits; `--new-window` starts a separate instance).

Settings live in the registry (`HKCU\Software\PDFEditor`); signatures and `crash.log` in
`%APPDATA%\PDFEditor`. To uninstall, delete the folder and those two.

## Setup for development (Windows, PowerShell)

Requires Python 3.12+ (`winget install Python.Python.3.12`).

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

## Setup for development (Linux / WSL)

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Run

```
python -m pdfeditor                 # empty window
python -m pdfeditor file.pdf ...    # open files in tabs (in the running window, if any)
python -m pdfeditor --new-window    # a separate instance
```

The window size/position and, for each file, the last page and zoom are remembered.

`--selftest [report.txt]` runs a quick check of OCR, Excel/Word export, image extraction and
LibreOffice discovery without opening a window (exit code 0 = all good). Use it on a fresh
build: `PDFEditor.exe --selftest %TEMP%\selftest.txt`.

On WSL2 (WSLg), if Qt cannot find a display, point it at the WSLg Wayland socket:

```bash
XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir QT_QPA_PLATFORM=wayland .venv/bin/python -m pdfeditor file.pdf
```

(Alternatively `sudo apt install libxcb-cursor0` to use X11.)

## Test

```
python -m pytest
```

UI tests run headless (`QT_QPA_PLATFORM=offscreen` is set automatically).
`tests/test_robustness.py` covers damaged/encrypted files and a 1000-page timing check.
For manual testing, `python scripts/make_sample_pdf.py big.pdf 1000` makes a large file.

## Build

`build.sh` detects where it is running and builds a one-folder PyInstaller bundle:

| Run from | Result |
|---|---|
| Git Bash / MSYS on Windows | `dist/windows/PDFEditor/PDFEditor.exe`, built with `py -3.12` in `.venv-win` |
| WSL | same `.exe`: sources are copied to `%LOCALAPPDATA%\PDFEditor-build`, built there with the **Windows** Python, and copied back to `dist/windows/` |
| Linux (or `./build.sh --linux` from WSL) | `dist/linux/PDFEditor/PDFEditor` |

```bash
./build.sh            # Windows .exe (from Windows or WSL)
./build.sh --linux    # native Linux bundle
./build.sh --clean    # wipe previous output first
```

The Windows bundle is about 290 MB: OpenCV (needed by the Word exporter) is 112 MB of it,
PySide6 75 MB, PyMuPDF 38 MB. After building, `PDFEditor.exe --selftest report.txt` checks OCR,
the exports and LibreOffice in the built app.

If a copy of the app is running from the build folder, Windows locks its files; close it, or
build into another folder: `PDFEDITOR_BUILD_DIR=PDFEditor-build2 ./build.sh`.

PyInstaller can't cross-compile, so the Windows build needs Python 3.12 installed **on Windows**
(`winget install Python.Python.3.12`); the script says so if it's missing. Copy the whole
`PDFEditor` folder to install; run `PDFEditor.exe`. Errors are logged to
`%APPDATA%\PDFEditor\crash.log`.

The icon is generated from the logo: `python scripts/make_icon.py "Void PDF Logo.png"` rewrites
`pdfeditor/resources/icon.{png,ico}` (with no argument it draws the original built-in icon).
OCR language data lives in `pdfeditor/resources/tessdata` (English is bundled);
`python scripts/get_tessdata.py deu fra` adds more languages to the build.
The version shown in the exe's Properties comes from `pdfeditor/__init__.py`.

## Keyboard shortcuts

| Action | Keys |
|---|---|
| Open / Save / Save As | Ctrl+O / Ctrl+S / Ctrl+Shift+S |
| Print | Ctrl+P |
| Close tab | Ctrl+W (Ctrl+F4) |
| Undo / Redo | Ctrl+Z / Ctrl+Y |
| Find / next / previous | Ctrl+F / F3 or Enter / Shift+F3 or Shift+Enter |
| Zoom in / out / 100% | Ctrl+= / Ctrl+- / Ctrl+0, or Ctrl+wheel |
| Fit page / Fit width | Ctrl+1 / Ctrl+2 |
| First / last page | Home / End |
| Show / hide sidebar (Pages, Bookmarks) | F4 |
| Add bookmark for the current view | Ctrl+B |
| Rotate selected pages left / right | Ctrl+Shift+- / Ctrl+Shift++ |
| Delete selected pages / bookmarks | Del (with the Pages / Bookmarks sidebar focused) |
| Rename bookmark | F2 or double-click |
| Delete selected annotation | Del (in the page view) |
| Copy selected text | Ctrl+C |
| Paste a picture onto the page | Ctrl+V |
| Tools: Select / Highlight / Underline / Strikethrough | V / H / U / K |
| Tools: Pen / Rectangle / Ellipse / Line / Arrow | P / R / E / L / A |
| Tools: Text box / Sticky note | T / N |
| Tools: Edit Content / Redact | D / X |
| Apply edited page text | Ctrl+Enter (Esc cancels) |
| Delete selected picture | Del (Edit Content tool) |
| Back to Select tool | Esc |
| Pan | Middle-mouse drag |

## Annotations

Pick a tool on the Comment toolbar. Highlight/underline/strikethrough: drag across text, or
select text with the Select tool first and then click the tool. With the Select tool, click an
annotation to select it, drag to move, drag a handle to resize, Del to delete, double-click a
text box or sticky note to edit its text. The colour and width controls change the selected
annotation, or the current tool's defaults when nothing is selected. Annotations are standard
PDF annotations with appearance streams, so they show in Acrobat and other viewers.

## Signatures, export, print

Comment → Sign… opens the signature manager: draw a signature with the mouse or import an
image (PNG transparency is kept). Saved signatures live in `%APPDATA%\PDFEditor\signatures`.
Pick one, then click on a page to place it (or drag to size it); move and resize it like any
annotation (corners keep the aspect ratio). With File → Flatten Signatures and Images on Save
ticked, saved files have signatures and placed images burnt into the page content; in the
editor they stay movable.

File → Export Pages as Images… writes PNG or JPEG at a chosen DPI (current, selected, all or a
range of pages). File → Print… (Ctrl+P) uses the system print dialog; pages are scaled to fit
and rotated to suit the paper.

## Images

- **A picture on a page** (logo, photo, stamp): Comment → Insert Image… (Image on the toolbar),
  or copy a picture and press Ctrl+V. Click to place it at its own size (at most half the page
  width), or drag to size it; then move and resize it like a signature. JPEGs are embedded as
  they are, PNG transparency is kept, and phone photos are turned upright.
- **Picture files as pages**: open a JPEG, PNG, TIFF, BMP, GIF or JPEG 2000 like a PDF
  (File → Open, drag onto the window, "Open with"). Each picture becomes a page sized to the
  image (scaled down to A4 if bigger); a multi-page TIFF gives one page per frame. They also
  work in Merge PDFs, Insert Pages from File and when dropped onto the Pages sidebar, so photos
  of receipts can be stapled into one PDF and then made searchable with OCR.
- **Text in one picture**: right-click a picture (placed, or part of the page) → Recognize Text
  in Image. Its text becomes searchable and selectable; a placed image is fixed into the page in
  the same step, so the text can't be separated from it (Undo makes it movable again).

## Right-click menu

Right-click on a page for what's under the pointer, then the page itself:
- an annotation: Edit Text, Colour, Line Width, Delete; placed images and signatures also Copy
  Image and Save Image As, and placed images Recognize Text in Image;
- selected text: Copy, Highlight, Underline, Strikethrough, Bookmark Selected Text;
- a picture in the page: Copy Image, Save Image As (JPEGs as stored), Recognize Text in Image;
- the page: Paste Image Here, Insert Image Here, Add Sticky Note Here, Add Bookmark Here,
  Rotate Page Left/Right, Recognize Text (OCR), Delete Page.

## Editing page content (Tools → Edit Content, D)

Changes the text and pictures that are part of the page itself (not annotations). Hovering
outlines what can be edited.

- **Text:** click a paragraph to edit it in place; Enter starts a new line, Ctrl+Enter or
  clicking elsewhere applies, Esc cancels. The new text is reflowed within the paragraph's width
  (growing downwards if it needs more room) in the same size, colour and direction. The
  original embedded font is reused when it contains every character typed; otherwise the
  closest standard font is used (serif / sans / monospace, bold, italic), and the status bar says
  so. Most PDFs embed only the letters they use, so new letters usually switch to the standard
  font.
- **Pictures:** click to select, drag to move, drag a handle to resize (the shape is kept), Del
  to delete. Right-click a picture (with any tool) for Move or Resize, Replace Picture… (the new
  picture is fitted into the old area) and Delete. Only the picture you click changes: the same
  logo on other pages is left alone. Pictures inside grouped content (form objects) and inline
  images can't be edited.

## Headers, footers, watermarks and Bates numbers (Tools menu)

- **Add Watermark…:** text across the page (diagonal, horizontal or vertical), with font, size
  (or Fit page), colour, opacity, and in front of or behind the content.
- **Add Header and Footer…:** six boxes (left / centre / right, top and bottom). Insert Field
  adds page number, page count, page label, date, file name or Bates number.
- **Add Bates Numbering…:** the same dialog set up for a running number with prefix, suffix,
  start number and digits (e.g. CASE-000001); numbers follow page order.
- **Remove Headers, Footers and Watermarks…:** removes what this app added, even in a file saved
  and reopened later; the original page content is never touched.

All of them apply to all, selected, current or a range of pages, and can be undone.

## Redaction (Tools → Redact, X)

1. **Mark:** with the Redact tool, drag across text to mark it (one mark per line), or drag a
   box anywhere else to mark an area (including parts of pictures). Tools → Mark Text for
   Redaction… marks every occurrence of a word or number in the document; selected text can be
   marked from its right-click menu. Marks are outlined in red and can be moved, resized or
   deleted with the Select tool.
2. **Apply:** Tools → Apply Redactions… removes everything under the marks: the text itself
   (not just covered), the covered pixels of pictures, drawings, and any link, comment or form
   field over a mark. The areas are filled black. This can be undone until the file is closed;
   once saved, the content is gone from the file.

## Page labels (Pages → Page Labels…)

Labels are the page "numbers" PDF viewers show, e.g. i, ii, iii for a preface then 1, 2, 3, or
A-1, A-2 for an appendix. Each range starts at a page with a style (1 2 3, i ii iii, I II III,
a b c, A B C or none), an optional prefix and a first number. Labels appear in the page box and
under the thumbnails; type a label (e.g. iv) in the page box to go there.

## Forms

PDFs with fillable fields show them tinted light blue, and a note in the status bar when the
file opens. With the Select tool, click a field to fill it in:

- **Text fields** open an editor on the field. Enter (Ctrl+Enter in multi-line fields) or
  clicking elsewhere keeps the text, Esc cancels, Tab / Shift+Tab move to the next / previous
  text field (across pages). Maximum lengths and password fields are respected.
- **Check boxes** toggle, **radio buttons** select one option in their group.
- **Drop-down and list boxes** show their choices in a menu; drop-downs that allow typing have
  Type a Value….

Each change is one undo step. A field shown on several pages updates everywhere. Read-only
fields can't be changed; digital signature fields and buttons aren't supported yet. Values are
saved in the form, so they show (and stay editable) in Acrobat and other viewers. File → Save
Flattened Copy… writes a copy with the form fields (and signatures and placed images) burnt
into the pages, so the values can no longer be changed; the open document stays fillable.

## Bookmarks

The sidebar has two tabs, Pages (thumbnails) and Bookmarks (F4 shows or hides it). Click a
bookmark to go there. Ctrl+B (or Add) bookmarks the top of the current view, after the selected
bookmark; type its name straight away. Right-click for Add Sub-Bookmark, Rename (F2), Set to
Current View and Delete; drag bookmarks to reorder or nest them. Every change can be undone and
is saved in the PDF, so it shows in Acrobat and other viewers. Files set to open with their
bookmarks showing open on the Bookmarks tab.

## Page management

In the Pages sidebar: Ctrl/Shift-click to multi-select, drag to reorder, right-click for
rotate / insert blank / insert from file / delete / extract. Drop PDF, Word or picture files onto the sidebar to
insert their pages at that point; drop them anywhere else to open them. File → Merge PDFs… and
Pages → Split Document… handle combining and splitting. Every page operation can be undone.

## Damaged and protected files

- A damaged file that MuPDF can repair opens with a status-bar notice; saving writes the
  repaired version.
- Password-protected files stay protected when saved, by the password you opened them with.
  Files with only permission restrictions (no open password) keep their restrictions.
  Extracted pages, split parts and merges are written without encryption.
- If saving fails because the file is open in another program (Acrobat locks open files) or
  is read-only, you're offered Save As; nothing is lost and the original is untouched.

## OCR (Recognize Text)

Pages → Recognize Text (OCR)… (or OCR on the toolbar) gives scanned pages an invisible text
layer: the page looks exactly the same, but you can search, select and copy its text, and the
Excel/Word exports can use it. Opening a scan shows a hint in the status bar.

- Runs in background worker processes (up to 6 at once), with progress and Cancel; roughly
  0.5 s per page on a modern PC. Undo removes the text layer again.
- Pages that already have text are skipped by default.
- English is built in. *Add Language…* downloads others (1–15 MB each) into
  `%APPDATA%\PDFEditor\tessdata`; tick several for mixed-language documents.
- Table borders and form boxes are erased from the image Tesseract sees (it otherwise skips
  text inside ruled tables entirely); the page itself is not changed.
- Limits: it's Tesseract. Clean 300 dpi scans work well; faint, skewed or handwritten pages less
  so. A lone line of text under a large heading is occasionally missed.

## Export to Word, Excel and images (File → Export)

- **To Word…** converts pages to an editable `.docx` (pdf2docx): paragraphs, tables and
  pictures become real Word content. Comments, drawings and signatures can be included.
  Scanned pages that have been through OCR come out as editable text; scans without OCR come
  out as pictures (the dialog warns). Complex layouts (columns, overlapping boxes) may need
  tidying in Word.
- **Tables to Excel…** finds tables and writes an `.xlsx` (one sheet per table, or all on one
  sheet). Numbers like `1,250.00`, `(450)`, `12%`, `$3,100` become real numbers; IDs like `007`
  stay text. Ruled tables are found reliably; tick *Also find tables without ruling lines* for
  tables aligned by spacing only (and for OCR'd scans). Excel isn't needed.
- **Pages as Images…** renders whole pages to PNG/JPEG at a chosen DPI.
- **Embedded Images…** saves the pictures inside the PDF: JPEGs exactly as stored, others as
  PNG (transparency kept, CMYK converted to RGB). Repeated images (logos) are saved once and
  tiny icons skipped, by default.

## Word and Office files

Open a `.docx`, `.doc`, `.odt`, `.rtf`, `.xlsx`, `.pptx` (etc.) like a PDF: File → Open, drag
it onto the window, or "Open with". It is converted to a new, unsaved PDF with **LibreOffice**
(free: `winget install TheDocumentFoundation.LibreOffice`); the original file is not changed.
Office files also work in Merge PDFs, Insert Pages from File and when dropped on the Pages
sidebar, so Word documents can be stapled together with PDFs. Without LibreOffice the app says
so and offers the download page. Conversion uses a private LibreOffice profile, so it works even
while LibreOffice is open.
