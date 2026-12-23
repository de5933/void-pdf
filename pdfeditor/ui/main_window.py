"""Main window: tabs, menus, toolbar, file handling."""

from __future__ import annotations

import os
from pathlib import Path

import pymupdf
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QIcon,
    QPixmap,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QImage,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QTabWidget,
    QToolBar,
    QToolButton,
    QWidget,
)

from pdfeditor import APP_TITLE
from pdfeditor.core import (
    Command,
    DeletePages,
    Document,
    DocumentError,
    InsertBlankPage,
    InsertPages,
    MacroCommand,
    MovePages,
    PasswordRequired,
    RotatePages,
    SignatureStore,
    annotation_image,
    encode_image,
    export_images,
    image_at,
    looks_scanned,
    extract_pages,
    has_form_fields,
    merge_documents,
    split_document,
    split_output_names,
)
from pdfeditor.core.content_edit import DeleteImage, ReplaceImage, TextBlock, image_use_at
from pdfeditor.core.page_labels import SetPageLabels, find_label, get_label_ranges
from pdfeditor.core.redaction import ApplyRedactions, mark_areas, redaction_counts, search_areas
from pdfeditor.core.stamps import AddHeaderFooter, AddWatermark, RemoveStamps
from pdfeditor.core.image_files import IMAGE_FILTER, images_to_pdf, is_image_file, natural_size, upright_image
from pdfeditor.core.office import OPEN_FILTER, is_office_file, is_openable

from . import settings
from .office import convert_office_file
from .worker import busy_cursor
from .dialogs import ExportImagesDialog, InsertPagesDialog, MergeDialog, SplitDialog
from .page_dialogs import HeaderFooterDialog, PageLabelsDialog, RemoveStampsDialog, WatermarkDialog
from .printing import print_document
from .signature_dialog import SignatureManagerDialog
from .document_tab import DocumentTab
from .tools import TOOLS, UNSTYLED_TOOLS, WIDTH_TOOLS, ToolSettings

PDF_FILTER = "PDF files (*.pdf);;All files (*)"
ZOOM_PRESETS = [25, 50, 75, 100, 125, 150, 200, 300, 400, 800]
COLOR_PRESETS = [("Red", (0.85, 0, 0)), ("Orange", (1, 0.55, 0)), ("Yellow", (1, 0.85, 0)), ("Green", (0, 0.55, 0)),
                 ("Blue", (0, 0.2, 0.8)), ("Purple", (0.5, 0.1, 0.6)), ("Black", (0, 0, 0)), ("White", (1, 1, 1))]
WIDTH_SUBTYPES = {"Ink", "Square", "Circle", "Line", "Polygon", "PolyLine"}


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1280, 900)
        self.setAcceptDrops(True)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(lambda _i: self._update_ui())

        empty = QLabel("Open a PDF with Ctrl+O, or drop one here")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setEnabled(False)
        self._stack = QStackedWidget()
        self._stack.addWidget(empty)
        self._stack.addWidget(self.tabs)
        self.setCentralWidget(self._stack)

        self.signatures = SignatureStore(settings.app_data_dir() / "signatures")
        self.tools = ToolSettings()
        self.tools.changed.connect(self._sync_tool_ui)
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_annotation_toolbar()
        self._build_tools_menu()
        self.statusBar()
        self._update_ui()

    # ---- construction -------------------------------------------------------------

    def _action(self, text, slot, shortcut=None, icon=None, tip=None) -> QAction:
        act = QAction(text, self)
        if shortcut is not None:
            if isinstance(shortcut, list):
                act.setShortcuts(shortcut)
            else:
                act.setShortcut(shortcut)
        if icon is not None:
            act.setIcon(self.style().standardIcon(icon))
        if tip:
            act.setStatusTip(tip)
        act.triggered.connect(slot)
        return act

    def _build_actions(self) -> None:
        K, SP = QKeySequence.StandardKey, QStyle.StandardPixmap
        self.act_open = self._action("&Open…", self.open_dialog, K.Open, SP.SP_DialogOpenButton)
        self.act_save = self._action("&Save", self.save, K.Save, SP.SP_DialogSaveButton)
        self.act_save_as = self._action("Save &As…", self.save_as, K.SaveAs)
        self.act_save_flat = self._action(
            "Save &Flattened Copy…", self.save_flattened_copy,
            tip="Save a copy with form fields, signatures and images burnt into the pages, so they can't be changed")
        self.act_close = self._action("&Close Tab", lambda: self.close_tab(self.tabs.currentIndex()), K.Close)
        self.act_exit = self._action("E&xit", self.close, K.Quit)
        self.act_export_images = self._action("Pages as &Images…", self.export_images_dialog,
                                              tip="Save pages as PNG or JPEG pictures")
        self.act_export_excel = self._action("Tables to &Excel…", lambda: self._convert("export_tables"),
                                             tip="Find tables and save them as an Excel workbook")
        self.act_export_word = self._action("To &Word…", lambda: self._convert("export_word"),
                                            tip="Save as an editable Word document")
        self.act_extract_images = self._action("Embedded Images…", lambda: self._convert("extract_embedded_images"),
                                               tip="Save the photos and pictures inside the PDF as image files")
        self.act_print = self._action("&Print…", self.print_current, K.Print)
        self.act_flatten = self._action("&Flatten Signatures and Images on Save", self._toggle_flatten)
        self.act_flatten.setCheckable(True)
        self.act_flatten.setChecked(str(settings.get_value("flatten_signatures", "false")).lower() == "true")
        self.act_flatten.setStatusTip("Burn placed signatures and images into the page content of saved files")
        self.act_sign = self._action("&Sign…", self.sign_dialog, tip="Place a saved signature, or create one")
        self.act_insert_image = self._action("Insert &Image…", self.insert_image_dialog,
                                             tip="Put a picture (logo, photo, stamp) on the page")
        self.act_insert_image.setIconText("Image")
        self.act_paste_image = self._action("&Paste Image", self.paste_image, K.Paste,
                                            tip="Put the picture on the clipboard on the page")

        self.act_undo = self._action("&Undo", self.undo, K.Undo)
        self.act_redo = self._action("&Redo", self.redo, [QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        # Toolbar keeps a short label; the menu shows "Undo Rotate Right" etc.
        self.act_undo.setIconText("Undo")
        self.act_redo.setIconText("Redo")
        self.act_find = self._action("&Find…", self.find, K.Find)
        self.act_copy = self._action("&Copy Text", self.copy_text, K.Copy)
        self.act_find_next = self._action("Find &Next", lambda: self._tab_call(lambda t: t.search_bar.find_next()), K.FindNext)
        self.act_find_prev = self._action("Find &Previous", lambda: self._tab_call(lambda t: t.search_bar.find_previous()), K.FindPrevious)

        self.act_zoom_in = self._action("Zoom &In", lambda: self._zoom_step(1.25), [QKeySequence("Ctrl+="), QKeySequence("Ctrl++")])
        self.act_zoom_out = self._action("Zoom &Out", lambda: self._zoom_step(0.8), QKeySequence("Ctrl+-"))
        self.act_actual = self._action("&Actual Size", lambda: self._tab_call(lambda t: t.view.set_zoom(1.0)), QKeySequence("Ctrl+0"))
        self.act_fit_width = self._action("Fit &Width", lambda: self._tab_call(lambda t: t.view.set_fit("width")), QKeySequence("Ctrl+2"))
        self.act_fit_page = self._action("Fit &Page", lambda: self._tab_call(lambda t: t.view.set_fit("page")), QKeySequence("Ctrl+1"))
        self.act_merge = self._action("&Merge PDFs…", self.merge_dialog)
        self.act_delete = self._action("&Delete", self.delete_selection, K.Delete)
        self.act_rotate_left = self._action("Rotate &Left", lambda: self.rotate_pages(-90), QKeySequence("Ctrl+Shift+-"))
        self.act_rotate_right = self._action("Rotate &Right", lambda: self.rotate_pages(90), [QKeySequence("Ctrl+Shift+="), QKeySequence("Ctrl+Shift++")])
        self.act_delete_pages = self._action("&Delete Pages", self.delete_pages, tip="Delete the selected pages")
        self.act_insert_blank = self._action("Insert &Blank Page", self.insert_blank_page, tip="Insert a blank page after the selection")
        self.act_insert_file = self._action("Insert Pages from &File…", self.insert_from_file)
        self.act_extract = self._action("E&xtract Pages…", self.extract_selected, tip="Save the selected pages as a new PDF")
        self.act_split = self._action("&Split Document…", self.split_dialog)
        self.act_ocr = self._action("Recognize &Text (OCR)…", self.recognize_text,
                                    tip="Make scanned pages searchable and selectable")
        self.act_ocr.setIconText("OCR")
        self.act_rotate_left.setToolTip("Rotate selected pages left (Ctrl+Shift+-)")
        self.act_rotate_right.setToolTip("Rotate selected pages right (Ctrl+Shift++)")
        self.page_actions = [
            self.act_rotate_left, self.act_rotate_right, self.act_insert_blank, self.act_insert_file,
            self.act_delete_pages, self.act_extract,
        ]
        self.act_labels = self._action("Page &Labels…", self.page_labels_dialog,
                                       tip="Number pages i, ii, iii… or with a prefix, as shown by PDF viewers")
        self.act_watermark = self._action("Add &Watermark…", self.watermark_dialog,
                                          tip="Put text such as DRAFT or CONFIDENTIAL across the pages")
        self.act_header = self._action("Add &Header and Footer…", lambda: self.header_footer_dialog(False),
                                       tip="Page numbers, dates or other text at the top and bottom of pages")
        self.act_bates = self._action("Add &Bates Numbering…", lambda: self.header_footer_dialog(True),
                                      tip="Number every page with a prefix and a running number (legal documents)")
        self.act_remove_stamps = self._action("&Remove Headers, Footers and Watermarks…", self.remove_stamps_dialog)
        self.act_redact_text = self._action("Mark Text for Redaction…", self.mark_text_for_redaction,
                                            tip="Mark every occurrence of a word or number for redaction")
        self.act_apply_redactions = self._action("&Apply Redactions…", self.apply_redactions,
                                                 tip="Permanently remove everything under the redaction marks")
        self.act_thumbs = self._action("&Sidebar", self._toggle_thumbnails, QKeySequence("F4"),
                                       tip="Show or hide the Pages and Bookmarks sidebar")
        self.act_add_bookmark = self._action("Add &Bookmark", lambda: self._tab_call(lambda t: t.add_bookmark()),
                                             QKeySequence("Ctrl+B"), tip="Bookmark the top of the current view")
        self.act_thumbs.setCheckable(True)
        self.act_thumbs.setChecked(True)

        self.doc_actions = [
            self.act_save, self.act_save_as, self.act_save_flat, self.act_close, self.act_find, self.act_find_next,
            self.act_find_prev, self.act_zoom_in, self.act_zoom_out, self.act_actual,
            self.act_fit_width, self.act_fit_page, self.act_delete, self.act_split, *self.page_actions,
            self.act_export_images, self.act_export_excel, self.act_export_word,
            self.act_extract_images, self.act_print, self.act_sign, self.act_ocr,
            self.act_insert_image, self.act_paste_image, self.act_add_bookmark, self.act_save_flat,
            self.act_labels, self.act_watermark, self.act_header, self.act_bates, self.act_remove_stamps,
            self.act_redact_text, self.act_apply_redactions,
        ]

    def _build_menus(self) -> None:
        mb = self.menuBar()
        m = mb.addMenu("&File")
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open &Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        m.addAction(self.act_merge)
        m.addSeparator()
        m.addActions([self.act_save, self.act_save_as, self.act_save_flat])
        m.addSeparator()
        self.export_menu = m.addMenu("&Export")
        self.export_menu.addAction(self.act_export_word)
        self.export_menu.addAction(self.act_export_excel)
        self.export_menu.addAction(self.act_export_images)
        self.export_menu.addAction(self.act_extract_images)
        m.addAction(self.act_print)
        m.addSeparator()
        m.addAction(self.act_flatten)
        m.addSeparator()
        m.addActions([self.act_close, self.act_exit])

        m = mb.addMenu("&Edit")
        m.addActions([self.act_undo, self.act_redo])
        m.addSeparator()
        m.addAction(self.act_delete)
        m.addSeparator()
        m.addAction(self.act_copy)
        m.addAction(self.act_paste_image)
        m.addSeparator()
        m.addActions([self.act_find, self.act_find_next, self.act_find_prev])

        m = mb.addMenu("&View")
        m.addActions([self.act_zoom_in, self.act_zoom_out, self.act_actual])
        m.addSeparator()
        m.addActions([self.act_fit_width, self.act_fit_page])
        m.addSeparator()
        m.addAction(self.act_thumbs)

        m = mb.addMenu("&Pages")
        m.addActions([self.act_rotate_left, self.act_rotate_right])
        m.addSeparator()
        m.addActions([self.act_insert_blank, self.act_insert_file])
        m.addSeparator()
        m.addActions([self.act_delete_pages, self.act_extract])
        m.addSeparator()
        m.addAction(self.act_split)
        m.addSeparator()
        m.addAction(self.act_add_bookmark)
        m.addAction(self.act_labels)
        m.addSeparator()
        m.addAction(self.act_ocr)

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setObjectName("main_toolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        self.addToolBar(tb)
        tb.addActions([self.act_open, self.act_save])
        tb.addSeparator()
        tb.addActions([self.act_undo, self.act_redo])
        tb.addSeparator()

        tb.addWidget(QLabel(" Page "))
        self.page_edit = QLineEdit()
        self.page_edit.setFixedWidth(56)
        self.page_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_edit.setToolTip("Page number or label (e.g. iii); Enter to go there")
        self.page_edit.returnPressed.connect(self._goto_page_from_edit)
        tb.addWidget(self.page_edit)
        self.page_count_label = QLabel(" of 0 ")
        tb.addWidget(self.page_count_label)
        tb.addSeparator()
        tb.addAction(self.act_find)
        tb.addAction(self.act_ocr)
        self._build_bottom_bar()

    def _build_bottom_bar(self) -> None:
        """Rotation on the left, zoom on the right, along the bottom of the window."""
        tb = QToolBar("View")
        tb.setObjectName("view_toolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        self.addToolBar(Qt.ToolBarArea.BottomToolBarArea, tb)
        self.bottom_bar = tb
        tb.addActions([self.act_rotate_left, self.act_rotate_right])
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)

        tb.addAction(self.act_zoom_out)
        self.zoom_combo = QComboBox()
        self.zoom_combo.setEditable(True)
        self.zoom_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zoom_combo.setMinimumWidth(110)
        self.zoom_combo.addItems(["Fit Width", "Fit Page"] + [f"{z}%" for z in ZOOM_PRESETS])
        self.zoom_combo.activated.connect(lambda _i: self._apply_zoom_text(self.zoom_combo.currentText()))
        self.zoom_combo.lineEdit().returnPressed.connect(lambda: self._apply_zoom_text(self.zoom_combo.currentText()))
        tb.addWidget(self.zoom_combo)
        tb.addAction(self.act_zoom_in)
        tb.addActions([self.act_fit_width, self.act_fit_page])

    # ---- tab helpers --------------------------------------------------------------

    def current_tab(self) -> DocumentTab | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, DocumentTab) else None

    def _tab_call(self, fn) -> None:
        tab = self.current_tab()
        if tab:
            fn(tab)

    def tab_list(self) -> list[DocumentTab]:
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def _update_ui(self) -> None:
        tab = self.current_tab()
        self._stack.setCurrentIndex(1 if tab else 0)
        for act in self.doc_actions:
            act.setEnabled(tab is not None)
        self.page_edit.setEnabled(tab is not None)
        self.zoom_combo.setEnabled(tab is not None)
        if tab is None:
            self.setWindowTitle(APP_TITLE)
            self.act_undo.setEnabled(False)
            self.act_redo.setEnabled(False)
            self.page_edit.clear()
            self.page_count_label.setText(" of 0 ")
            return
        hist = tab.doc.history
        self.act_undo.setEnabled(hist.can_undo)
        self.act_redo.setEnabled(hist.can_redo)
        self.act_undo.setText(f"&Undo {hist.undo_label}".rstrip())
        self.act_redo.setText(f"&Redo {hist.redo_label}".rstrip())
        self.act_undo.setToolTip(f"Undo {hist.undo_label} (Ctrl+Z)".replace("  ", " "))
        self.act_redo.setToolTip(f"Redo {hist.redo_label} (Ctrl+Y)".replace("  ", " "))
        for i, t in enumerate(self.tab_list()):
            self.tabs.setTabText(i, t.title)
            self.tabs.setTabToolTip(i, str(t.doc.path or ""))
        self.setWindowTitle(f"{tab.title} — {APP_TITLE}")
        page = tab.view.current_page
        if not self.page_edit.hasFocus():
            self.page_edit.setText(tab.doc.page_label(page))
        if tab.doc.has_labels:
            self.page_count_label.setText(f" ({page + 1} of {tab.doc.page_count}) ")
        else:
            self.page_count_label.setText(f" of {tab.doc.page_count} ")
        if not self.zoom_combo.lineEdit().hasFocus():
            mode = tab.view.fit_mode
            text = {"width": "Fit Width", "page": "Fit Page"}.get(mode, f"{round(tab.view.zoom * 100)}%")
            self.zoom_combo.setEditText(text)

    # ---- file handling ------------------------------------------------------------

    def open_dialog(self) -> None:
        start = settings.get_value("last_dir", "")
        paths, _ = QFileDialog.getOpenFileNames(self, "Open", start, OPEN_FILTER)
        for p in paths:
            self.open_path(p)

    def open_path(self, path: str | os.PathLike) -> DocumentTab | None:
        path = Path(path).resolve()
        for i, tab in enumerate(self.tab_list()):
            if path in (tab.doc.path, getattr(tab.doc, "source_path", None)):
                self.tabs.setCurrentIndex(i)
                return tab
        try:
            doc = self._load(path)
        except (DocumentError, OSError) as e:
            QMessageBox.warning(self, APP_TITLE, str(e))
            if isinstance(e, FileNotFoundError):
                settings.remove_recent_file(str(path))
            return None
        if doc is None:
            return None
        settings.add_recent_file(path)
        settings.set_value("last_dir", str(path.parent))
        tab = self.add_document(doc)
        state = settings.view_state(path)
        if state:
            # After the tab has its final size, so fit-to-width uses the real width.
            QTimer.singleShot(0, lambda: tab.doc.pdf.is_closed or tab.view.restore_view_state(state))
        if is_image_file(path):
            self.statusBar().showMessage(
                f"Converted {path.name} to PDF. Pages → Recognize Text (OCR) makes any text in it searchable; "
                "save to keep it.", 15000)
        elif is_office_file(path):
            self.statusBar().showMessage(
                f"Converted {path.name} to PDF. Save to keep it; the original is unchanged.", 10000)
        elif doc.repaired:
            self.statusBar().showMessage(
                f"{path.name} was damaged and has been repaired; some content may be missing. "
                "Saving writes the repaired version.", 15000)
        elif looks_scanned(doc):
            self.statusBar().showMessage(
                f"{path.name} looks like a scan with no text. Pages → Recognize Text (OCR) makes it searchable.", 15000)
        return tab

    def open_from_other_instance(self, paths: list[str]) -> None:
        """Another launch (e.g. Explorer "Open with") passed us files: open them and come
        to the front."""
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        for p in paths:
            self.open_path(p)

    def _load(self, path: Path) -> Document | None:
        if is_office_file(path):
            if not path.exists():
                raise FileNotFoundError(f"{path} does not exist")
            data = convert_office_file(self, path)
            if data is None:
                return None
            doc = Document(pymupdf.open("pdf", data), modified=True, name_hint=path.stem + ".pdf")
            doc.source_path = path  # the Word file it came from (no PDF on disk yet)
            return doc
        if is_image_file(path):
            try:
                pdf = images_to_pdf([path])
            except ValueError as e:
                raise DocumentError(str(e)) from e
            doc = Document(pdf, modified=True, name_hint=path.stem + ".pdf")
            doc.source_path = path
            return doc
        password = None
        while True:
            try:
                return Document.open(path, password)
            except PasswordRequired:
                prompt = "Wrong password. Try again:" if password is not None else f"{path.name} is password protected:"
                password, ok = QInputDialog.getText(self, "Password", prompt, QLineEdit.EchoMode.Password)
                if not ok:
                    return None

    def add_document(self, doc: Document) -> DocumentTab:
        tab = DocumentTab(doc, self.tools)
        tab.state_changed.connect(self._on_tab_state_changed)
        tab.view.controller.message.connect(lambda m: self.statusBar().showMessage(m, 5000))
        tab.view.controller.selection_changed.connect(self._sync_tool_ui)
        idx = self.tabs.addTab(tab, tab.title)
        self.tabs.setCurrentIndex(idx)
        tab.sidebar.setVisible(self.act_thumbs.isChecked())
        thumbs = tab.thumbnails
        thumbs.addActions(self.page_actions[:4])
        thumbs.addAction(_separator(thumbs))
        thumbs.addActions(self.page_actions[4:])
        thumbs.pages_dropped.connect(lambda pages, row, t=tab: self.move_pages(t, pages, row))
        thumbs.files_dropped.connect(lambda files, row, t=tab: self.insert_files(t, files, row))
        tab.view.context_menu_requested.connect(lambda i, p, g, t=tab: self.page_context_menu(t, i, p, g))
        tab.view.setFocus()
        self._update_ui()
        if has_form_fields(doc):
            self.statusBar().showMessage("This PDF has a form: click a field to fill it in", 8000)
        return tab

    def _on_tab_state_changed(self) -> None:
        self._update_ui()

    def save(self) -> bool:
        tab = self.current_tab()
        if tab is None:
            return False
        return self._save_tab(tab, ask_path=tab.doc.path is None)

    def save_as(self) -> bool:
        tab = self.current_tab()
        return self._save_tab(tab, ask_path=True) if tab else False

    @staticmethod
    def _commit_form(tab: DocumentTab | None) -> None:
        """Apply a form field that is being typed into, so it is part of what follows."""
        if tab is not None:
            tab.view.controller.commit_edits()

    def save_flattened_copy(self) -> bool:
        tab = self.current_tab()
        if tab is None:
            return False
        self._commit_form(tab)
        doc = tab.doc
        stem = Path(doc.display_name).stem
        folder = doc.path.parent if doc.path else Path(settings.get_value("last_dir", ""))
        name, _ = QFileDialog.getSaveFileName(self, "Save Flattened Copy", str(folder / f"{stem} (flattened).pdf"),
                                              PDF_FILTER)
        if not name:
            return False
        target = Path(name)
        if target.suffix.lower() != ".pdf":
            target = target.with_name(target.name + ".pdf")
        if doc.path and target.resolve() == doc.path.resolve():
            QMessageBox.warning(self, APP_TITLE, "Choose a different name: a flattened copy can't replace "
                                                "the file that is open.")
            return False
        try:
            with busy_cursor():
                saved = doc.save_copy(target, flatten_signatures=True, flatten_forms=True)
        except Exception as e:  # surface any save failure
            QMessageBox.critical(self, APP_TITLE, f"Could not save {target}:\n{e}")
            return False
        self.statusBar().showMessage(f"Saved flattened copy {saved}", 5000)
        return True

    def _save_tab(self, tab: DocumentTab, ask_path: bool) -> bool:
        self._commit_form(tab)
        target = tab.doc.path
        if ask_path:
            start = str(tab.doc.path or Path(settings.get_value("last_dir", "")) / tab.doc.display_name)
            name, _ = QFileDialog.getSaveFileName(self, "Save PDF As", start, PDF_FILTER)
            if not name:
                return False
            target = Path(name)
            if target.suffix.lower() != ".pdf":
                target = target.with_suffix(target.suffix + ".pdf") if target.suffix else target.with_suffix(".pdf")
        try:
            with busy_cursor():
                saved = tab.doc.save(target, flatten_signatures=self.act_flatten.isChecked())
        except PermissionError:
            # Typically the file is open in another program (Acrobat locks it) or read-only.
            box = QMessageBox(
                QMessageBox.Icon.Warning, APP_TITLE,
                f"Could not save {target.name}.\n\nThe file may be open in another program, "
                "or you may not have permission to write to it. Your changes are still here.",
                parent=self)
            save_as = box.addButton("Save As…", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(save_as)
            box.exec()
            return box.clickedButton() is save_as and self._save_tab(tab, ask_path=True)
        except Exception as e:  # surface any save failure; original stays intact
            QMessageBox.critical(self, APP_TITLE, f"Could not save {target}:\n{e}")
            return False
        settings.add_recent_file(saved)
        self.statusBar().showMessage(f"Saved {saved}", 4000)
        self._update_ui()
        return True

    def _confirm_discard(self, tab: DocumentTab) -> bool:
        """True if it is OK to close the tab (saved, discarded, or not dirty)."""
        self._commit_form(tab)
        if not tab.doc.is_dirty:
            return True
        self.tabs.setCurrentWidget(tab)
        btn = QMessageBox.warning(
            self, APP_TITLE, f"Save changes to {tab.doc.display_name}?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if btn == QMessageBox.StandardButton.Save:
            return self._save_tab(tab, ask_path=tab.doc.path is None)
        return btn == QMessageBox.StandardButton.Discard

    def close_tab(self, index: int) -> bool:
        tab = self.tabs.widget(index)
        if not isinstance(tab, DocumentTab) or not self._confirm_discard(tab):
            return False
        self._remember_view(tab)
        self.tabs.removeTab(index)
        tab.close_document()
        tab.deleteLater()
        self._update_ui()
        return True

    def closeEvent(self, event: QCloseEvent) -> None:
        for tab in self.tab_list():
            if not self._confirm_discard(tab):
                event.ignore()
                return
        settings.set_value("window_geometry", self.saveGeometry())
        settings.set_value("window_state", self.saveState())
        for tab in self.tab_list():
            self._remember_view(tab)
            tab.close_document()
        event.accept()

    @staticmethod
    def _remember_view(tab: DocumentTab) -> None:
        if tab.doc.path is not None:
            settings.save_view_state(tab.doc.path, tab.view.view_state())

    def restore_window_layout(self) -> None:
        """Size, position, maximised state and toolbars from the last session."""
        geometry = settings.get_value("window_geometry")
        if geometry:
            self.restoreGeometry(geometry)
        state = settings.get_value("window_state")
        if state:
            self.restoreState(state)

    def _fill_recent_menu(self) -> None:
        self.recent_menu.clear()
        files = settings.recent_files()
        for i, path in enumerate(files):
            label = f"&{i + 1}  {path}" if i < 9 else path
            act = self.recent_menu.addAction(label)
            act.triggered.connect(lambda _c=False, p=path: self.open_path(p))
        if files:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("Clear List", settings.clear_recent_files)
        else:
            self.recent_menu.addAction("(empty)").setEnabled(False)

    # ---- drag and drop ------------------------------------------------------------

    @staticmethod
    def _dropped_pdfs(event) -> list[str]:
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [u.toLocalFile() for u in md.urls() if u.isLocalFile() and is_openable(u.toLocalFile())]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dropped_pdfs(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if self._dropped_pdfs(event):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for p in self._dropped_pdfs(event):
            self.open_path(p)
        event.acceptProposedAction()

    # ---- edit / view commands -----------------------------------------------------

    def undo(self) -> None:
        self._commit_form(self.current_tab())
        self._tab_call(lambda t: t.doc.undo())

    def redo(self) -> None:
        self._commit_form(self.current_tab())
        self._tab_call(lambda t: t.doc.redo())

    def find(self) -> None:
        self._tab_call(lambda t: t.search_bar.open_bar())

    def _zoom_step(self, factor: float) -> None:
        self._tab_call(lambda t: t.view.set_zoom(t.view.zoom * factor))

    def _apply_zoom_text(self, text: str) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        t = text.strip().lower()
        if t == "fit width":
            tab.view.set_fit("width")
        elif t == "fit page":
            tab.view.set_fit("page")
        else:
            try:
                tab.view.set_zoom(float(t.rstrip("%").strip()) / 100.0)
            except ValueError:
                pass
        tab.view.setFocus()
        self._update_ui()

    def _goto_page_from_edit(self) -> None:
        tab = self.current_tab()
        if tab and self.page_edit.text().strip():
            index = find_label(tab.doc, self.page_edit.text())
            if index is None:
                self.statusBar().showMessage(f"No page {self.page_edit.text().strip()}", 4000)
                self.page_edit.selectAll()
                return
            tab.view.scroll_to_page(index)
            tab.view.setFocus()
            self._update_ui()

    def _toggle_thumbnails(self, checked: bool) -> None:
        for tab in self.tab_list():
            tab.sidebar.setVisible(checked)

    # ---- page management ----------------------------------------------------------

    def _run(self, tab: DocumentTab, cmd: Command) -> bool:
        try:
            tab.doc.execute(cmd)
        except (ValueError, IndexError) as e:
            QMessageBox.warning(self, APP_TITLE, str(e))
            return False
        return True

    def _after_structure_change(self, tab: DocumentTab, rows: list[int]) -> None:
        tab.thumbnails.select_pages(rows)
        if rows:
            tab.view.scroll_to_page(rows[0])

    def delete_selection(self) -> None:
        """Del key: pages or bookmarks when the sidebar has focus, otherwise the selected annotation."""
        tab = self.current_tab()
        if tab is None:
            return
        if tab.thumbnails.hasFocus():
            self.delete_pages()
        elif tab.bookmarks.tree.hasFocus():
            tab.bookmarks.delete_selected()
        else:
            tab.view.controller.delete_selected()

    def copy_text(self) -> None:
        tab = self.current_tab()
        if tab and tab.view.controller.copy_text():
            self.statusBar().showMessage("Copied text", 2000)

    def rotate_pages(self, delta: int) -> None:
        tab = self.current_tab()
        if tab:
            self._run(tab, RotatePages(tab.selected_pages(), delta))

    def delete_pages(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        pages = tab.selected_pages()
        if len(pages) >= tab.doc.page_count:
            QMessageBox.warning(self, APP_TITLE, "You can't delete every page of a document.")
            return
        if self._run(tab, DeletePages(pages)):
            self._after_structure_change(tab, [min(pages[0], tab.doc.page_count - 1)])

    def move_pages(self, tab: DocumentTab, pages: list[int], dest: int) -> None:
        cmd = MovePages(pages, dest)
        if self._run(tab, cmd):
            self._after_structure_change(tab, cmd.new_positions)

    def insert_blank_page(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        after = tab.selected_pages()[-1]
        w, h = tab.doc.page_size(after)
        if self._run(tab, InsertBlankPage(after + 1, w, h)):
            self._after_structure_change(tab, [after + 1])

    def insert_from_file(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Insert Pages From", settings.get_value("last_dir", ""), OPEN_FILTER)
        if not path:
            return
        src = self._load_quietly(Path(path))
        if src is None:
            return
        try:
            dlg = InsertPagesDialog(Path(path).name, src.page_count, tab.selected_pages()[-1], tab.doc.page_count, self)
            if dlg.exec() != InsertPagesDialog.DialogCode.Accepted:
                return
            at = dlg.position()
            cmd = InsertPages(at, src.pdf, dlg.pages(), name=Path(path).name)
        finally:
            src.close()
        if self._run(tab, cmd):
            self._after_structure_change(tab, list(range(at, at + cmd.count)))

    def insert_files(self, tab: DocumentTab, files: list[str], at: int) -> None:
        """PDFs dropped onto the sidebar: insert all their pages at the drop point."""
        cmds: list[InsertPages] = []
        pos = at
        for f in files:
            src = self._load_quietly(Path(f))
            if src is None:
                continue
            try:
                cmds.append(InsertPages(pos, src.pdf, name=Path(f).name))
            finally:
                src.close()
            pos += cmds[-1].count
        if not cmds:
            return
        cmd = cmds[0] if len(cmds) == 1 else MacroCommand(f"Insert {len(cmds)} Files", list(cmds))
        if self._run(tab, cmd):
            self._after_structure_change(tab, list(range(at, pos)))

    def extract_selected(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        pages = tab.selected_pages()
        stem = Path(tab.doc.display_name).stem
        default_dir = tab.doc.path.parent if tab.doc.path else Path(settings.get_value("last_dir", ""))
        suffix = f"p{pages[0] + 1}" if len(pages) == 1 else f"{len(pages)}pages"
        name, _ = QFileDialog.getSaveFileName(self, "Extract Pages To", str(default_dir / f"{stem}_{suffix}.pdf"), PDF_FILTER)
        if not name:
            return
        try:
            with busy_cursor():
                out = extract_pages(tab.doc, pages, name)
        except Exception as e:  # report and keep going
            QMessageBox.critical(self, APP_TITLE, f"Could not extract pages:\n{e}")
            return
        self.statusBar().showMessage(f"Extracted {len(pages)} page(s) to {out}", 5000)
        self.open_path(out)

    def _load_quietly(self, path: Path) -> Document | None:
        """Open a PDF (prompting for a password if needed); warn and return None on failure."""
        try:
            return self._load(path)
        except (DocumentError, OSError) as e:
            QMessageBox.warning(self, APP_TITLE, str(e))
            return None

    # ---- merge / split ------------------------------------------------------------

    def merge_dialog(self) -> None:
        initial = [str(t.doc.path) for t in self.tab_list() if t.doc.path]
        dlg = MergeDialog(settings.get_value("last_dir", ""), initial=initial, parent=self)
        if dlg.exec() != MergeDialog.DialogCode.Accepted:
            return
        sources = []
        try:
            for p in dlg.paths():
                doc = self._load_quietly(Path(p))
                if doc is None:
                    return
                sources.append(doc)
            with busy_cursor():
                merged = merge_documents([(Path(p).stem, d.pdf) for p, d in zip(dlg.paths(), sources)],
                                         bookmarks=dlg.bookmarks.isChecked())
        except Exception as e:  # report and keep going
            QMessageBox.critical(self, APP_TITLE, f"Could not merge:\n{e}")
            return
        finally:
            for d in sources:
                d.close()
        self.add_document(Document(merged, modified=True, name_hint="Merged.pdf"))
        self.statusBar().showMessage(f"Merged {len(sources)} files. Save to keep the result.", 6000)

    def split_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        doc = tab.doc
        stem = Path(doc.display_name).stem
        out_dir = str(doc.path.parent if doc.path else settings.get_value("last_dir", ""))
        dlg = SplitDialog(doc.page_count, stem, out_dir, self)
        if dlg.exec() != SplitDialog.DialogCode.Accepted:
            return
        groups, target = dlg.groups(), dlg.output_dir()
        existing = [n for n in split_output_names(stem, groups) if (target / n).exists()]
        if existing:
            more = f" and {len(existing) - 3} more" if len(existing) > 3 else ""
            if QMessageBox.question(self, APP_TITLE, f"Overwrite {', '.join(existing[:3])}{more}?") != QMessageBox.StandardButton.Yes:
                return
        try:
            with busy_cursor():
                written = split_document(doc.pdf, groups, target, stem)
        except Exception as e:  # report and keep going
            QMessageBox.critical(self, APP_TITLE, f"Could not split:\n{e}")
            return
        box = QMessageBox(QMessageBox.Icon.Information, APP_TITLE, f"Created {len(written)} files in {target}.", parent=self)
        open_btn = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # ---- annotation tools ---------------------------------------------------------

    def _build_annotation_toolbar(self) -> None:
        self.addToolBarBreak()
        tb = QToolBar("Comment")
        tb.setObjectName("annotation_toolbar")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.tool_group = QActionGroup(self)
        # Optional: the signature placement tool has no button, so none may be checked.
        self.tool_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        self.tool_actions: dict[str, QAction] = {}
        menu = self.menuBar().addMenu("&Comment")
        for tool_id, label, key in TOOLS:
            act = QAction(label, self, checkable=True)
            act.setShortcut(QKeySequence(key))
            act.setToolTip(f"{label} ({key})")
            act.setData(tool_id)
            act.triggered.connect(lambda _c=False, t=tool_id: self.choose_tool(t))
            self.tool_group.addAction(act)
            self.tool_actions[tool_id] = act
            tb.addAction(act)
            menu.addAction(act)
            if tool_id in ("edit", "strikeout", "note"):
                tb.addSeparator()
        tb.addSeparator()
        tb.addActions([self.act_sign, self.act_insert_image])
        menu.addSeparator()
        menu.addActions([self.act_sign, self.act_insert_image])
        tb.addSeparator()

        self.color_btn = QToolButton()
        self.color_btn.setToolTip("Colour (applies to the selected annotation, or to the current tool)")
        self.color_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        color_menu = QMenu(self.color_btn)
        for name, rgb in COLOR_PRESETS:
            color_menu.addAction(_swatch(rgb), name, lambda c=rgb: self.apply_color(c))
        color_menu.addSeparator()
        color_menu.addAction("More Colours…", self._pick_color)
        self.color_btn.setMenu(color_menu)
        tb.addWidget(self.color_btn)

        tb.addWidget(QLabel(" Width "))
        self.width_combo = QComboBox()
        for w in (0.5, 1, 2, 3, 4, 6, 8, 12):
            self.width_combo.addItem(f"{w:g} pt", w)
        self.width_combo.activated.connect(lambda i: self.apply_width(self.width_combo.itemData(i)))
        tb.addWidget(self.width_combo)
        self._sync_tool_ui()

    def _build_tools_menu(self) -> None:
        m = self.menuBar().addMenu("&Tools")
        m.addAction(self.tool_actions["edit"])
        m.addSeparator()
        m.addActions([self.act_watermark, self.act_header, self.act_bates, self.act_remove_stamps])
        m.addSeparator()
        m.addAction(self.tool_actions["redact"])
        m.addActions([self.act_redact_text, self.act_apply_redactions])
        m.addSeparator()
        m.addAction(self.act_labels)
        m.addAction(self.act_ocr)

    def choose_tool(self, tool: str) -> None:
        tab = self.current_tab()
        # Acrobat-style: with text already selected, a markup tool applies straight away.
        if tool in ("highlight", "underline", "strikeout", "redact") and tab and tab.view.controller.text_sel:
            tab.view.controller.apply_markup(tool)
            self._sync_tool_ui()
            return
        self.tools.set_tool(tool)
        if tab:
            tab.view.setFocus()

    def _selected_annotation(self):
        tab = self.current_tab()
        return tab.view.controller if tab and tab.view.controller.selected else None

    def apply_color(self, rgb) -> None:
        ctl = self._selected_annotation()
        if ctl and self.tools.tool == "select":
            ctl.restyle_selected(color=tuple(rgb))
        else:
            self.tools.set_color(tuple(rgb))

    def apply_width(self, width: float) -> None:
        ctl = self._selected_annotation()
        if ctl and self.tools.tool == "select":
            ctl.restyle_selected(width=width)
        else:
            self.tools.set_width(width)

    def _pick_color(self) -> None:
        start = QColor.fromRgbF(*self.tools.style().color)
        c = QColorDialog.getColor(start, self, "Annotation Colour")
        if c.isValid():
            self.apply_color((c.redF(), c.greenF(), c.blueF()))

    def _sync_tool_ui(self) -> None:
        tool = self.tools.tool
        act = self.tool_actions.get(tool)
        if act and not act.isChecked():
            act.setChecked(True)
        elif act is None and self.tool_group.checkedAction():
            self.tool_group.checkedAction().setChecked(False)
        editing_selection = tool == "select" and self._selected_annotation() is not None
        styled = tool in self.tool_actions and tool not in UNSTYLED_TOOLS
        self.color_btn.setEnabled(styled or editing_selection)
        self.color_btn.setIcon(_swatch(self.tools.style().color if styled else (0.5, 0.5, 0.5)))
        self.width_combo.setEnabled(tool in WIDTH_TOOLS or editing_selection)
        width = self.tools.style().width
        idx = self.width_combo.findData(width)
        if idx >= 0:
            self.width_combo.setCurrentIndex(idx)

    # ---- signatures / export / print ----------------------------------------------

    def sign_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        dlg = SignatureManagerDialog(self.signatures, self)
        if dlg.exec() == SignatureManagerDialog.DialogCode.Accepted and dlg.chosen:
            self.tools.start_signature(dlg.chosen.read_bytes())
            tab.view.setFocus()
            self.statusBar().showMessage("Click to place the signature, or drag to size it. Esc cancels.", 6000)

    def insert_image_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        data = self._choose_image()
        if data is not None:
            self._start_placing_image(tab, data)

    def _choose_image(self) -> bytes | None:
        """Ask for a picture file; its bytes, upright, or None."""
        path, _ = QFileDialog.getOpenFileName(self, "Insert Image", settings.get_value("image_dir", ""),
                                              f"{IMAGE_FILTER};;All files (*)")
        if not path:
            return None
        settings.set_value("image_dir", str(Path(path).parent))
        try:
            return upright_image(Path(path).read_bytes(), Path(path).name)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Insert Image", str(e) if isinstance(e, ValueError) else f"Could not read {path}:\n{e}")
            return None

    def paste_image(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        data = self._clipboard_image()
        if data is None:
            self.statusBar().showMessage("There's no picture on the clipboard to paste.", 5000)
            return
        self._start_placing_image(tab, data)

    def _clipboard_image(self) -> bytes | None:
        image = QGuiApplication.clipboard().image()
        if image.isNull():
            return None
        buf = QByteArray()
        out = QBuffer(buf)
        out.open(QIODevice.OpenModeFlag.WriteOnly)
        image.convertToFormat(QImage.Format.Format_ARGB32).save(out, "PNG")
        out.close()
        return bytes(buf.data())

    def _start_placing_image(self, tab: DocumentTab, data: bytes, at: tuple[int, QPointF] | None = None) -> None:
        """Start placing a picture (click or drag on a page), or with `at` (page, point)
        put it there straight away."""
        # The picture's own size (at its resolution), but at most half the page width.
        page_width = tab.doc.page_size(at[0] if at else tab.view.current_page)[0]
        width = min(natural_size(data)[0], page_width / 2)
        self.tools.start_placing(data, "image", width=max(width, 24.0))
        tab.view.setFocus()
        if at:
            tab.view.controller.place_at(*at)
        else:
            self.statusBar().showMessage("Click to place the image, or drag to size it. Esc cancels.", 6000)

    # ---- right-click menu on the page ---------------------------------------------

    def page_context_menu(self, tab: DocumentTab, index: int, p: QPointF, global_pos) -> None:
        """What's under the pointer (an annotation, selected text or a picture) first, then
        things to do with the page."""
        ctl = tab.view.controller
        if self.tools.tool == "place":
            ctl.escape()  # right-click cancels placing, as Esc does
        menu = QMenu(self)
        annot = ctl.annot_at(index, p)
        if annot is not None:
            ctl.select(index, annot)
            self._annotation_menu(menu, tab, index, annot)
        elif ctl.selection_contains(index, p):
            self._text_menu(menu, tab, index)
        elif self.tools.tool == "edit" and (block := ctl.content.item_at(index, p)) is not None \
                and isinstance(block, TextBlock):
            menu.addAction("Edit Text", lambda: ctl.content.edit(index, block))
        elif (hit := image_at(tab.doc, index, (p.x(), p.y()))) is not None:
            self._picture_menu(menu, tab, index, hit[0], hit[1], image_use_at(tab.doc, index, (p.x(), p.y())))
        if not menu.isEmpty():
            menu.addSeparator()
        self._page_menu(menu, tab, index, p, here=annot is None)
        self.context_menu = menu  # (tests reach it here)
        self._exec_menu(menu, global_pos)

    def _exec_menu(self, menu: QMenu, global_pos) -> None:
        menu.exec(global_pos)  # (separate so tests can skip the blocking part)

    def _annotation_menu(self, menu: QMenu, tab: DocumentTab, index: int, a) -> None:
        ctl = tab.view.controller
        if a.text_editable:
            menu.addAction("Edit Text…", lambda: ctl.edit_text(index, a))
        if a.subtype == "Redact":
            menu.addAction(self.act_apply_redactions)
        elif a.subtype != "Stamp":
            colours = menu.addMenu("Colour")
            for name, rgb in COLOR_PRESETS:
                colours.addAction(_swatch(rgb), name, lambda c=rgb: ctl.restyle_selected(color=tuple(c)))
            colours.addSeparator()
            colours.addAction("More Colours…", self._pick_color)
        if a.subtype in WIDTH_SUBTYPES:
            widths = menu.addMenu("Line Width")
            for w in (0.5, 1, 2, 3, 4, 6, 8, 12):
                widths.addAction(f"{w:g} pt", lambda w=w: ctl.restyle_selected(width=float(w)))
        image = annotation_image(tab.doc, index, a.nm) if a.subtype == "Stamp" else None
        if image is not None:
            menu.addAction("Copy Image", lambda: self._copy_image(tab, image))
            menu.addAction("Save Image As…", lambda: self._save_image(tab, image))
            if a.is_image:
                menu.addAction("Recognize Text in Image",
                               lambda: self._recognize_region(tab, index, a.rect, a.nm))
        if not menu.isEmpty():
            menu.addSeparator()
        menu.addAction("Delete", ctl.delete_selected)

    def _text_menu(self, menu: QMenu, tab: DocumentTab, index: int) -> None:
        ctl = tab.view.controller
        menu.addAction("Copy", self.copy_text)
        menu.addSeparator()
        for kind, label in (("highlight", "Highlight"), ("underline", "Underline"), ("strikeout", "Strikethrough")):
            menu.addAction(label, lambda k=kind: ctl.apply_markup(k))
        menu.addAction("Mark for Redaction", lambda: ctl.apply_markup("redact"))
        menu.addSeparator()
        text = " ".join(ctl.selected_text().split())
        rects = ctl.layout(index).rects(ctl.text_sel[1])
        top = min(r[1] for r in rects) if rects else 0.0
        title = text if len(text) <= 80 else text[:79] + "…"
        menu.addAction("Bookmark Selected Text", lambda: tab.add_bookmark((index, max(0.0, top - 6)), title))

    def _picture_menu(self, menu: QMenu, tab: DocumentTab, index: int, image, rect, use=None) -> None:
        menu.addAction("Copy Image", lambda: self._copy_image(tab, image))
        menu.addAction("Save Image As…", lambda: self._save_image(tab, image))
        menu.addAction("Recognize Text in Image", lambda: self._recognize_region(tab, index, rect))
        if use is not None:  # drawn directly by the page: editable
            menu.addSeparator()
            menu.addAction("Move or Resize Picture", lambda: self._edit_picture(tab, index, use))
            menu.addAction("Replace Picture…", lambda: self._replace_picture(tab, index, use))
            menu.addAction("Delete Picture", lambda: self._run(tab, DeleteImage(tab.doc.page_ids[index], use)))

    def _edit_picture(self, tab: DocumentTab, index: int, use) -> None:
        self.choose_tool("edit")
        tab.view.controller.content.select_image(index, use)

    def _replace_picture(self, tab: DocumentTab, index: int, use) -> None:
        data = self._choose_image()
        if data is not None:
            self._run(tab, ReplaceImage(tab.doc.page_ids[index], use, data))

    def _page_menu(self, menu: QMenu, tab: DocumentTab, index: int, p: QPointF, here: bool) -> None:
        if here:  # (not on an annotation: there, "here" would mean on top of it)
            paste = menu.addAction("Paste Image Here", lambda: self._paste_here(tab, index, p))
            paste.setEnabled(not QGuiApplication.clipboard().image().isNull())
            menu.addAction("Insert Image Here…", lambda: self._insert_image_here(tab, index, p))
            menu.addAction("Add Sticky Note Here…", lambda: tab.view.controller.add_note_at(index, p))
            menu.addAction("Add Bookmark Here", lambda: tab.add_bookmark((index, max(0.0, p.y() - 12))))
            menu.addSeparator()
        menu.addAction(self.act_rotate_left.icon(), "Rotate Page Left", lambda: self._rotate_one(tab, index, -90))
        menu.addAction(self.act_rotate_right.icon(), "Rotate Page Right", lambda: self._rotate_one(tab, index, 90))
        menu.addAction("Recognize Text (OCR)…", lambda: self._ocr_page(tab, index))
        delete = menu.addAction("Delete Page", lambda: self._delete_one(tab, index))
        delete.setEnabled(tab.doc.page_count > 1)

    def _paste_here(self, tab: DocumentTab, index: int, p: QPointF) -> None:
        data = self._clipboard_image()
        if data is not None:
            self._start_placing_image(tab, data, at=(index, p))

    def _insert_image_here(self, tab: DocumentTab, index: int, p: QPointF) -> None:
        data = self._choose_image()
        if data is not None:
            self._start_placing_image(tab, data, at=(index, p))

    def _rotate_one(self, tab: DocumentTab, index: int, delta: int) -> None:
        self._run(tab, RotatePages([index], delta))

    def _delete_one(self, tab: DocumentTab, index: int) -> None:
        if self._run(tab, DeletePages([index])):
            self._after_structure_change(tab, [min(index, tab.doc.page_count - 1)])

    def _ocr_page(self, tab: DocumentTab, index: int) -> None:
        from .ocr import run_ocr

        message = run_ocr(self, tab.doc, index, [index])
        if message:
            self.statusBar().showMessage(message, 8000)

    def _recognize_region(self, tab: DocumentTab, index: int, rect, annotation: str | None = None) -> None:
        from .ocr import recognize_region

        tab.view.controller.select(index, None)
        try:
            message = recognize_region(self, tab.doc, index, rect, annotation)
        except ValueError as e:
            message = str(e)
        if message:
            self.statusBar().showMessage(message, 12000)

    def _copy_image(self, tab: DocumentTab, image) -> None:
        data, _ext = encode_image(tab.doc, image)
        QGuiApplication.clipboard().setImage(QImage.fromData(data))
        self.statusBar().showMessage("Image copied.", 3000)

    def _save_image(self, tab: DocumentTab, image) -> None:
        data, ext = encode_image(tab.doc, image)
        stem = Path(tab.doc.display_name).stem
        start = Path(settings.get_value("image_dir", "") or (tab.doc.path.parent if tab.doc.path else ""))
        kinds = {"jpg": "JPEG image (*.jpg)", "jp2": "JPEG 2000 image (*.jp2)", "png": "PNG image (*.png)"}
        name, _ = QFileDialog.getSaveFileName(self, "Save Image As", str(start / f"{stem}_p{image.page + 1}_image.{ext}"),
                                              f"{kinds[ext]};;All files (*)")
        if not name:
            return
        try:
            Path(name).write_bytes(data)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, f"Could not save the image:\n{e}")
            return
        settings.set_value("image_dir", str(Path(name).parent))
        self.statusBar().showMessage(f"Saved {name}", 5000)

    def _toggle_flatten(self, checked: bool) -> None:
        settings.set_value("flatten_signatures", "true" if checked else "false")

    def export_images_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        doc = tab.doc
        out_dir = str(doc.path.parent if doc.path else settings.get_value("last_dir", ""))
        dlg = ExportImagesDialog(doc.page_count, tab.view.current_page, tab.selected_pages(),
                                 Path(doc.display_name).stem, out_dir, self)
        if dlg.exec() != ExportImagesDialog.DialogCode.Accepted:
            return
        from PySide6.QtWidgets import QProgressDialog

        pages = dlg.pages()
        progress = QProgressDialog("Exporting images…", "Cancel", 0, len(pages), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(400)

        def tick(n: int) -> bool:
            progress.setValue(n)
            return not progress.wasCanceled()

        try:
            written = export_images(doc, pages, dlg.output_dir(), Path(doc.display_name).stem, fmt=dlg.fmt(),
                                    dpi=dlg.dpi.value(), jpeg_quality=dlg.quality.value(), progress=tick)
        except Exception as e:  # report and keep going
            QMessageBox.critical(self, APP_TITLE, f"Could not export images:\n{e}")
            return
        finally:
            progress.close()
        self.statusBar().showMessage(f"Exported {len(written)} image(s) to {dlg.output_dir()}", 6000)

    def _convert(self, name: str) -> None:
        """Run one of the export functions in ui/convert.py on the current document."""
        tab = self.current_tab()
        if tab is None:
            return
        self._commit_form(tab)
        from . import convert

        message = getattr(convert, name)(self, tab.doc, tab.view.current_page, tab.selected_pages())
        if message:
            self.statusBar().showMessage(message, 8000)

    def recognize_text(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        from .ocr import run_ocr

        message = run_ocr(self, tab.doc, tab.view.current_page, tab.selected_pages())
        if message:
            self.statusBar().showMessage(message, 8000)

    # ---- page labels, stamps, redaction ---------------------------------------------

    def page_labels_dialog(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        dlg = PageLabelsDialog(get_label_ranges(tab.doc), tab.doc.page_count, tab.view.current_page, self)
        if dlg.exec():
            self._run(tab, SetPageLabels(dlg.ranges()))

    def _scoped(self, dialog_cls, **kw):
        tab = self.current_tab()
        if tab is None:
            return None, None
        self._commit_form(tab)
        dlg = dialog_cls(tab.doc.page_count, tab.view.current_page, tab.selected_pages(), parent=self, **kw)
        if not dlg.exec():
            return tab, None
        return tab, dlg

    def watermark_dialog(self) -> None:
        tab, dlg = self._scoped(WatermarkDialog)
        if dlg:
            ids = [tab.doc.page_ids[i] for i in dlg.scope.pages()]
            with busy_cursor():
                self._run(tab, AddWatermark(ids, dlg.spec()))

    def header_footer_dialog(self, bates: bool) -> None:
        tab, dlg = self._scoped(HeaderFooterDialog, bates=bates)
        if dlg:
            ids = [tab.doc.page_ids[i] for i in dlg.scope.pages()]
            with busy_cursor():
                self._run(tab, AddHeaderFooter(ids, dlg.spec(), file_name=tab.doc.display_name))

    def remove_stamps_dialog(self) -> None:
        tab, dlg = self._scoped(RemoveStampsDialog)
        if dlg:
            ids = [tab.doc.page_ids[i] for i in dlg.scope.pages()]
            with busy_cursor():
                self._run(tab, RemoveStamps(ids, dlg.kinds()))

    def mark_text_for_redaction(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        start = tab.search_bar.edit.text() or tab.view.controller.selected_text()
        text, ok = QInputDialog.getText(self, "Mark Text for Redaction",
                                        "Mark every occurrence of (not case-sensitive):", text=start)
        if not ok or not text.strip():
            return
        with busy_cursor():
            areas = search_areas(tab.doc, text.strip())
        if not areas:
            self.statusBar().showMessage(f"“{text.strip()}” was not found", 5000)
            return
        if self._run(tab, mark_areas(tab.doc, areas, "Mark Text for Redaction")):
            pages = len({i for i, _ in areas})
            self.statusBar().showMessage(f"Marked {len(areas)} occurrence(s) on {pages} page(s). Review the marks, "
                                         "then use Tools → Apply Redactions.", 8000)

    def apply_redactions(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        self._commit_form(tab)
        counts = redaction_counts(tab.doc)
        if not counts:
            QMessageBox.information(self, APP_TITLE, "There are no redaction marks. Use the Redact tool (X) to mark "
                                                    "text or areas first.")
            return
        n, pages = sum(counts.values()), len(counts)
        answer = QMessageBox.warning(
            self, "Apply Redactions",
            f"Apply {n} redaction mark(s) on {pages} page(s)?\n\nThe text, pictures and drawings under the marks "
            "are removed and the areas blacked out. Links, comments and form fields over them are removed too. "
            "You can undo this until you close the file, but once saved the content is gone for good.",
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Apply:
            return
        ids = [tab.doc.page_ids[i] for i in sorted(counts)]
        with busy_cursor():
            if self._run(tab, ApplyRedactions(ids)):
                self.statusBar().showMessage(f"Applied {n} redaction(s). Save to make them permanent.", 8000)

    def print_current(self) -> None:
        tab = self.current_tab()
        if tab is None:
            return
        self._commit_form(tab)
        try:
            n = print_document(self, tab.doc, tab.view.current_page, tab.selected_pages())
        except RuntimeError as e:
            QMessageBox.critical(self, APP_TITLE, str(e))
            return
        if n is not None:
            self.statusBar().showMessage(f"Sent {n} page(s) to the printer", 5000)


def _swatch(rgb) -> QIcon:
    pix = QPixmap(16, 16)
    pix.fill(QColor.fromRgbF(*rgb))
    return QIcon(pix)


def _separator(parent) -> QAction:
    act = QAction(parent)
    act.setSeparator(True)
    return act
