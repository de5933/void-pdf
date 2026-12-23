# Roadmap

The MVP (see PLAN.md) covers viewing, page management, merge/split, annotations, simple
signatures, export and print. Later tiers:

## Tier 2: content editing
- ~~Edit existing text (font matching, reflow within a text block)~~ (done, M18). Next: keep
  mixed styles within a paragraph (bold words), edit single lines inside tables
- ~~Add / replace / move images in page content~~ (done, M11 and M18). Next: images inside form
  XObjects
- ~~Redaction (mark, review, apply; true removal of underlying content)~~ (done, M17). Next:
  pattern search (e-mail addresses, phone numbers), remove hidden information (metadata)
- ~~Watermarks, headers/footers, Bates numbering~~ (done, M16). Next: image watermarks
- ~~Bookmarks / outline editor, page labels~~ (done, M12 and M15)

## Tier 3: forms and OCR
- ~~Fill AcroForm fields; flatten forms~~ (done, M14). Next: digital signature fields, form
  calculations and formatting (JavaScript), multi-select list boxes
- Form designer (create text fields, checkboxes, radio groups, dropdowns, signature fields)
- ~~OCR of scanned pages to a searchable text layer~~ (done, M6). Next: deskew and despeckle
  before OCR, per-page language detection, OCR to Word for scans without a text layer

## Tier 4: signing and security
- Certificate-based digital signatures (PAdES), signature validation
- Password protection / permissions editor (add, change or remove a password; today saves
  keep the existing protection)
- Sanitise document (metadata, hidden content, JavaScript)

## Tier 5: review and AEC tools (Bluebeam-style)
- Measurement tools (length, area, perimeter, count) with page scale calibration
- Document comparison (text diff and visual overlay diff)
- Markups list / summary export (CSV), stamps, tool chest of saved markups

## Tier 6: conversions
- ~~Office to PDF, PDF to Word/Excel, embedded images, images to PDF~~ (done, M7–M11)
- PDF to PowerPoint, HTML, plain text with layout
- Batch processing of folders (OCR / convert a whole folder)

## Engineering backlog
- Render in a worker process for very heavy pages (PyMuPDF holds the GIL while rendering)
- Incremental save option for very large files
- Crash-recovery autosave
- Installer (MSIX or Inno Setup) with Start-menu entry and "Open with" registration
- Code signing for the exe (avoids SmartScreen warnings when shared)
