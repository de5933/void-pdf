import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from pdfeditor.ui import settings  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ini_override", str(tmp_path / "settings.ini"))
    appdata = tmp_path / "appdata"
    appdata.mkdir()
    monkeypatch.setattr(settings, "app_data_dir", lambda: appdata)


@pytest.fixture
def window(qtbot):
    from pdfeditor.ui.main_window import MainWindow

    win = MainWindow()
    win.resize(1100, 800)
    # Not qtbot.addWidget: pytest-qt would close it before our cleanup below runs.
    win.show()
    qtbot.waitExposed(win)
    yield win
    # Closing with unsaved changes would open a modal "Save changes?" prompt and hang.
    for tab in win.tab_list():
        tab.doc.history.set_clean()
    win.close()
    win.deleteLater()
