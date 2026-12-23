"""Smoke tests for the Qt layer (run offscreen)."""

from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from pdfeditor.ui import settings
from tests.helpers import SetRotation


def wait_rendered(qtbot, tab):
    qtbot.waitUntil(lambda: bool(tab.service._cache) and not any(tab.service._queues), timeout=5000)


def test_open_shows_pages_and_thumbnails(window, qtbot, pdf_factory):
    path = pdf_factory("big.pdf", pages=120)
    tab = window.open_path(path)
    assert tab is not None
    assert window.tabs.count() == 1
    assert tab.thumbnails.model().rowCount() == 120
    assert window.page_count_label.text().strip() == "of 120"
    wait_rendered(qtbot, tab)
    # Lazy: only a handful of the 120 pages were rendered.
    assert 0 < len(tab.service._cache) < 40
    assert settings.recent_files() == [str(path.resolve())]


def test_open_same_file_twice_reuses_tab(window, pdf5):
    window.open_path(pdf5)
    window.open_path(pdf5)
    assert window.tabs.count() == 1


def test_page_navigation(window, qtbot, pdf_factory):
    tab = window.open_path(pdf_factory("nav.pdf", pages=30))
    window.page_edit.setText("17")
    window._goto_page_from_edit()
    assert tab.view.current_page == 16
    assert tab.thumbnails.currentIndex().row() == 16
    tab.thumbnails.page_activated.emit(4)
    assert tab.view.current_page == 4


def test_zoom(window, pdf5):
    tab = window.open_path(pdf5)
    assert tab.view.fit_mode == "width"
    window._apply_zoom_text("200%")
    assert tab.view.zoom == 2.0 and tab.view.fit_mode is None
    window._zoom_step(100)
    assert tab.view.zoom == 8.0  # clamped
    window._apply_zoom_text("Fit Page")
    assert tab.view.fit_mode == "page"


def test_search(window, qtbot, pdf_factory):
    tab = window.open_path(pdf_factory("s.pdf", pages=40))
    window.find()
    bar = tab.search_bar
    bar.edit.setText("Page 33")
    qtbot.waitUntil(lambda: bar.status.text() == "1 of 1", timeout=5000)
    assert tab.view.current_page == 32
    assert list(tab.view.search_hits) == [32]

    bar.edit.setText("lazy dog")
    qtbot.waitUntil(lambda: bar.status.text().endswith("of 40"), timeout=5000)
    first = tab.view.current_hit
    bar.find_next()
    assert tab.view.current_hit == (first[0] + 1, 0)
    bar.close_bar()
    assert not tab.view.search_hits


def test_unsaved_prompt_on_close(window, pdf5, monkeypatch):
    tab = window.open_path(pdf5)
    tab.doc.execute(SetRotation(0, 90))
    assert window.tabs.tabText(0).startswith("●")
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    assert not window.close_tab(0)
    assert window.tabs.count() == 1
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Discard)
    assert window.close_tab(0)
    assert window.tabs.count() == 0


def test_undo_redo_actions(window, pdf5):
    tab = window.open_path(pdf5)
    assert not window.act_undo.isEnabled()
    tab.doc.execute(SetRotation(1, 90))
    assert window.act_undo.isEnabled() and "Rotate" in window.act_undo.text()
    window.act_undo.trigger()
    assert tab.doc.pdf[1].rotation == 0
    assert window.act_redo.isEnabled()


def test_open_corrupt_file_warns(window, tmp_path, monkeypatch):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"garbage")
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: shown.append(a))
    assert window.open_path(bad) is None
    assert shown and window.tabs.count() == 0


def test_save_permission_error_offers_save_as(window, pdf5, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from pdfeditor.core import Document, RotatePages

    tab = window.open_path(pdf5)
    tab.doc.execute(RotatePages([0], 90))
    real_save = Document.save

    def locked(self, path=None, **kw):
        if path is None or Path(path) == pdf5.resolve():
            raise PermissionError(13, "Permission denied")
        return real_save(self, path, **kw)

    monkeypatch.setattr(Document, "save", locked)
    shown = []

    def pick(box, label):
        def exec_(self):
            shown.append(self.text())
            self._clicked = next((b for b in self.buttons() if b.text() == label), None)
            return 0
        return exec_

    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: self._clicked)
    monkeypatch.setattr(QMessageBox, "exec", pick(None, "Cancel"))
    assert not window.save()
    assert "open in another program" in shown[-1] and tab.doc.is_dirty

    other = tmp_path / "copy.pdf"
    monkeypatch.setattr(QMessageBox, "exec", pick(None, "Save As…"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(other), ""))
    assert window.save()
    assert other.exists() and not tab.doc.is_dirty and tab.doc.path == other.resolve()


def test_render_failure_shows_placeholder(window, qtbot, pdf5, monkeypatch):
    from pdfeditor.core import Document

    def boom(self, index, *a, **k):
        raise RuntimeError("damaged page")

    monkeypatch.setattr(Document, "render", boom)
    tab = window.open_path(pdf5)
    service = tab.service
    assert service.get(0, 1.0) is None
    qtbot.waitUntil(lambda: service.get(0, 1.0) is not None)
    pix = service.get(0, 1.0)
    assert (pix.width(), pix.height()) == (612, 792)


def test_reopening_restores_page_and_zoom(window, qtbot, pdf_factory):
    path = pdf_factory("long.pdf", pages=12)
    tab = window.open_path(path)
    tab.view.set_zoom(1.5)
    tab.view.scroll_to_page(7)
    window.close_tab(window.tabs.currentIndex())

    tab = window.open_path(path)
    qtbot.waitUntil(lambda: tab.view.current_page == 7)
    assert tab.view.zoom == 1.5 and tab.view.fit_mode is None

    tab.view.set_fit("page")
    tab.view.scroll_to_page(2)
    window.close_tab(window.tabs.currentIndex())
    tab = window.open_path(path)
    qtbot.waitUntil(lambda: tab.view.current_page == 2)
    assert tab.view.fit_mode == "page"


def test_window_layout_persists(qtbot):
    from pdfeditor.ui.main_window import MainWindow

    win = MainWindow()
    win.resize(700, 500)  # fits the 800x600 offscreen screen (restore clamps to it)
    win.show()
    qtbot.waitExposed(win)
    win.close()
    again = MainWindow()
    again.restore_window_layout()
    assert (again.width(), again.height()) == (700, 500)
    again.deleteLater()
    win.deleteLater()


def test_view_background_follows_theme_change(window, pdf5, qapp):
    from PySide6.QtGui import QColor, QPalette

    tab = window.open_path(pdf5)
    original = qapp.palette()
    dark = QPalette(original)
    dark.setColor(QPalette.ColorRole.Dark, QColor(20, 20, 20))
    try:
        qapp.setPalette(dark)  # what Qt does when Windows switches light/dark
        qapp.processEvents()
        assert tab.view.backgroundBrush().color() == QColor(20, 20, 20)
    finally:
        qapp.setPalette(original)


def test_rotation_and_zoom_on_bottom_bar(window):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QToolBar

    bottom = window.bottom_bar
    assert window.toolBarArea(bottom) == Qt.ToolBarArea.BottomToolBarArea
    for act in (window.act_rotate_left, window.act_rotate_right, window.act_zoom_in, window.act_zoom_out,
                window.act_fit_width, window.act_fit_page):
        assert act in bottom.actions()
    assert window.zoom_combo.parent() is bottom
    top = window.findChild(QToolBar, "main_toolbar")
    assert window.act_rotate_left not in top.actions() and window.act_zoom_in not in top.actions()
