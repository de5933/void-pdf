from pdfeditor.app import main

if __name__ == "__main__":  # not when a multiprocessing (OCR) worker imports it
    raise SystemExit(main())
