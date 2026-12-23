"""Bookmarks sidebar tab: the PDF outline as a tree. Click to go there; add, rename
(F2 or double-click), delete and drag to reorder or nest. Every change is one undoable
SetBookmarks command."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdfeditor.core import Document, Event
from pdfeditor.core.bookmarks import Bookmark, SetBookmarks, new_bookmark, read_bookmarks, to_toc

ROLE = Qt.ItemDataRole.UserRole


class _Tree(QTreeWidget):
    moved = Signal()

    def dropEvent(self, event) -> None:
        super().dropEvent(event)
        self.moved.emit()


class BookmarkPanel(QWidget):
    """`location()` gives (page, y) for new bookmarks: the top of the page view."""

    navigate = Signal(int, float)  # page, y (points from the top; -1: top of page)

    def __init__(self, doc: Document, location: Callable[[], tuple[int, float]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = doc
        self.location = location
        self._loading = False
        self._shown: list = []

        self.tree = _Tree()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed
                                  | QAbstractItemView.EditTrigger.DoubleClicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.tree.itemClicked.connect(self._go)
        self.tree.itemActivated.connect(self._go)
        self.tree.itemChanged.connect(self._renamed)
        self.tree.moved.connect(lambda: self._commit("Move Bookmark"))
        self.tree.itemSelectionChanged.connect(self._update_actions)

        self.act_add = self._action("Add Bookmark", self.add_bookmark, None,
                                    "Bookmark the top of the current view, after the selected bookmark (Ctrl+B)")
        self.act_child = self._action("Add Sub-Bookmark", lambda: self.add_bookmark(child=True), None,
                                      "Bookmark the current view inside the selected bookmark")
        self.act_rename = self._action("Rename", self.rename_selected, None, "Rename the selected bookmark (F2)")
        self.act_retarget = self._action("Set to Current View", self.retarget_selected, None,
                                         "Make the selected bookmark go to the top of the current view")
        self.act_delete = self._action("Delete", self.delete_selected, None, "Delete the selected bookmarks (Del)")
        self.act_add.setIconText("Add")
        for act in (self.act_add, self.act_child, self.act_rename, self.act_retarget, self.act_delete):
            self.tree.addAction(act)

        bar = QToolBar()
        bar.setIconSize(bar.iconSize() * 0.8)
        bar.addActions([self.act_add, self.act_delete])
        self.empty = QLabel("No bookmarks. Add one for the current view with Add (Ctrl+B).")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.empty.setContentsMargins(8, 12, 8, 8)
        self.empty.setEnabled(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(bar)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.empty, 1)
        doc.add_listener(self._on_doc_event)
        self.reload()

    def _action(self, text: str, slot, shortcut: str | None, tip: str) -> QAction:
        act = QAction(text, self)
        act.triggered.connect(slot)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.setToolTip(tip)
        act.setStatusTip(tip)
        return act

    def shutdown(self) -> None:
        self.doc.remove_listener(self._on_doc_event)

    # ---- tree <-> document --------------------------------------------------------

    def _on_doc_event(self, event: Event, _data: object) -> None:
        if event in (Event.HISTORY, Event.STRUCTURE) and self.doc.pdf.get_toc() != self._shown:
            self.reload()

    def _item(self, bm: Bookmark) -> QTreeWidgetItem:
        item = QTreeWidgetItem([bm.title, str(bm.page + 1) if bm.page >= 0 else ""])
        item.setData(0, ROLE, bm)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setToolTip(0, bm.title if bm.page >= 0 else f"{bm.title} (not a page in this file)")
        for child in bm.children:
            item.addChild(self._item(child))
        return item

    def reload(self) -> None:
        self._loading = True
        try:
            expanded = {self._key(i) for i in self._all_items() if i.isExpanded()}
            first_load = not self._shown and self.tree.topLevelItemCount() == 0
            self.tree.clear()
            for bm in read_bookmarks(self.doc):
                self.tree.addTopLevelItem(self._item(bm))
            for item in self._all_items():
                bm: Bookmark = item.data(0, ROLE)
                if self._key(item) in expanded or (first_load and not bm.dest.get("collapse", False)):
                    item.setExpanded(True)
            self._shown = self.doc.pdf.get_toc()
        finally:
            self._loading = False
        has = self.tree.topLevelItemCount() > 0
        self.tree.setVisible(has)
        self.empty.setVisible(not has)
        self._update_actions()

    @staticmethod
    def _key(item: QTreeWidgetItem) -> tuple:
        path = []
        while item is not None:
            path.append(item.text(0))
            item = item.parent()
        return tuple(reversed(path))

    def _all_items(self) -> list[QTreeWidgetItem]:
        out: list[QTreeWidgetItem] = []

        def walk(item: QTreeWidgetItem) -> None:
            out.append(item)
            for k in range(item.childCount()):
                walk(item.child(k))

        for k in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(k))
        return out

    def _bookmarks(self) -> list[Bookmark]:
        """The tree as it now stands (after drags and renames)."""

        def build(item: QTreeWidgetItem) -> Bookmark:
            old: Bookmark | None = item.data(0, ROLE)
            if old is None:  # an item Qt recreated (e.g. while dragging): rebuild from its page
                page = int(item.text(1)) - 1 if item.text(1).isdigit() else -1
                old = new_bookmark(item.text(0), page) if page >= 0 else Bookmark(item.text(0), -1)
            dest = dict(old.dest)
            if item.childCount():
                dest["collapse"] = not item.isExpanded()
            return Bookmark(item.text(0), old.page, dest, [build(item.child(k)) for k in range(item.childCount())])

        return [build(self.tree.topLevelItem(k)) for k in range(self.tree.topLevelItemCount())]

    def _commit(self, label: str, bookmarks: list[Bookmark] | None = None) -> None:
        bookmarks = self._bookmarks() if bookmarks is None else bookmarks
        if to_toc(bookmarks) == to_toc(read_bookmarks(self.doc)):
            return
        self.doc.execute(SetBookmarks(bookmarks, label))  # its HISTORY event reloads the tree

    # ---- actions ------------------------------------------------------------------

    def _go(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        bm: Bookmark | None = item.data(0, ROLE)
        if bm is not None and 0 <= bm.page < self.doc.page_count:
            rotated = self.doc.pdf[bm.page].rotation != 0  # y of a rotated page's target is unreliable
            y = bm.y
            self.navigate.emit(bm.page, -1.0 if y is None or rotated else y)

    def _renamed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._loading or column != 0:
            return
        bm: Bookmark | None = item.data(0, ROLE)
        if bm is None:
            return
        if not item.text(0).strip():
            self._loading = True
            item.setText(0, bm.title)  # an empty title would be invisible; keep the old one
            self._loading = False
            return
        if item.text(0) != bm.title:
            self._commit("Rename Bookmark")

    def _update_actions(self) -> None:
        n = len(self.tree.selectedItems())
        self.act_child.setEnabled(n == 1)
        self.act_rename.setEnabled(n == 1)
        self.act_retarget.setEnabled(n == 1)
        self.act_delete.setEnabled(n > 0)

    def add_bookmark(self, _checked: bool = False, child: bool = False,
                     at: tuple[int, float] | None = None, title: str | None = None) -> None:
        """Bookmark `at` (page, y), by default the top of the view; with no `title` the name
        is typed in straight away."""
        page, y = at or self.location()
        bm = new_bookmark(title or f"Page {page + 1}", page, y)
        tree = self._bookmarks()
        sel = self.tree.currentItem() if self.tree.selectedItems() else None
        if sel is None:
            # No selection: among the top-level bookmarks, in page order.
            pos = next((k for k, b in enumerate(tree) if b.page > page), len(tree))
            tree.insert(pos, bm)
            path = [pos]
        else:
            path = self._path(sel)
            siblings, idx = self._locate(tree, path)
            if child:
                siblings[idx].children.append(bm)
                siblings[idx].dest["collapse"] = False
                path = path + [len(siblings[idx].children) - 1]
            else:
                siblings.insert(idx + 1, bm)
                path = path[:-1] + [idx + 1]
        self._commit("Add Bookmark", tree)
        item = self._item_at(path)
        if item is not None:
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)
            if title is None:
                self.tree.editItem(item, 0)  # type the name straight away

    def rename_selected(self) -> None:
        item = self.tree.currentItem()
        if item is not None:
            self.tree.editItem(item, 0)

    def retarget_selected(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        page, y = self.location()
        tree = self._bookmarks()
        siblings, idx = self._locate(tree, self._path(item))
        old = siblings[idx]
        siblings[idx] = Bookmark(old.title, page, new_bookmark(old.title, page, y).dest, old.children)
        self._commit("Change Bookmark", tree)

    def delete_selected(self) -> None:
        paths = sorted((self._path(i) for i in self.tree.selectedItems()), reverse=True)
        if not paths:
            return
        tree = self._bookmarks()
        for path in paths:  # deepest/last first, so earlier paths stay valid
            try:
                siblings, idx = self._locate(tree, path)
            except IndexError:
                continue  # inside a bookmark already deleted with its parent
            del siblings[idx]
        self._commit("Delete Bookmark" if len(paths) == 1 else f"Delete {len(paths)} Bookmarks", tree)

    # ---- paths (index lists from the top level) -----------------------------------

    @staticmethod
    def _path(item: QTreeWidgetItem) -> list[int]:
        path = []
        while item is not None:
            parent = item.parent()
            path.append(parent.indexOfChild(item) if parent else item.treeWidget().indexOfTopLevelItem(item))
            item = parent
        return list(reversed(path))

    @staticmethod
    def _locate(tree: list[Bookmark], path: list[int]) -> tuple[list[Bookmark], int]:
        siblings = tree
        for k in path[:-1]:
            siblings = siblings[k].children
        if not 0 <= path[-1] < len(siblings):
            raise IndexError(path)
        return siblings, path[-1]

    def _item_at(self, path: list[int]) -> QTreeWidgetItem | None:
        item = self.tree.topLevelItem(path[0])
        for k in path[1:]:
            item = item.child(k) if item is not None else None
        return item
