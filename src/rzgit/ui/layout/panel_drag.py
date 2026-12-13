"""Dragging panels (spec §6.2): a drag starts from a header or a tab, the drop
indicator shows where the panel would go, and the drop is applied after
``QDrag.exec`` returns, never inside it, because ``apply`` deletes the header or
tab bar the drag started from. Along its bar a tab reorders live; leaving the
bar first puts it back (a synthetic release ends Qt's move), so one gesture
reorders or moves, never both. A fixed host (a commit window) allows no drag.

``PanelDrag`` is the host's event filter on its headers and tab bars, and on the
application while a drag runs; it reads the host's panels and state and
applies the new state through it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QMimeData, QObject, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QDrag, QDropEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QTabBar, QWidget

from rzgit.ui.layout.area_pane import AreaPane
from rzgit.ui.layout.drop_indicator import DropIndicator, zone_rect
from rzgit.ui.layout.layout_model import DropZone, LayoutState, drop_zone
from rzgit.ui.layout.panel_frame import PanelFrame
from rzgit.ui.layout.panel_tabs import PanelTabs
from rzgit.ui.panels.panel import Panel

if TYPE_CHECKING:
    from rzgit.ui.layout.layout_host import LayoutHost
    from rzgit.ui.theme.theme_manager import ThemeManager

PANEL_MIME = "application/x-rzgit-panel"  # a dragged panel's id (§6.2)
_DRAG_EVENTS = frozenset({QEvent.Type.DragEnter, QEvent.Type.DragMove,
                          QEvent.Type.DragLeave, QEvent.Type.Drop})


def drag_source(watched: QObject, pos: QPoint) -> str | None:
    """The movable panel whose header or tab ``watched`` is (the tab at ``pos``)."""
    parent = watched.parentWidget() if isinstance(watched, QWidget) else None
    panel: QWidget | None = None  # a tab's page may be any widget

    if isinstance(parent, PanelFrame) and watched is parent.header:
        panel = parent.panel
    elif isinstance(watched, QTabBar) and isinstance(parent, PanelTabs):
        index = watched.tabAt(pos)
        panel = parent.widget(index) if index >= 0 else None

    return panel.panel_id if isinstance(panel, Panel) and panel.movable else None


class PanelDrag(QObject):
    def __init__(self, host: LayoutHost, theme: ThemeManager, fixed: bool) -> None:
        """``fixed``: the host shows each state as given; nothing is dropped."""
        super().__init__(host)
        self._host = host
        self._fixed = fixed
        # The press a drag may start from (where, the panel, and its tab's index, -1
        # for a header), whether QDrag.exec is running, and the state to apply once
        # it returns.
        self._press: tuple[QPoint, str, int] | None = None
        self._dragging = False
        self._pending: LayoutState | None = None
        self.indicator = DropIndicator(theme, host)

    def drag_panel(self, panel_id: str) -> None:
        """Run a drag of ``panel_id``; a drop on a target moves it once the drag ends.

        While it runs, the host filters the application's drag events: Qt sends
        them only to the deepest widget that accepts drops (a text box), never on
        to its parents, so the host sees them all this way.
        """
        mime = QMimeData()
        mime.setData(PANEL_MIME, panel_id.encode())
        drag = QDrag(self._host)
        drag.setMimeData(mime)
        self._dragging, self._pending = True, None
        app = QApplication.instance()
        app.installEventFilter(self)

        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            app.removeEventFilter(self)
            self._dragging = False
            self.indicator.hide()

        # Only now: apply deletes the header or tab bar the drag started from.
        state, self._pending = self._pending, None

        if state is not None:
            self._host.apply(state)

    def drop_target(self, panel_id: str, pos: QPoint) -> tuple[LayoutState, QRect] | None:
        """Dropping ``panel_id`` at ``pos`` (host coordinates): the new state, and the
        part of the window the panel would take. None if ``pos`` isn't a target or
        nothing changes."""
        dragged = self._host.panels.get(panel_id)

        if dragged is None or not dragged.movable or self._fixed:
            return None

        pane = self._pane_at(pos, panel_id)

        if pane is None:
            return None

        widget, target, on_tab_bar = pane
        rect = QRect(widget.mapTo(self._host, QPoint(0, 0)), widget.size())
        state = self._host.state()

        if isinstance(widget, AreaPane):  # an empty area: the panel fills it
            moved = state.move_to_area(panel_id, widget.area)
            return None if moved is state else (moved, rect)

        zone = DropZone.CENTER if on_tab_bar else drop_zone(
            (pos.x() - rect.x()) / max(rect.width(), 1),
            (pos.y() - rect.y()) / max(rect.height(), 1))
        moved = state.move(panel_id, target, zone)
        return None if moved is state else (moved, zone_rect(rect, zone))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Start a drag from a section header or a tab (the host installs it on them),
        and, while one runs, handle the drag events of every widget in the host."""
        kind = event.type()

        if kind in _DRAG_EVENTS:
            if self._dragging and isinstance(watched, QWidget) \
                    and (watched is self._host or self._host.isAncestorOf(watched)):
                self._on_drag_event(watched, event)
                return True

            return False

        if (kind == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent)
                and event.button() == Qt.MouseButton.LeftButton):
            point = event.position().toPoint()
            panel_id = drag_source(watched, point)
            index = watched.tabAt(point) if isinstance(watched, QTabBar) else -1
            self._press = (point, panel_id, index) if panel_id is not None else None
        elif (kind == QEvent.Type.MouseMove and self._press is not None
                and isinstance(event, QMouseEvent) and event.buttons() & Qt.MouseButton.LeftButton):
            start, panel_id, index = self._press
            pos, distance = event.position().toPoint(), QApplication.startDragDistance()

            if isinstance(watched, QTabBar):
                if watched.rect().adjusted(-distance, -distance, distance, distance) \
                        .contains(pos):
                    return False  # along the bar: Qt moves the tab (§6.2)

                self._press = None
                self._end_tab_move(watched, pos, panel_id, index)
                self._host.drag_panel(panel_id)  # the host's, its one way in
                return True

            if (pos - start).manhattanLength() >= distance:
                self._press = None
                self._host.drag_panel(panel_id)  # the host's, its one way in
                return True
        elif kind == QEvent.Type.MouseButtonRelease:
            self._press = None

        return super().eventFilter(watched, event)

    def _end_tab_move(self, bar: QTabBar, pos: QPoint, panel_id: str, index: int) -> None:
        """End Qt's move of ``panel_id``'s tab (a release it reads as the end of the
        gesture) and put the tab back at ``index``, where the press found it."""
        QApplication.sendEvent(bar, QMouseEvent(
            QEvent.Type.MouseButtonRelease, QPointF(pos), QPointF(bar.mapToGlobal(pos)),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        now = bar.parentWidget().indexOf(self._host.panels[panel_id])

        if index >= 0 and now >= 0 and now != index:
            bar.moveTab(now, index)

    def _on_drag_event(self, receiver: QWidget, event: QEvent) -> None:
        if event.type() == QEvent.Type.DragLeave:
            self.indicator.hide()
            return

        assert isinstance(event, QDropEvent)  # also QDragEnterEvent and QDragMoveEvent
        mime = event.mimeData()

        if not mime.hasFormat(PANEL_MIME):
            event.ignore()
            return

        panel_id = bytes(mime.data(PANEL_MIME).data()).decode()
        pos = receiver.mapTo(self._host, event.position().toPoint())
        move = self.drop_target(panel_id, pos)
        is_drop = event.type() == QEvent.Type.Drop

        if is_drop or move is None:
            self.indicator.hide()
        else:
            self.indicator.setGeometry(move[1])
            self.indicator.show()
            self.indicator.raise_()

        if move is None and event.type() != QEvent.Type.DragEnter:
            event.ignore()  # not a target; an enter is still accepted so moves keep coming
            return

        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

        if is_drop and move is not None:
            self._pending = move[0]  # applied when drag_panel's QDrag.exec returns

    def _pane_at(self, pos: QPoint, dragged: str) -> tuple[QWidget, str, bool] | None:
        """The pane under ``pos``: its widget, the panel to drop beside, and whether
        ``pos`` is on a tab bar; or an empty Sidebar or Main pane (an ``AreaPane``,
        no panel). None over dividers or an unmovable panel (the Controls bar: an
        empty Controls area is never built)."""
        widget, on_tab_bar = self._host.childAt(pos), False

        while widget is not None and widget is not self._host:
            if isinstance(widget, AreaPane):
                return (widget, "", False) if widget.content is None else None

            if isinstance(widget, QTabBar) and isinstance(widget.parentWidget(), PanelTabs):
                on_tab_bar = True

            if isinstance(widget, PanelFrame):
                panel = widget.panel
                return (widget, panel.panel_id, False) if panel.movable else None

            if isinstance(widget, PanelTabs):
                ids = [widget.widget(i).panel_id for i in range(widget.count())]
                current = ids[widget.currentIndex()] if widget.currentIndex() >= 0 else dragged
                others = [i for i in ids if i != dragged]
                target = current if current != dragged else (others[0] if others else dragged)
                return widget, target, on_tab_bar

            widget = widget.parentWidget()

        return None
