"""Run a slow core function in a separate process with a cancellable progress dialog.

PyMuPDF and pdf2docx hold the GIL, so a thread would freeze the window; a process
doesn't, and Cancel can simply terminate it. The function must be importable (module
level, no Qt), take picklable arguments, and accept a `report(fraction)` keyword.
"""

from __future__ import annotations

import multiprocessing
import queue as queue_mod
from contextlib import contextmanager
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget



@contextmanager
def busy_cursor():
    """Wait cursor for a synchronous operation that may take a moment on big files."""
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


def _run(target: Callable, args: tuple, kwargs: dict, results) -> None:
    def report(fraction: float) -> None:
        results.put(("progress", float(fraction)))

    try:
        results.put(("done", target(*args, report=report, **kwargs)))
    except BaseException as e:  # sent back to the UI as a message
        results.put(("error", f"{type(e).__name__}: {e}" if str(e) else type(e).__name__))


class ProcessTask(QObject):
    progress = Signal(float)
    finished = Signal(object)  # the function's return value
    failed = Signal(str)

    def __init__(self, target: Callable, *args: Any, parent: QObject | None = None, **kwargs: Any) -> None:
        super().__init__(parent)
        ctx = multiprocessing.get_context("spawn")  # fork is unsafe in a process running Qt
        self._results = ctx.Queue()
        self._proc = ctx.Process(target=_run, args=(target, args, kwargs, self._results), daemon=True)
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._poll)
        self._over = False

    def start(self) -> None:
        self._proc.start()
        self._timer.start()

    def cancel(self) -> None:
        if not self._over:
            self._over = True
            self._timer.stop()
            self._proc.terminate()
            self._proc.join(2)

    def _poll(self) -> None:
        alive = self._proc.is_alive()
        while not self._over:
            try:
                # Once the worker has exited, wait briefly for its last messages.
                kind, value = self._results.get(timeout=0.5) if not alive else self._results.get_nowait()
            except queue_mod.Empty:
                if not alive:
                    self._finish()
                    self.failed.emit(f"The worker process stopped unexpectedly (exit code {self._proc.exitcode}).")
                return
            if kind == "progress":
                self.progress.emit(value)
                continue
            self._finish()
            (self.finished if kind == "done" else self.failed).emit(value)

    def _finish(self) -> None:
        self._over = True
        self._timer.stop()
        self._proc.join(2)


def run_with_progress(parent: QWidget, title: str, label: str, target: Callable, *args: Any, **kwargs: Any):
    """Run target(*args, report=..., **kwargs) in a worker process behind a modal progress
    dialog. Returns (ok, value): (True, result), or (False, None) if cancelled or failed
    (failures are shown to the user)."""
    task = ProcessTask(target, *args, parent=parent, **kwargs)
    progress = QProgressDialog(label, "Cancel", 0, 1000, parent)
    progress.setWindowTitle(title)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(0)
    progress.setAutoReset(False)
    progress.setAutoClose(False)
    outcome: dict = {}
    task.progress.connect(lambda f: progress.setValue(int(f * 1000)))
    task.finished.connect(lambda v: (outcome.setdefault("value", v), progress.done(0)))
    task.failed.connect(lambda m: (outcome.setdefault("error", m), progress.done(0)))

    def cancel() -> None:
        outcome.setdefault("cancelled", True)
        task.cancel()
        progress.done(0)

    progress.canceled.connect(cancel)
    task.start()
    progress.exec()
    if not outcome:  # dialog closed some other way
        task.cancel()
        outcome["cancelled"] = True
    progress.deleteLater()
    task.deleteLater()
    if "error" in outcome:
        QMessageBox.warning(parent, title, f"{title} failed:\n{outcome['error']}")
        return False, None
    if "value" in outcome:
        return True, outcome["value"]
    return False, None
