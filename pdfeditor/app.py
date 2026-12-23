"""Application entry point: `python -m pdfeditor [--new-window] [files...]`."""

from __future__ import annotations

import datetime
import faulthandler
import logging
import sys
import traceback
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from pdfeditor import APP_NAME, APP_TITLE, __version__

RESOURCES = Path(__file__).resolve().parent / "resources"


_crash_log = None  # kept open for faulthandler for the life of the process


def _install_crash_logging() -> None:
    """Native crashes (segfaults), uncaught Python errors and logged warnings go to
    crash.log in app data."""
    global _crash_log
    from pdfeditor.ui.settings import app_data_dir

    path = app_data_dir() / "crash.log"
    try:
        if path.exists() and path.stat().st_size > 1_000_000:  # keep one old log, not an ever-growing one
            path.replace(path.with_suffix(".log.old"))
        _crash_log = open(path, "a", encoding="utf-8")
    except OSError:
        return
    _crash_log.write(f"\n=== {APP_TITLE} {__version__} started {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
    _crash_log.flush()
    faulthandler.enable(_crash_log)
    logging.basicConfig(stream=_crash_log, level=logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    def hook(exc_type, exc, tb):
        # Qt slots swallow exceptions after printing; record them too.
        _crash_log.write("".join(traceback.format_exception(exc_type, exc, tb)))
        _crash_log.flush()
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook


def _set_windows_app_id() -> None:
    """Group our windows under our own taskbar icon (not python.exe's) on Windows."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_NAME}.{APP_NAME}")
        except (AttributeError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if "--selftest" in argv[1:]:
        from pdfeditor.selftest import run

        rest = [a for a in argv[1:] if a != "--selftest"]
        return run(rest[0] if rest else None)
    _set_windows_app_id()
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(__version__)

    from pdfeditor.ui.single_instance import InstanceServer, send_to_running

    # Absolute, since the running instance has a different working directory.
    paths = [str(Path(a).resolve()) for a in argv[1:] if not a.startswith("-")]
    new_window = "--new-window" in argv[1:]
    if not new_window and send_to_running(paths):
        return 0

    # Fusion follows the Windows light/dark setting (and live changes) in Qt 6.5+;
    # the native Windows 10 style does not support dark mode.
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(RESOURCES / "icon.png")))
    _install_crash_logging()

    from pdfeditor.ui.main_window import MainWindow

    win = MainWindow()
    win.restore_window_layout()
    win.show()
    if not new_window:
        server = InstanceServer(parent=win)
        server.files_received.connect(win.open_from_other_instance)
        server.listen()
    for path in paths:
        win.open_path(path)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
