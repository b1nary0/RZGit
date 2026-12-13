"""A tab group of panels (spec §6.2): labels follow each panel's header text,
and the tabs reorder along the bar, from their right-click menu or with
Ctrl+Shift+PgUp/PgDn. Tab moves belong to each group, not to AppActions."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Slot
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QTabWidget

from rzgit.ui.panels.panel import Panel
from rzgit.ui.widgets.context_menu import show_menu


class PanelTabs(QTabWidget):
    """Tabs whose labels follow each panel's header text. The tabs can be
    reordered: dragged along the bar, from their right-click menu (after the
    panel's header actions) or with Ctrl+Shift+PgUp/PgDn (spec §6.2)."""

    def __init__(self):
        super().__init__()
        self.setDocumentMode(True)
        self.tabBar().setMovable(True)
        self.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabBar().customContextMenuRequested.connect(self._show_menu)

        for key, slot in (("Ctrl+Shift+PgUp", self._move_current_left),
                          ("Ctrl+Shift+PgDown", self._move_current_right)):
            action = QAction(self)
            action.setShortcut(QKeySequence(key))
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(slot)
            self.addAction(action)

    def menu_for(self, index: int) -> QMenu | None:
        """The menu of the tab at ``index``: its panel's header actions, then Move
        Left and Move Right; None if there is no tab there."""
        panel = self.widget(index)

        if not isinstance(panel, Panel):
            return None

        menu = QMenu(self)

        if panel.header_actions:
            menu.addActions(list(panel.header_actions))
            menu.addSeparator()

        for text, step in (("Move &Left", -1), ("Move &Right", 1)):
            action = menu.addAction(text)
            action.setEnabled(self.neighbour(index, step) is not None)
            action.triggered.connect(lambda _=False, s=step: self.move_tab(self.indexOf(panel), s))

        return menu

    def neighbour(self, index: int, step: int) -> int | None:
        """The nearest shown tab from ``index`` in the direction of ``step`` (-1
        left, 1 right), or None. Collapsed panels' tabs are skipped."""
        i = index + step

        while 0 <= i < self.count():
            if self.isTabVisible(i):
                return i

            i += step

        return None

    def move_tab(self, index: int, step: int) -> None:
        """Move the tab at ``index`` past its shown neighbour on one side; the
        current tab stays on the same panel."""
        target = self.neighbour(index, step) if 0 <= index < self.count() else None

        if target is not None:
            self.tabBar().moveTab(index, target)

    @Slot()
    def _move_current_left(self) -> None:
        self.move_tab(self.currentIndex(), -1)

    @Slot()
    def _move_current_right(self) -> None:
        self.move_tab(self.currentIndex(), 1)

    def _show_menu(self, pos: QPoint) -> None:
        menu = self.menu_for(self.tabBar().tabAt(pos))

        if menu is not None:
            show_menu(menu, self.tabBar(), pos)

    def add_panel(self, panel: Panel) -> None:
        self.addTab(panel, panel.header)
        # Bound slots: Qt drops the connections when these tabs are deleted.
        panel.header_changed.connect(self._retitle)
        panel.activate_requested.connect(self._activate)

    @Slot(str)
    def _retitle(self, text: str) -> None:
        index = self.indexOf(self.sender())

        if index >= 0:  # the panel may have moved to another container
            self.setTabText(index, text)

    @Slot()
    def _activate(self) -> None:
        index = self.indexOf(self.sender())

        if index >= 0:
            self.setCurrentIndex(index)
