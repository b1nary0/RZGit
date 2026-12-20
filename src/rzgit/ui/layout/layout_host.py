"""Builds the window's areas and panes from a layout state (spec §6.2).

``apply`` reuses panel instances by id (re-parented, so lists, scrolls and
selections survive), makes missing ones through the registry and deletes the
rest; frames and containers are rebuilt. Each area sets its surface on its
frames and panels. Panes can't be dragged to nothing: with 1 px dividers a
collapsed pane is hard to find. An empty Sidebar or Main pane keeps
``EMPTY_AREA_MIN``, so it stays a drop target; in a ``fixed`` layout, where nothing is
dropped, it's left out (a diff window's lone Diff, RZG-183).

**Collapsed panels:** in a split a collapsed panel's space goes to the pane
before it and comes back from that pane at the size it had (so Staged Files
takes its height from Unstaged Files, never from Branches), and ``state()``
reports it at that size. Changes of one moment are batched per splitter: when
panes collapse and others show at once (a swap), the freed space goes to the
ones shown, in proportion, and the rest keep theirs, so Commit Files lands
exactly where the working tree's panels were. A stand-in has no size of its
own, and ``state()`` reads a swap as swapped back.

**Fitting** (RZG-90): each vertical split in the Sidebar sizes its panes to their
rows: a pane asks for what its panel's ``fit_height`` needs (its header and one row
at least, up to the split's height), or for its ``sizeHint`` if the panel doesn't
fit to rows (Commit, a nested split). The pane holding a ``fills`` panel
(Branches), else the first, takes what is left: when the others fit beside its
header and first row, each gets what it asks and it the rest; when not, all shrink
in proportion, the filler from its header and first row.
A tab group asks for its current tab. Refits wait for the rows to settle (one
zero-time timer for every change of a moment): the rows, the current tab, a
collapse or the split's height changed. A split the user drags is ``by_hand``
until a new state is applied (Reset Layout, a preset), and isn't fitted.

**Dragging** is ``panel_drag.PanelDrag``'s; the tabs are ``panel_tabs.PanelTabs``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from types import MappingProxyType

from PySide6.QtCore import (
    QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal, Slot,
)
from PySide6.QtWidgets import (
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from rzgit.ui.layout.layout_model import (
    Anchor,
    Area,
    LayoutNode,
    LayoutState,
    Orientation,
    PanelNode,
    SplitNode,
    TabsNode,
    area_order,
    area_orientation,
)
from rzgit.ui.layout.area_pane import AREA_SURFACES, AreaPane
from rzgit.ui.layout.panel_drag import PanelDrag
from rzgit.ui.layout.panel_tabs import PanelTabs
from rzgit.ui.layout.split_sizes import fitted, lend, shares
from rzgit.ui.layout.layout_presets import default_anchor
from rzgit.ui.layout.panel_frame import PanelFrame
from rzgit.ui.panels.panel import Panel, PanelContext
from rzgit.ui.panels.panel_registry import PANEL_TYPES, panel_type
from rzgit.ui.theme.style_roles import set_surface

_KNOWN_IDS = frozenset(t.panel_id for t in PANEL_TYPES)
_ALWAYS_SHOWN = tuple(t.panel_id for t in PANEL_TYPES if t.always_shown)
_QT_ORIENTATION = MappingProxyType({
    Orientation.HORIZONTAL: Qt.Orientation.Horizontal,
    Orientation.VERTICAL: Qt.Orientation.Vertical,
})
class LayoutHost(QWidget):
    """Owns the panels and the containers that arrange them.

    ``apply`` rebuilds the containers (splitters, tabs, frames) but keeps the
    panel instances, so their lists, scroll positions and selection survive.
    It also remembers where hidden panels sat, so they come back there (§6.6),
    and hides the panes of collapsed panels (§5.1) without changing the tree.
    """

    layout_changed = Signal()  # after every apply

    def __init__(self, ctx: PanelContext, parent: QWidget | None = None, *,
                 fixed: bool = False):
        """``fixed``: show each state as given, with no panel added and none
        dragged (a commit window, spec §6.2, RZG-84)."""
        super().__init__(parent)
        self._ctx = ctx
        self._fixed = fixed
        self._panels: dict[str, Panel] = {}
        self._state = LayoutState()  # as applied; state() reads the sizes back
        # Each area's splitters and tabs, in pre-order of its tree.
        self._containers: dict[Area, list[QSplitter | QTabWidget]] = {}
        self._body: QSplitter | None = None  # the Sidebar and the Main pane
        # A collapsed panel's size in its split when it collapsed: what to save.
        self._collapsed_sizes: dict[str, int] = {}
        # Collapse changes in splits, applied together (§6.2): panel id → collapsed.
        self._collapse_queue: dict[str, bool] = {}
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(0)
        self._collapse_timer.timeout.connect(self._apply_collapses)
        # The Sidebar's vertical splitters, fitted to their panels' rows unless the user
        # dragged them (RZG-90); fits wait for a moment's changes to settle.
        self._fitted: list[QSplitter] = []
        self._by_hand: set[QSplitter] = set()
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._fit_all)
        # Panes shown in place of others by a swap, and the panes they replace.
        self._stand_ins: set[str] = set()
        self._swapped_out: set[str] = set()
        self._root: QWidget | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._drag = PanelDrag(self, ctx.theme, fixed)  # drag and drop (§6.2)
        self.setAcceptDrops(True)

    @property
    def panels(self) -> Mapping[str, Panel]:
        return MappingProxyType(self._panels)

    @property
    def hidden(self) -> Mapping[str, Anchor]:
        """Hidden panels, and where each sat."""
        return self._state.hidden

    def area_of(self, panel_id: str) -> Area | None:
        """The area ``panel_id`` is shown in; None if it isn't shown (spec §6.1)."""
        return self._state.area_of(panel_id)

    def can_hide(self, panel_id: str) -> bool:
        """Shown, not ``always_shown``, and not the last panel that could be hidden."""
        hideable = [pid for pid in self._panels if pid not in _ALWAYS_SHOWN]
        return panel_id in hideable and len(hideable) > 1

    def hide_panel(self, panel_id: str) -> None:
        """Hide a shown panel, remembering where it sat (if ``can_hide``)."""
        if self.can_hide(panel_id):
            self.apply(self.state().hide(panel_id))

    def show_panel(self, panel_id: str) -> None:
        """Show a panel where it sat when hidden, else at its default place."""
        if panel_id in self._panels or panel_id not in _KNOWN_IDS:
            return

        self.apply(self.state().show(panel_id, default_anchor(panel_id, self._panels)))

    def apply(self, state: LayoutState) -> None:
        """Show ``state``: its areas, and its hidden panels kept for later.

        A panel that is ``always_shown`` is added at its default place if
        ``state`` lacks it (§6.6).
        """
        state = state.normalized(_KNOWN_IDS)

        for panel_id in () if self._fixed else _ALWAYS_SHOWN:
            state = state.insert(panel_id, None, default_anchor(panel_id, state.panel_ids()))

        wanted = set(state.panel_ids())

        # Take every panel out of the old containers before they are deleted.
        for panel_id, panel in list(self._panels.items()):
            panel.setParent(None)

            if panel_id not in wanted:
                del self._panels[panel_id]
                panel.deleteLater()

        if self._root is not None:
            self._layout.removeWidget(self._root)
            self._root.deleteLater()

        self._state, self._containers = state, {}
        self._stand_ins, self._swapped_out = set(), set()
        self._fitted, self._by_hand = [], set()
        self._root = self._build_areas(state)
        self._layout.addWidget(self._root)
        self._fit_timer.start()
        self.layout_changed.emit()

    # ---- drag and drop (§6.2): panel_drag.py ---------------------------------

    def drag_panel(self, panel_id: str) -> None:
        """Run a drag of ``panel_id``; a drop on a target moves it once the drag ends."""
        self._drag.drag_panel(panel_id)

    def drop_target(self, panel_id: str, pos: QPoint) -> tuple[LayoutState, QRect] | None:
        """Dropping ``panel_id`` at ``pos`` (host coordinates): the new state, and the
        part of the window the panel would take. None if ``pos`` isn't a target or
        nothing changes."""
        return self._drag.drop_target(panel_id, pos)

    @property
    def drop_indicator(self) -> QWidget:
        """Where a dragged panel would go. A read for tests (spec §5.2)."""
        return self._drag.indicator

    @Slot(int, int)
    def _on_tab_moved(self, _from: int, _to: int) -> None:
        self.layout_changed.emit()

    def state(self) -> LayoutState:
        """What to save: the applied state with the splitter sizes, current tabs and
        the split between the Sidebar and the Main pane as they are now."""
        areas = {a: self._current_tree(a) for a in Area}
        sizes = self._state.sizes

        if (self._body is not None and len(now := self._body.sizes()) == 2
                and sum(now) > 0):  # a fixed layout may leave an empty area out
            first, second = now
            sizes = (first, second) if area_order(self._state.arrangement)[0] is Area.SIDEBAR \
                else (second, first)

        return dataclasses.replace(self._state, areas=areas, sizes=sizes)

    def _current_tree(self, area: Area) -> LayoutNode | None:
        """``area``'s applied tree with its splitter sizes and current tabs as they are now."""
        tree = self._state.tree(area)

        if tree is None:
            return None

        containers = iter(self._containers[area])

        def read(node: LayoutNode) -> LayoutNode:
            match node:
                case SplitNode():
                    splitter = next(containers)
                    children = tuple(read(c) for c in node.children)
                    return dataclasses.replace(
                        node, children=children, sizes=self._sizes(splitter),
                        by_hand=splitter in self._by_hand,
                    )
                case TabsNode():
                    tabs = next(containers)
                    order = [tabs.widget(i).panel_id for i in range(tabs.count())]
                    by_id = {c.panel_id: c for c in node.children}
                    # In the order the user left the tabs (§6.2).
                    children = tuple(by_id[i] for i in order) \
                        if sorted(order) == sorted(by_id) else node.children
                    return dataclasses.replace(node, children=children,
                                               current=tabs.currentIndex())

            return node

        return read(tree)

    def _sizes(self, splitter: QSplitter) -> tuple[int, ...]:
        """The splitter's sizes, with each collapsed pane at its size when it
        collapsed, as if it were shown (see ``_lend``). A swap is read as if
        swapped back: the stand-ins' space goes to the panes they replace."""
        sizes = splitter.sizes()
        frames = [(i, w) for i in range(splitter.count())
                  if isinstance(w := splitter.widget(i), PanelFrame)]
        outs = [(i, f.panel.panel_id) for i, f in frames
                if f.panel.panel_id in self._swapped_out and f.isHidden()]
        ins = [i for i, f in frames if f.panel.panel_id in self._stand_ins and not f.isHidden()]

        if outs and ins:
            freed = sum(sizes[i] for i in ins)

            for i in ins:
                sizes[i] = 0

            wants = [max(self._collapsed_sizes.get(pid, 0), 1) for _, pid in outs]

            for (i, _), share in zip(outs, shares(freed, wants)):
                sizes[i] = share

        for i in range(splitter.count()):
            frame = splitter.widget(i)

            if (isinstance(frame, PanelFrame) and frame.panel.collapsed and sizes[i] == 0
                    and (size := self._collapsed_sizes.get(frame.panel.panel_id)) is not None):
                sizes = lend(sizes, i, size) or sizes

        return tuple(sizes)

    @Slot(bool)
    def _on_collapsed(self, collapsed: bool) -> None:
        panel = self.sender()

        if not isinstance(panel, Panel):
            return

        frame = panel.parentWidget()

        if isinstance(frame, PanelFrame) and isinstance(frame.parentWidget(), QSplitter):
            self._collapse_queue[panel.panel_id] = collapsed
            self._collapse_timer.start()
            return

        for tabs in (c for area in self._containers.values() for c in area):
            if isinstance(tabs, PanelTabs) and (index := tabs.indexOf(panel)) >= 0:
                tabs.setTabVisible(index, not collapsed)
                return

    def _apply_collapses(self) -> None:
        """Apply the queued collapse changes, per splitter (§6.2)."""
        queue, self._collapse_queue = self._collapse_queue, {}
        changes: dict[QSplitter, list[tuple[Panel, bool]]] = {}

        for panel_id, collapsed in queue.items():
            panel = self._panels.get(panel_id)
            frame = panel.parentWidget() if panel is not None else None
            splitter = frame.parentWidget() if isinstance(frame, PanelFrame) else None

            # Gone, moved into tabs, or rebuilt as it is now by an apply since.
            if (panel is None or not isinstance(frame, PanelFrame)
                    or not isinstance(splitter, QSplitter) or frame.isHidden() == collapsed):
                continue

            changes.setdefault(splitter, []).append((panel, collapsed))

        for splitter, panels in changes.items():
            hiding = [p for p, c in panels if c]
            showing = [p for p, c in panels if not c]

            if not (hiding and showing and self._swap(splitter, hiding, showing)):
                for panel, collapsed in panels:
                    self._collapse_one(splitter, panel, collapsed)

        if changes:
            self._fit_timer.start()  # the panes shown now ask for their rows

    def _swap(self, splitter: QSplitter, hiding: list[Panel], showing: list[Panel]) -> bool:
        """Give the space of ``hiding`` to ``showing``, in proportion to their sizes
        when they collapsed; the other panes keep theirs. False if nothing is freed."""
        sizes = splitter.sizes()
        index = {p.panel_id: splitter.indexOf(p.parentWidget()) for p in hiding + showing}
        freed = sum(sizes[index[p.panel_id]] for p in hiding)

        if freed <= 0:
            return False

        hid, shown = {p.panel_id for p in hiding}, {p.panel_id for p in showing}
        back = bool(hid & self._stand_ins)  # the stand-ins go: swapped back

        for panel in hiding:
            pid = panel.panel_id
            # A stand-in has no size of its own: it always takes the others' space.
            self._collapsed_sizes[pid] = 0 if pid in self._stand_ins else sizes[index[pid]]
            panel.parentWidget().hide()

        for panel in showing:
            panel.parentWidget().show()

        if back:
            self._stand_ins -= hid
            self._swapped_out -= shown
        else:
            self._stand_ins |= shown
            self._swapped_out |= hid

        wants = [max(self._collapsed_sizes.get(p.panel_id, 0), 1) for p in showing]
        new = list(sizes)

        for panel in hiding:
            new[index[panel.panel_id]] = 0

        for panel, share in zip(showing, shares(freed, wants)):
            new[index[panel.panel_id]] = share

        splitter.setSizes(new)
        return True

    def _collapse_one(self, splitter: QSplitter, panel: Panel, collapsed: bool) -> None:
        """Lend one pane's space to its neighbour, or take it back."""
        self._stand_ins.discard(panel.panel_id)
        self._swapped_out.discard(panel.panel_id)
        frame = panel.parentWidget()
        index, sizes = splitter.indexOf(frame), splitter.sizes()

        if collapsed:
            if sizes[index] > 0:
                self._collapsed_sizes[panel.panel_id] = sizes[index]

            frame.hide()
            new = lend(sizes, index, 0)
        else:
            frame.show()
            size = self._collapsed_sizes.get(panel.panel_id)
            new = lend(sizes, index, size) if size else None

        if new is not None and sum(sizes) > 0:
            splitter.setSizes(new)

    # ---- fitting the Sidebar to its rows (RZG-90) -------------------------

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and watched in self._fitted:
            self._fit_timer.start()  # a new height to share out

        return super().eventFilter(watched, event)

    @Slot()
    def _on_split_dragged(self) -> None:
        splitter = self.sender()

        if isinstance(splitter, QSplitter):
            self._by_hand.add(splitter)  # its sizes are the user's from now on

    @Slot()
    def _schedule_fit(self) -> None:
        self._fit_timer.start()

    def _fit_all(self) -> None:
        for splitter in self._fitted:
            if splitter not in self._by_hand and splitter.isVisible():
                self._fit(splitter)

    def _fit(self, splitter: QSplitter) -> None:
        splitter.refresh()  # panes shown or hidden this moment have their places
        sizes = splitter.sizes()
        total = sum(sizes)
        wants: list[int | None] = []
        filler = None

        for i in range(splitter.count()):
            pane = splitter.widget(i)

            if pane is None or pane.isHidden():
                wants.append(None)
                continue

            if filler is None and _fills(pane):
                filler = i

            wants.append(_wanted_height(pane, total))

        least = 1

        if filler is not None and (pane := splitter.widget(filler)) is not None:
            least = _wanted_height(pane, 1)  # its header and its first row: it takes the rest

        new = fitted(total, wants, filler, least)

        if total > 0 and new != sizes:
            splitter.setSizes(new)

    # ---- building --------------------------------------------------------

    def _place_collapsed(self, splitter: QSplitter, sizes: list[int] | None) -> None:
        """Hide the panes of collapsed panels in a new splitter, and share out
        their ``sizes`` (changed in place) as if they had just collapsed. Shown
        panes of size 0 stand in for them (a swap: a commit is selected, §5.4)."""
        frames = [(i, w) for i in range(splitter.count())
                  if isinstance(w := splitter.widget(i), PanelFrame)]
        collapsed = [(i, f) for i, f in frames if f.panel.collapsed]

        for _, frame in collapsed:
            frame.hide()

        if sizes is None:
            return

        for i, frame in collapsed:
            self._collapsed_sizes[frame.panel.panel_id] = sizes[i]

        ins = [(i, f) for i, f in frames if not f.panel.collapsed and sizes[i] == 0]
        freed = sum(sizes[i] for i, _ in collapsed)

        if ins and freed > 0:
            for i, frame in collapsed:
                sizes[i] = 0
                self._swapped_out.add(frame.panel.panel_id)

            for (i, frame), share in zip(ins, shares(freed, [1] * len(ins))):
                sizes[i] = share
                self._stand_ins.add(frame.panel.panel_id)

            return

        for i, _ in collapsed:  # lent out from the start, as if it had collapsed
            sizes[:] = lend(sizes, i, 0) or sizes

    def _panel(self, panel_id: str, area: Area) -> Panel:
        """The panel, made if it's new, on ``area``'s surface."""
        panel = self._panels.get(panel_id)

        if panel is None:
            panel = self._panels[panel_id] = panel_type(panel_id)(self._ctx)
            panel.collapsed_changed.connect(self._on_collapsed)
            panel.fit_changed.connect(self._schedule_fit)

        set_surface(panel, AREA_SURFACES[area])  # repolished if it changed area
        return panel

    def _build_areas(self, state: LayoutState) -> QWidget:
        """Controls above a split of the Sidebar and the Main pane, in the
        arrangement's order; an empty Controls area is left out."""
        def pane(area: Area) -> AreaPane:
            tree = state.tree(area)
            self._containers[area] = []
            return AreaPane(area, self._build(tree, area) if tree is not None else None)

        outer = QSplitter(Qt.Orientation.Vertical)
        outer.setChildrenCollapsible(False)

        if state.tree(Area.CONTROLS) is not None:
            outer.addWidget(pane(Area.CONTROLS))
        else:
            self._containers[Area.CONTROLS] = []

        body = self._body = QSplitter(_QT_ORIENTATION[area_orientation(state.arrangement)])
        body.setChildrenCollapsible(False)
        order = area_order(state.arrangement)

        for area in order:
            if self._fixed and state.tree(area) is None:
                self._containers[area] = []
                continue

            body.addWidget(pane(area))

        # No sizes: an even split, so an empty area keeps its space too.
        sizes = state.sizes or (1, 1)

        if body.count() == 2:
            body.setSizes(list(sizes if order[0] is Area.SIDEBAR else sizes[::-1]))

        outer.addWidget(body)
        _fix_heights(outer)
        return outer

    def _build(self, node: LayoutNode, area: Area) -> QWidget:
        match node:
            case PanelNode():
                frame = PanelFrame(self._panel(node.panel_id, area), AREA_SURFACES[area])

                if frame.panel.movable and not self._fixed:
                    frame.header.installEventFilter(self._drag)

                return frame
            case SplitNode():
                splitter = QSplitter(_QT_ORIENTATION[node.orientation])
                splitter.setChildrenCollapsible(False)
                self._containers[area].append(splitter)

                for child in node.children:
                    splitter.addWidget(self._build(child, area))

                sizes = list(node.sizes) if node.sizes is not None else None
                self._place_collapsed(splitter, sizes)

                if sizes is not None:
                    splitter.setSizes(sizes)

                if node.orientation is Orientation.VERTICAL:
                    _fix_heights(splitter)

                    if area is Area.SIDEBAR:  # fitted to its panels' rows (RZG-90)
                        self._fitted.append(splitter)
                        splitter.installEventFilter(self)
                        splitter.splitterMoved.connect(self._on_split_dragged)

                        if node.by_hand:
                            self._by_hand.add(splitter)

                return splitter
            case TabsNode():
                tabs = PanelTabs()

                if not self._fixed:
                    tabs.tabBar().installEventFilter(self._drag)

                tabs.tabBar().tabMoved.connect(self._on_tab_moved)
                tabs.currentChanged.connect(self._schedule_fit)  # it asks for its current tab
                self._containers[area].append(tabs)

                for child in node.children:
                    panel = self._panel(child.panel_id, area)
                    tabs.add_panel(panel)

                    if panel.collapsed:
                        tabs.setTabVisible(tabs.count() - 1, False)

                tabs.setCurrentIndex(node.current)
                return tabs

        raise TypeError(f"not a layout node: {node!r}")


def _fills(pane: QWidget) -> bool:
    """A pane holding a ``fills`` panel (Branches): in a pane or one of a group's tabs."""
    if isinstance(pane, PanelFrame):
        return pane.panel.fills
    if isinstance(pane, QTabWidget):
        return any(isinstance(w := pane.widget(i), Panel) and w.fills
                   for i in range(pane.count()))

    return False


def _wanted_height(pane: QWidget, limit: int) -> int:
    """The height ``pane`` asks for in a fitted split: what its panel's rows need (the
    current tab's, in a group), with the pane's own parts; else its ``sizeHint``. Never
    below its ``minimumSizeHint``: the splitter wouldn't make it smaller, and would take
    the difference from the others' rows."""
    panel = pane.panel if isinstance(pane, PanelFrame) else (
        pane.currentWidget() if isinstance(pane, QTabWidget) else None)

    if isinstance(panel, Panel) and (rows := panel.fit_height(limit)) is not None:
        wanted = pane.height() - panel.height() + rows
    else:
        wanted = pane.sizeHint().height()

    return max(wanted, pane.minimumSizeHint().height())


def _fixed_height(widget: QWidget) -> bool:
    """A pane of a ``fixed_height`` panel, or an area holding just one (Controls)."""
    if isinstance(widget, AreaPane):
        widget = widget.content

    return isinstance(widget, PanelFrame) and widget.panel.fixed_height


def _fix_heights(splitter: QSplitter) -> None:
    """Fix the panes of ``fixed_height`` panels, and lock the dividers beside them."""
    for i in range(splitter.count()):
        frame = splitter.widget(i)

        if not _fixed_height(frame):
            continue

        frame.ensurePolished()
        frame.setFixedHeight(frame.sizeHint().height())
        splitter.setStretchFactor(i, 0)

        for h in (i, i + 1):  # handle(i) is above widget i; handle(0) is never shown
            if 0 < h < splitter.count():
                handle = splitter.handle(h)
                handle.setEnabled(False)
                handle.setCursor(Qt.CursorShape.ArrowCursor)


