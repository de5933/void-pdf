import time

from PySide6.QtWidgets import QMessageBox, QProgressDialog

from pdfeditor.ui.worker import ProcessTask, run_with_progress
from tests import helpers


def test_task_result_and_progress(qtbot):
    task = ProcessTask(helpers.count_to, 4)
    seen = []
    task.progress.connect(seen.append)
    with qtbot.waitSignal(task.finished, timeout=20000) as blocker:
        task.start()
    assert blocker.args == [40]
    assert seen == [0.25, 0.5, 0.75, 1.0]


def test_task_error_and_crash(qtbot):
    task = ProcessTask(helpers.raise_error)
    with qtbot.waitSignal(task.failed, timeout=20000) as blocker:
        task.start()
    assert blocker.args == ["ValueError: bad input"]
    task = ProcessTask(helpers.exit_abruptly)
    with qtbot.waitSignal(task.failed, timeout=20000) as blocker:
        task.start()
    assert "exit code 3" in blocker.args[0]


def test_task_cancel_terminates(qtbot):
    task = ProcessTask(helpers.sleep_forever)
    with qtbot.waitSignal(task.progress, timeout=20000):
        task.start()
    start = time.perf_counter()
    task.cancel()
    assert not task._proc.is_alive() and time.perf_counter() - start < 3


def test_run_with_progress(qtbot, monkeypatch):
    assert run_with_progress(None, "Count", "Counting…", helpers.count_to, 3) == (True, 30)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
    assert run_with_progress(None, "Count", "Counting…", helpers.raise_error) == (False, None)
    assert "bad input" in warned[0]


def test_run_with_progress_cancel(qtbot, monkeypatch):
    real_exec = QProgressDialog.exec

    def exec_then_cancel(dlg):
        from PySide6.QtCore import QTimer

        QTimer.singleShot(1500, dlg.cancel)
        return real_exec(dlg)

    monkeypatch.setattr(QProgressDialog, "exec", exec_then_cancel)
    assert run_with_progress(None, "Wait", "Waiting…", helpers.sleep_forever) == (False, None)
