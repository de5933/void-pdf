"""PyInstaller entry point (the frozen app has no `python -m`)."""

import multiprocessing

if __name__ == "__main__":
    # OCR worker processes re-launch this exe; freeze_support() runs the worker and exits
    # instead of starting a second app.
    multiprocessing.freeze_support()

    from pdfeditor.app import main

    raise SystemExit(main())
