"""The Panel base class and the context every panel receives (spec §5.1).

``Panel.__init__`` is a template method: it stores ``ctx``, sets the content
surface (until the layout places the panel), calls ``_setup()`` (the panel builds
its widgets and renders the current state), applies the theme, and connects
``theme_changed``. Panels never override ``__init__`` (``__init_subclass__``
raises), and declare the attributes ``_setup`` makes in the class body.

What a panel asks of the layout, which it never sees:
- ``set_header(text)``: its header or tab label; kept, so a frame built later
  shows the latest one. Normal case (SectionHeader shows it in capitals).
  ``set_count(n)`` sets it to the title and how many rows it lists.
- ``set_header_actions(actions)``: its commands for the panel as a whole, shown
  as the header's **⋯** menu in a split and the tab's menu in a tab group. The
  panel owns them and their enabled state; Sort By goes last.
- ``set_collapsed(True)``: "nothing to show now": its space goes to its
  neighbours, but it stays in the tree, checked in View → Panels, with its saved
  size. Hiding is the user's choice (§6.6) and wins over it.
- ``request_activation()``: raise its tab, only in answer to the user (the Diff
  panel when another file is selected), never on a refresh.
- ``fit_to(view, placeholder)``: in the Sidebar, size its pane to show the view's
  rows, or the placeholder while that is shown instead (RZG-90). ``fit_changed``
  tells the layout when the rows change; ``fills`` (Branches, Commit Details) takes
  the height left over. A panel that doesn't call it is sized to its ``sizeHint``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, ClassVar

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QTreeView, QWidget

from rzgit.core.column_prefs import ColumnPrefs
from rzgit.core.commit_drafts import CommitDrafts
from rzgit.core.preferences import Preferences
from rzgit.core.recent_repos import RecentRepos
from rzgit.core.repo_session import RepoSession
from rzgit.core.session_viewer import SessionViewer
from rzgit.core.selection import Selection
from rzgit.core.sort_prefs import SortPrefs
from rzgit.core.update_check import UpdateCheck
from rzgit.core.worktree_reader import WorktreeReader
from rzgit.ui.app_actions import AppActions
from rzgit.core.find_query import FindOptions
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.theme.style_roles import Surface, set_surface
from rzgit.ui.widgets.message_box import Prompts
from rzgit.ui.widgets.rows_height import one_row, rows_height
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.vscode import VSCode


@dataclass(frozen=True)
class PanelContext:
    """Everything a panel may use. Panels talk to the rest of the app only
    through this (contract rule 2)."""

    session: RepoSession
    viewer: SessionViewer  # the window's asked-for targets on the session (§4.1)
    selection: Selection
    theme: ThemeManager
    actions: AppActions
    drafts: CommitDrafts  # the Commit panel's unfinished messages
    columns: ColumnPrefs  # each panel's column choices (ColumnHeader, spec §5.2)
    sorts: SortPrefs  # each panel's sort order (SortMenu, spec §5.1)
    vscode: VSCode  # the window's VS Code service (spec §8); a commit window shares it
    worktrees: WorktreeReader  # the window's worktrees (spec §4.4); a commit window shares it
    prefs: Preferences  # the app's settings (§8.2)
    recent: RecentRepos  # opened recently (§6.3)
    saver: SaveDialog  # saving files (§8.3)
    find: FindOptions  # the find bars' toggles (§5.4)
    prompts: Prompts  # every box a controller shows (§8)
    updates: UpdateCheck | None = None  # the app's (RZG-182); app.py's only, so tests have none


class Panel(QWidget):
    """One feature area of the window. Follow the Panel contract (spec §5.2).

    ``__init__`` is final and runs, in order:

    1. ``QWidget.__init__`` and stores ``ctx``,
    2. sets the content ``surface``, until the layout sets its area's (§6.1),
    3. ``self._setup()``: the panel builds its widgets, connects its signals
       and renders the current state,
    4. ``self.apply_theme(ctx.theme.current)``,
    5. connects ``ctx.theme.theme_changed`` to ``apply_theme``.

    Subclasses set ``panel_id`` and ``title``, override ``_setup()`` and, if
    they paint anything from the theme in code, ``apply_theme()``. Widget
    attributes created in ``_setup()`` are declared in the class body.
    """

    panel_id: ClassVar[str]  # stable, saved in layouts: "history"
    title: ClassVar[str]  # "History"
    show_header: ClassVar[bool] = True  # False: the frame draws no section header
    fixed_height: ClassVar[bool] = False  # True: its pane in a vertical split can't be resized
    always_shown: ClassVar[bool] = False  # True: the layout never leaves it out (§6.6)
    movable: ClassVar[bool] = True  # False: can't be dragged, isn't a drop target (§6.2)
    fills: ClassVar[bool] = False  # True: in a split fitted to rows, its pane takes the rest

    header_changed = Signal(str)
    activate_requested = Signal()  # "bring me to the front": the layout raises my tab
    collapsed_changed = Signal(bool)  # "nothing to show now": the layout lends my space out
    header_actions_changed = Signal()  # the header menu's actions changed (spec §5.1)
    fit_changed = Signal()  # the rows of fit_to's view changed: the layout may refit (RZG-90)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        if "__init__" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} overrides Panel.__init__; build widgets in _setup()"
            )

        for name in ("panel_id", "title"):
            if not isinstance(getattr(cls, name, None), str):
                raise TypeError(f"{cls.__name__} must set the class attribute {name!r}")

    def __init__(self, ctx: PanelContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._header = self.title
        self._collapsed = False
        self._header_actions: tuple[QAction, ...] = ()
        self._fit_view: QTreeView | None = None
        self._fit_placeholder: QWidget | None = None
        set_surface(self, Surface.CONTENT)  # until the layout places it (§6.1)
        self._setup()
        self.apply_theme(ctx.theme.current)
        ctx.theme.theme_changed.connect(self.apply_theme)

    def _setup(self) -> None:
        """Build widgets, connect signals and render the current state."""

    def apply_theme(self, theme: AppTheme) -> None:
        """Re-apply anything painted from the theme in code. Default: nothing."""

    # ---- header ----------------------------------------------------------

    @property
    def header(self) -> str:
        """The header text the layout shows: ``title`` unless the panel set one."""
        return self._header

    def set_header(self, text: str) -> None:
        """Change the header text, e.g. "Modified files (19)". Emits on change."""
        if text == self._header:
            return

        self._header = text
        self.header_changed.emit(text)

    def set_count(self, n: int) -> None:
        """The header as the title and how many rows the panel lists: "Stashes (1,234)";
        the title alone for none."""
        self.set_header(f"{self.title} ({n:,})" if n else self.title)

    def request_activation(self) -> None:
        """Ask the layout to show this panel: in tabs, its tab becomes current.

        Only in answer to something the user did, never on a refresh (§5.1).
        """
        self.activate_requested.emit()

    # ---- collapsing ------------------------------------------------------

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        """Ask the layout to give this panel's space to its neighbours for now
        (True), or to take it back. The panel stays in the layout (§5.1)."""
        if collapsed == self._collapsed:
            return

        self._collapsed = collapsed
        self.collapsed_changed.emit(collapsed)

    # ---- fitting the rows (RZG-90) -------------------------------------------

    def fit_to(self, view: QTreeView | None, placeholder: QWidget | None = None) -> None:
        """Ask for the height that shows ``view``'s rows, or ``placeholder`` while it
        is shown instead; ``fit_changed`` fires when the rows change. Call it again
        for a view made later (None: none yet, only the placeholder)."""
        self._fit_view, self._fit_placeholder = view, placeholder

        if view is not None:
            model = view.model()

            for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset,
                           model.layoutChanged, view.expanded, view.collapsed):
                signal.connect(self.fit_changed)

        self.fit_changed.emit()

    def fit_height(self, limit: int) -> int | None:
        """The height that shows every row of ``fit_to``'s view (at least one), or its
        placeholder; rows are counted up to ``limit``. None if it isn't fitted."""
        view, placeholder = self._fit_view, self._fit_placeholder

        if view is not None and not view.isHidden():  # all but the viewport stays as it is
            empty = one_row(view, self.ctx.theme.current.metrics)
            bar = view.horizontalScrollBar()
            # Shown, with nothing to scroll: Qt is about to hide it, and it needs no room.
            stale = bar.height() if bar.isVisible() and bar.maximum() == bar.minimum() else 0
            chrome = self.height() - view.viewport().height() - stale
            return chrome + rows_height(view, limit, empty)

        if placeholder is not None and not placeholder.isHidden():
            width = placeholder.width()
            need = placeholder.heightForWidth(width) if placeholder.hasHeightForWidth() else -1
            need = need if need > 0 else placeholder.sizeHint().height()
            return self.height() - placeholder.height() + need

        return None

    # ---- the header menu (spec §5.1) ----------------------------------------

    @property
    def header_actions(self) -> tuple[QAction, ...]:
        """The panel's commands for the panel as a whole, shown by the layout
        in its header menu (a split) or its tab's menu (tabs)."""
        return self._header_actions

    def set_header_actions(self, actions: Iterable[QAction]) -> None:
        """Replace the header menu's actions. Emits on change."""
        actions = tuple(actions)

        if actions == self._header_actions:
            return

        self._header_actions = actions
        self.header_actions_changed.emit()
