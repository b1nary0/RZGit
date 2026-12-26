"""The diff of the selected file, unified or side by side, its changes or the
whole file (spec §5.4).

A whole added or deleted file shows unified even with Side by Side on
(``FileDiff.whole_file``): one half would be empty. For a worktree or index diff, hunk
headers link Stage or Unstage Hunk and changed lines have line buttons; the menu
adds the selected lines (the line selection, else the lines the text selection
touches, else the clicked line), Discard for a tracked file's unstaged diff,
Copy and Save as Patch, Open with VS Code at ``new_line_at`` (the shown diff's
new side) and Go to Definition (also F12). A staged rename or unreadable text
disables staging and patches, saying why.

**Keeping the place:** a new diff of the same file keeps the scroll position and
the selections; another file starts at the top and raises the tab (a refresh
never does). A new context count keeps the hunk at the top at the same height
(found by its index: the hunks are the same at any count). Show Whole File's
toggle keeps the selected lines, else the top line. The session's latest diff is
shown at once only when it was read as the panel wants it now (same file,
``whole`` and ``context``); otherwise "Loading…" after 150 ms.

**Find** is ``diff_find.DiffFind``'s; another file closes the bar unless Keep is on.
A double-clicked word's other occurrences are ``diff_occurrences.DiffOccurrences``'
(RZG-184).

**Open in New Window** (the bar's last button and the menu's last entry, RZG-183) shows
the file's diff alone in a diff window (``actions.open_diff_window``); a diff window
hides it.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from types import MappingProxyType

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from rzgit.core.diff_patch import Line, all_lines, can_patch, copy_patch, hunk_lines
from rzgit.core.diff_request import DIFF_MAX_BYTES, DIFF_MAX_LINES, GIT_CONTEXT
from rzgit.core.preferences import Setting, declare
from rzgit.core.selection import FileSelection, FileSource
from rzgit.git.git_models import FileDiff, LineKind, short_sha
from rzgit.ui.panels.diff_rows import (
    FOLD_KEEP,
    FOLD_MIN_LINES,
    BuiltRows,
    DiffRow,
    FoldKey,
    RowKind,
    Stretch,
    TextPos,
    build_rows,
    difference_from,
    difference_starts,
    fold_built,
    new_line_at,
    symbol_line_at,
)
from rzgit.ui.panels.diff_view import TAB_WIDTH, DiffView, Numbers, Place
from rzgit.ui.panels.syntax_colours import lexer_for
from rzgit.ui.panels.diff_find import DiffFind
from rzgit.ui.panels.diff_occurrences import DiffOccurrences
from rzgit.ui.widgets.find_bar import FindBar
from rzgit.ui.widgets.flat_button import set_flat
from rzgit.ui.panels.panel import Panel
from rzgit.ui.theme.app_theme import AppTheme, ThemeMetrics
from rzgit.ui.theme.style_roles import Role, set_role
from rzgit.ui.widgets.context_menu import show_menu
from rzgit.ui.widgets.plain_text import plain_label, plain_tip

if TYPE_CHECKING:  # Pygments is imported when a file's lexer is first looked for
    from pygments.lexer import Lexer

LOADING_DELAY_MS = 150  # a diff that takes longer shows "Loading…"

NOTHING_SELECTED = "Select a file to see its diff."
NO_CHANGES = "No changes to show."
BINARY = "Binary file: there's no text diff to show."
UNREADABLE = "Couldn't read this diff."
# Reading stopped at the size limit, so the lines weren't all counted (RZG-125).
OVER_SIZE = f"Large diff (over {DIFF_MAX_BYTES / 1_000_000:g} MB)."
LOADING = "Loading…"
COPY_PATCH_KEYS = "Ctrl+Shift+C"  # Copy Selected Lines as Patch
_SOURCES = MappingProxyType({FileSource.WORKTREE: "Unstaged", FileSource.INDEX: "Staged"})

# The Diff page of the Settings window (spec §8.2).
FOLD_MIN = declare(Setting(
    "diff/fold_min_lines", FOLD_MIN_LINES, "Fold unchanged stretches with more lines than",
    page="Diff", minimum=4, maximum=10_000,
    help="In the whole file, a longer run of unchanged lines can be folded."))
FOLD_KEPT = declare(Setting(
    "diff/fold_keep_lines", FOLD_KEEP, "Lines kept next to a change", page="Diff",
    minimum=0, maximum=100,
    help="The unchanged lines still shown on each side of a change when a stretch is folded."))
FOLD_ON_OPEN = declare(Setting(
    "diff/fold_on_open", default=False,
    label="Fold unchanged stretches when a whole file opens", page="Diff"))
TAB_SPACES = declare(Setting(
    "diff/tab_width", TAB_WIDTH, "Tab width", page="Diff", minimum=1, maximum=16,
    help="How many spaces wide a tab is."))
LARGE_DIFF = declare(Setting(
    "diff/max_lines", DIFF_MAX_LINES, "Ask before showing a diff with more lines than",
    page="Diff", minimum=10, maximum=10_000_000,
    help='A longer diff shows "Large diff" with Show Anyway.'))
CONTEXT_LINES = declare(Setting(
    "diff/context_lines", GIT_CONTEXT, "Context lines above and below a change", page="Diff",
    minimum=GIT_CONTEXT, maximum=1000,
    help="The unchanged lines shown around each hunk's changes, unless the whole file is shown."))
CONTEXT_TIP = "Unchanged lines shown above and below each change (also in Settings → Diff)"
CONTEXT_OFF_TIP = "Show Whole File shows every line"
CONTEXT_GAP = 8  # px before the Context label
# The Hunk Headers mode is for hunks with no lines skipped before them (RZG-98).
HEADERS_TIP = "Hunk headers where no lines are skipped: the whole file, or context shared by two hunks"
SYNTAX = declare(Setting(
    "diff/syntax_colours", default=True, label="Colour code by its language", page="Diff",
    help="Keywords, strings, comments, numbers, names and operators each in their own "
         "colour, the language found from the file's name."))
_FOLD_KEYS = (FOLD_MIN.key, FOLD_KEPT.key, FOLD_ON_OPEN.key)


class DiffPanel(Panel):
    panel_id = "diff"
    title = "Diff"

    _path: QLabel
    _hint: QLabel  # why a side-by-side diff shows unified
    _stack: QStackedWidget
    _message: QLabel
    _show_anyway: QPushButton
    _changes_only: QPushButton  # a whole file too large: back to the changes
    _headers: QToolButton  # the whole-file view's hunk headers
    _context: QSpinBox  # the Context lines setting (RZG-104)
    _context_label: QLabel
    _context_row: QWidget  # the label and the box
    _message_page: QWidget
    # The views are built when first needed: with no file selected (every
    # start) they'd only cost time. The side-by-side pair is _split's.
    _unified: DiffView | None
    _split: QSplitter | None
    _left: DiffView | None
    _right: DiffView | None
    _loading: QTimer
    find_bar: FindBar

    def _setup(self) -> None:
        self._file: FileSelection | None = None  # selected: shown, or on its way
        self._lexer: tuple[str, Lexer | None] | None = None  # the last path's lexer (RZG-108)
        self._shown: FileSelection | None = None  # whose diff is on screen
        self._diff: FileDiff | None = None
        self._whole = False  # the shown diff is of the whole file
        self._folded: set[FoldKey] = set()  # the whole file's folded stretches
        self._stretches: tuple[Stretch, ...] = ()  # the shown rows' foldable stretches
        # The shown diff (by identity), the headers and fold settings, and its rows
        # before folding unified (False) and side by side (True) (RZG-163): a fold only
        # folds, and a toggle back builds nothing.
        self._built: tuple[FileDiff, tuple[object, ...], dict[bool, BuiltRows]] | None = None
        # What each view's document shows: its rows' build and folds. A view showing
        # them already isn't given them again (a toggle back costs nothing).
        self._view_shows: dict[int, tuple[BuiltRows, frozenset[FoldKey]]] = {}
        self._fold_new = True  # the next render sets the folds as a diff opens
        self._place: list[Place] | None = None  # to go back to once the toggled diff is in
        self._by_hunk = False  # ... by its top hunk (a new context count), not its top line
        self._unified = self._split = self._left = self._right = None
        # The differences' first rows (RZG-106), for these rows (by identity).
        self._differences: tuple[tuple[DiffRow, ...], tuple[int, ...]] = ((), ())
        self._caret_view: DiffView | None = None  # the view whose caret moved last
        # Previous and Next Difference's enabled state, set once the views settle:
        # their caret and scroll signals come while their rows are being replaced.
        self._steps = QTimer(self)
        self._steps.setSingleShot(True)
        self._steps.setInterval(0)
        self._steps.timeout.connect(self._update_differences)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(self._build_bar())
        self._stack = QStackedWidget()
        self._message_page = self._build_message()
        self._stack.addWidget(self._message_page)
        layout.addWidget(self._stack, 1)
        self.find_bar = FindBar(self.ctx.find, self.ctx.theme.current)
        self.find_bar.hide()
        self.diff_find = DiffFind(self.find_bar, lambda: self.shown_views, self._built_views,
                                  self._unfold)
        self.diff_occurrences = DiffOccurrences(lambda: self.shown_views, self._built_views)
        layout.addWidget(self.find_bar)
        context = Qt.ShortcutContext.WidgetWithChildrenShortcut

        for keys, slot in ((QKeySequence.StandardKey.Find, self.open_find),
                           (QKeySequence("F3"), lambda: self.find_step(1)),
                           (QKeySequence("Shift+F3"), lambda: self.find_step(-1)),
                           (QKeySequence(COPY_PATCH_KEYS), self._copy_selected_patch),
                           (QKeySequence("F12"), self.go_to_definition)):  # RZG-75
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(context)
            shortcut.activated.connect(slot)

        self._loading = QTimer(self)
        self._loading.setSingleShot(True)
        self._loading.setInterval(LOADING_DELAY_MS)
        self._loading.timeout.connect(lambda: self._show_message(LOADING))

        ctx = self.ctx
        ctx.selection.file_changed.connect(self._on_file)
        ctx.viewer.diff_changed.connect(self._on_diff)
        # Hidden (deleted): no diff is read for it; a new panel asks again (RZG-160).
        self.destroyed.connect(ctx.viewer.clear_diff)
        ctx.actions.side_by_side_diff.toggled.connect(lambda _on: self._render())
        ctx.actions.whole_file_diff.toggled.connect(self._on_whole_toggled)

        for action in ctx.actions.hunk_headers.values():
            action.toggled.connect(self._on_hunk_headers_toggled)

        ctx.actions.next_difference.triggered.connect(self.next_difference)
        ctx.actions.previous_difference.triggered.connect(self.previous_difference)
        self.destroyed.connect(ctx.actions.clear_differences)

        ctx.prefs.changed.connect(self._on_pref_changed)

        self._file = file = ctx.selection.file

        if file is None:
            self._show_message(NOTHING_SELECTED)
        elif self.has_diff_for(file):
            self._show(file, ctx.viewer.diff)
        else:
            self._request(file)
            self._show_message("")
            self._loading.start()

    def _build_context_box(self) -> QWidget:
        """"Context" and a box for the Context lines setting itself (RZG-104): a value
        set here is the one in Settings and in every Diff panel, read again once it
        settles (typed: on Enter or leaving the box; the arrows: at once)."""
        box = self._context = QSpinBox()
        low, high = CONTEXT_LINES.minimum, CONTEXT_LINES.maximum
        assert low is not None and high is not None  # the setting is declared with its range
        box.setRange(low, high)
        box.setStepType(QSpinBox.StepType.AdaptiveDecimalStepType)  # as the Settings editor
        box.setGroupSeparatorShown(True)
        box.setKeyboardTracking(False)
        box.setValue(self.ctx.prefs.value(CONTEXT_LINES))
        box.valueChanged.connect(self._on_context_set)
        label = self._context_label = QLabel("Context")
        label.setBuddy(box)
        holder = self._context_row = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(CONTEXT_GAP, 0, 0, 0)  # apart from Hunk Headers before it
        row.addWidget(label)
        row.addWidget(box)
        self._set_context_enabled(not self.ctx.actions.whole_file_diff.isChecked())
        return holder

    def _set_context_enabled(self, enabled: bool) -> None:
        """The label and the box, greyed together; both say why."""
        self._context_row.setEnabled(enabled)
        why = CONTEXT_TIP if enabled else CONTEXT_OFF_TIP
        self._context.setToolTip(plain_tip(why))
        self._context_label.setToolTip(plain_tip(why))

    def _build_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setContentsMargins(*self.ctx.theme.current.metrics.bar_margins)
        self._path = plain_label()  # a file name can be anything (spec §8)
        self._path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bar.addWidget(self._path, 1)
        self._hint = QLabel()
        set_role(self._hint, Role.HINT)
        self._hint.hide()
        bar.addWidget(self._hint)
        actions = self.ctx.actions

        for action in (actions.previous_difference, actions.next_difference):  # RZG-106
            step = QToolButton()
            set_flat(step, self.ctx.theme.current.metrics)
            step.setDefaultAction(action)  # its icon, or its arrow without an icon theme
            bar.addWidget(step)

        self._headers = _tool_button(self.ctx.theme.current.metrics)
        self._headers.setIcon(QIcon.fromTheme("view-list-text"))
        self._headers.setText("Hunk Headers")
        self._headers.setToolTip(plain_tip(HEADERS_TIP))
        menu = QMenu(self._headers)
        menu.addActions(list(actions.hunk_headers.values()))
        self._headers.setMenu(menu)
        self._headers.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        bar.addWidget(self._headers)
        bar.addWidget(self._build_context_box())

        for action in (actions.whole_file_diff, actions.side_by_side_diff):
            toggle = _tool_button(self.ctx.theme.current.metrics)
            toggle.setDefaultAction(action)
            bar.addWidget(toggle)

        # The diff alone in a window (RZG-183); hidden with its action in a diff window.
        self._open_window = _tool_button(self.ctx.theme.current.metrics)
        self._open_window.setParent(self)  # before it is shown, or it flashes as a window
        self._open_window.setDefaultAction(actions.open_diff_window)
        bar.addWidget(self._open_window)
        # A tool button follows its action's enabled state, not whether it's shown.
        actions.open_diff_window.changed.connect(self._sync_open_window)
        self._sync_open_window()
        return bar

    def _sync_open_window(self) -> None:
        self._open_window.setVisible(self.ctx.actions.open_diff_window.isVisible())

    def _build_message(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.addStretch(1)
        self._message = plain_label()
        self._message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._message.setWordWrap(True)
        set_role(self._message, Role.PLACEHOLDER)
        box.addWidget(self._message)
        self._changes_only = QPushButton("Show Changes Only")
        self._changes_only.clicked.connect(
            lambda: self.ctx.actions.whole_file_diff.setChecked(False))
        self._changes_only.hide()
        box.addWidget(self._changes_only, 0, Qt.AlignmentFlag.AlignHCenter)
        self._show_anyway = QPushButton("Show Anyway")
        self._show_anyway.clicked.connect(self._load_full)
        box.addWidget(self._show_anyway, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(1)
        return page

    def _unified_view(self) -> DiffView:
        if self._unified is None:
            self._unified = self._add_view(DiffView(Numbers.BOTH))
            self._unified.set_overview_sources((self._unified,))

        return self._unified

    def _split_views(self) -> tuple[DiffView, DiffView]:
        if self._left is None or self._right is None:
            split = QSplitter(Qt.Orientation.Horizontal)
            split.setChildrenCollapsible(False)
            left, right = DiffView(Numbers.OLD), DiffView(Numbers.NEW)
            # The rows line up, so the sides scroll together; the right one's bar serves both.
            left.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

            for side in (left, right):
                split.addWidget(side)
                side.set_theme(self.ctx.theme.current)
                self._connect(side)

            for get in (DiffView.verticalScrollBar, DiffView.horizontalScrollBar):
                _sync(get(left), get(right))

            right.set_overview_sources((left, right))  # one bar, beside the shared scroll bar

            split.setStretchFactor(0, 1)
            split.setStretchFactor(1, 1)
            self._stack.addWidget(split)
            self._split, self._left, self._right = split, left, right

        return self._left, self._right

    def _add_view(self, view: DiffView) -> DiffView:
        view.set_theme(self.ctx.theme.current)
        self._connect(view)
        self._stack.addWidget(view)
        return view

    def _connect(self, view: DiffView) -> None:
        view.set_tab_width(self.ctx.prefs.value(TAB_SPACES))
        view.hunk_clicked.connect(self._on_hunk_link)
        view.selectionChanged.connect(self.diff_find.sync_current)
        self.diff_occurrences.connect(view)
        view.lines_clicked.connect(self._apply)
        view.fold_clicked.connect(self._toggle_fold)
        view.customContextMenuRequested.connect(
            lambda pos, view=view: show_menu(self.menu_for(view, pos), view.viewport(), pos))
        view.cursorPositionChanged.connect(lambda view=view: self._on_caret_moved(view))
        view.verticalScrollBar().valueChanged.connect(lambda _row: self._steps.start())
        view.installEventFilter(self)  # its size: whether the caret is on screen

    # ---- reads (spec §5.2: for tests, screenshots and scripting) ----------

    @property
    def context_box(self) -> QSpinBox:
        """The bar's Context box: the Context lines setting."""
        return self._context

    @property
    def message(self) -> str:
        """The message shown in place of a diff; "" while a diff shows."""
        return self._message.text() if self._stack.currentWidget() is self._message_page else ""

    @property
    def shown_views(self) -> tuple[DiffView, ...]:
        """The views on screen: the unified one, the two side by side, or none."""
        page = self._stack.currentWidget()

        if self._unified is not None and page is self._unified:
            return (self._unified,)
        if page is self._split and self._left is not None and self._right is not None:
            return (self._left, self._right)

        return ()

    @property
    def unified_view(self) -> DiffView | None:
        """The unified view, once built (when a diff first shows)."""
        return self._unified

    @property
    def side_views(self) -> tuple[DiffView, DiffView] | None:
        """The side-by-side views (old, new), once built (when first shown)."""
        return None if self._left is None or self._right is None else (self._left, self._right)

    @property
    def hint(self) -> str:
        """The bar's hint: why a diff shows unified (a whole file added or deleted); "" for none."""
        return "" if self._hint.isHidden() else self._hint.text()

    @property
    def path_label(self) -> QLabel:
        """The bar's label with the shown file's path."""
        return self._path

    @property
    def headers_button(self) -> QToolButton:
        """The bar's button whose menu picks the views' column headers."""
        return self._headers

    @property
    def changes_only_button(self) -> QPushButton:
        """Show Changes Only, under a whole-file message."""
        return self._changes_only

    @property
    def show_anyway_button(self) -> QPushButton:
        """Show Anyway, under the message for a diff over the size limit."""
        return self._show_anyway

    # ---- behaviour -------------------------------------------------------

    def apply_theme(self, theme: AppTheme) -> None:
        for view in (self._unified, self._left, self._right):
            if view is not None:
                view.set_theme(theme)

    def _on_file(self, file: FileSelection | None) -> None:
        old, self._file = self._file, file
        viewer = self.ctx.viewer
        self._place = None

        if file is None:
            if not self.find_bar.keep.isChecked():
                self.find_bar.close_bar()

            viewer.request_diff(None)
            self._loading.stop()
            self._shown = None
            self._path.setText("")
            self._show_message(NOTHING_SELECTED)
            return

        self._request(file)

        if old is None or old.path != file.path:
            self.request_activation()  # the user picked another file

        if file != old and self.find_bar.isVisible():
            if self.find_bar.keep.isChecked():  # the search goes on in the new file
                self.diff_find.jump_next()
            else:  # a search never spills into another file
                self.find_bar.close_bar()

        if self.has_diff_for(file):  # already read: an equal result won't be sent again
            self._show(file, viewer.diff)
        else:
            self._loading.start()

    def _on_diff(self, file: FileSelection | None, diff: FileDiff | None) -> None:
        if file is not None and file == self._file and self.has_diff_for(file):
            self._show(file, diff)

    def has_diff_for(self, file: FileSelection) -> bool:
        """The viewer's latest diff is ``file``'s, read the way the panel wants it."""
        viewer = self.ctx.viewer
        whole = self.ctx.actions.whole_file_diff.isChecked()
        context = None if whole else self.ctx.prefs.value(CONTEXT_LINES)
        return (viewer.diff_file == file and viewer.diff_whole == whole
                and viewer.diff_context == context)

    def _request(self, file: FileSelection, full: bool = False) -> None:
        whole = self.ctx.actions.whole_file_diff.isChecked()
        self.ctx.viewer.request_diff(file, full=full, whole=whole,
                                      max_lines=self.ctx.prefs.value(LARGE_DIFF),
                                      context=self.ctx.prefs.value(CONTEXT_LINES))

    def _on_pref_changed(self, key: str, value: object) -> None:
        if key == TAB_SPACES.key:
            for view in (self._unified, self._left, self._right):
                if view is not None:
                    view.set_tab_width(value)
        elif key in _FOLD_KEYS:
            self._fold_new = True  # the stretches may be others: start their folds again
            self._rerender()
        elif key == LARGE_DIFF.key and self._file is not None:
            self._request(self._file)  # the diff on screen stays until the new one is in
        elif key == SYNTAX.key:
            lexer = self._syntax_lexer()

            for view in (self._unified, self._left, self._right):
                if view is not None:
                    view.set_syntax(lexer)
        elif key == CONTEXT_LINES.key:
            self._show_context(self.ctx.prefs.value(CONTEXT_LINES))  # typed, and in range

    def _show_context(self, lines: int) -> None:
        """The Context lines setting changed, here or elsewhere: the box shows it, and the
        diff on screen is read again with it (not the whole file, which has no context)."""
        blocked = self._context.blockSignals(True)
        self._context.setValue(lines)
        self._context.blockSignals(blocked)

        if self._file is not None and not self.ctx.actions.whole_file_diff.isChecked():
            self._keep_place(by_hunk=True)  # the change stays put, its context grows around it
            self._request(self._file)

    def _on_context_set(self, lines: int) -> None:
        self.ctx.prefs.set(CONTEXT_LINES, lines)  # every Diff panel, this one too, follows

    def _load_full(self) -> None:
        if self._file is not None:
            self._request(self._file, full=True)
            self._loading.start()

    def _on_hunk_headers_toggled(self, on: bool) -> None:
        if on:  # an exclusive group: the action turned off emits too, so render once
            self._rerender()

    def _on_whole_toggled(self, on: bool) -> None:
        self._set_context_enabled(not on)

        if self._file is None:
            return

        self._keep_place()
        self._request(self._file)

        if self.has_diff_for(self._file):
            self._show(self._file, self.ctx.viewer.diff)
        else:
            self._loading.start()

    def _keep_place(self, by_hunk: bool = False) -> None:
        """Find the same lines in the diff asked for next, once it's in; with
        ``by_hunk``, keep the top hunk's header where it is (spec §5.4)."""
        shown = self.shown_views if self._shown == self._file else ()
        self._place = [view.place() for view in shown] or None
        self._by_hunk = by_hunk

    def _show(self, file: FileSelection, diff: FileDiff | None) -> None:
        self._loading.stop()
        keep_scroll = file == self._shown
        whole = self.ctx.viewer.diff_whole

        # By identity: the session sends a diff only when it differs (RZG-163).
        if file != self._shown or diff is not self._diff or whole != self._whole:
            self._folded.clear()  # a new diff: its stretches are new
            self._fold_new = True

        self._shown, self._diff, self._whole = file, diff, whole
        self._path.setText(_describe(file, diff))

        if diff is None:
            self._show_message(UNREADABLE)
        elif diff.binary:
            self._show_message(BINARY)
        elif diff.too_large:
            large = (OVER_SIZE if diff.line_count is None
                     else f"Large diff ({diff.line_count:,} lines).")
            self._show_message(large, show_anyway=True, changes_only=whole)
        elif not diff.hunks:
            self._show_message(NO_CHANGES)
        else:
            self._render(keep_scroll)
            place, self._place = self._place, None

            if place is not None:
                views = self.shown_views

                if len(views) == len(place):
                    for view, at in zip(views, place):
                        view.go_to(at, by_hunk=self._by_hunk)

    def _rerender(self) -> None:
        """Show the same diff with other rows (headers, folds), staying where it was."""
        views = self.shown_views
        place = [view.place() for view in views]
        self._render(keep_scroll=True)

        if self.shown_views == views:
            for view, at in zip(views, place):
                view.go_to(at, show_selection=False)

    def _render(self, keep_scroll: bool = False) -> None:
        """Show ``_diff``'s rows in the chosen view (a new view starts at the top)."""
        diff = self._diff

        if diff is None or not diff.hunks or self._shown != self._file:  # another is on its way
            return

        verb, why = self._patching()
        link = f"{verb} Hunk" if verb and not why else ""
        side_by_side = self.ctx.actions.side_by_side_diff.isChecked()
        added = diff.whole_file if side_by_side else None
        self._hint.setText(f"Unified: whole file {added}" if added else "")
        self._hint.setVisible(bool(added))
        built = self._build(diff, side_by_side and not added)
        self._stretches = built.stretches

        if self._fold_new:
            self._fold_new = False
            on = self.ctx.prefs.value(FOLD_ON_OPEN)
            self._folded = {s.key for s in self._stretches} if on else set()

        shows = (built, frozenset(self._folded))
        sides, marks, partners = fold_built(built, self._folded) if self._shows_new(shows) \
            else ((), {}, ())

        if len(built.sides) == 2:
            views: tuple[DiffView, ...] = self._split_views()
            assert self._split is not None  # made with the side views
            page: QWidget = self._split
        else:
            views = (self._unified_view(),)
            page = views[0]

        buttons = verb if link and verb else ""

        lexer = self._syntax_lexer()

        for n, view in enumerate(views):
            view.set_line_buttons(buttons)
            view.set_syntax(lexer)

            if self._view_shows.get(id(view)) != shows:
                view.set_rows(sides[n], keep_scroll, partners=partners[n], fold_marks=marks)
                self._view_shows[id(view)] = shows
            elif not keep_scroll:
                view.go_to_top()  # as new rows would: the same document, from the top

            view.set_hunk_link(link, why or "")

        self._stack.setCurrentWidget(page)
        self._steps.start()
        self.diff_find.rows_changed()
        self.diff_occurrences.rows_changed()

    def _syntax_lexer(self) -> Lexer | None:
        """The shown file's lexer, while Colour code by its language is on; None for
        plain text."""
        if self._shown is None or not self.ctx.prefs.value(SYNTAX):
            return None

        path = self._shown.path

        if self._lexer is None or self._lexer[0] != path:
            self._lexer = (path, lexer_for(path))

        return self._lexer[1]

    def _build(self, diff: FileDiff, side_by_side: bool) -> BuiltRows:
        """``diff``'s rows before folding, shown this way: built again only when the
        diff or the way changes. A new diff clears the views it leaves behind, so at
        most the shown diff's documents are kept (decided 2026-12-12)."""
        prefs = self.ctx.prefs
        headers = self.ctx.actions.hunk_headers_mode()
        fold_min, fold_kept = prefs.value(FOLD_MIN), prefs.value(FOLD_KEPT)
        settings = (self._whole, headers, fold_min, fold_kept)

        if self._built is None or self._built[0] is not diff:
            self._clear_views(keep=self._ways_views(side_by_side))

        if self._built is None or self._built[0] is not diff or self._built[1] != settings:
            self._built = (diff, settings, {})

        ways = self._built[2]

        if side_by_side not in ways:
            ways[side_by_side] = build_rows(diff, side_by_side=side_by_side, whole=self._whole,
                                            headers=headers, fold_min=fold_min,
                                            fold_kept=fold_kept)

        return ways[side_by_side]

    def _ways_views(self, side_by_side: bool) -> tuple[DiffView | None, ...]:
        """The views that show a diff this way (None: not made yet)."""
        return (self._left, self._right) if side_by_side else (self._unified,)

    def _shows_new(self, shows: tuple[BuiltRows, frozenset[FoldKey]]) -> bool:
        """Some view of the current way doesn't show ``shows`` yet: the rows must be folded."""
        return any(view is None or self._view_shows.get(id(view)) != shows
                   for view in self._ways_views(len(shows[0].sides) == 2))

    def _clear_views(self, keep: tuple[DiffView | None, ...]) -> None:
        """Empty the documents of the views other than ``keep``: the diff they showed
        is gone. ``keep`` get the new rows, staying where they were scrolled to."""
        for view in (self._unified, self._left, self._right):
            if (view is not None and view not in keep
                    and self._view_shows.pop(id(view), None) is not None):
                view.set_rows(())

    # ---- folding the whole file (spec §5.4) ----------------------------------

    def _toggle_fold(self, key: FoldKey) -> None:
        self._folded ^= {key}
        self._rerender()

    def fold_all(self) -> None:
        self._folded = {s.key for s in self._stretches}
        self._rerender()

    def unfold_all(self) -> None:
        self._folded = set()
        self._rerender()

    # ---- hunks and lines (spec §5.4) ---------------------------------------

    def _patching(self) -> tuple[str | None, str | None]:
        """("Stage" or "Unstage", or None for a commit's diff), and why the
        shown diff's hunks and lines can't be, or None if they can."""
        file, diff = self._shown, self._diff

        if file is None or diff is None or file.source is FileSource.COMMIT:
            return None, None

        verb = "Stage" if file.source is FileSource.WORKTREE else "Unstage"
        return verb, can_patch(diff)

    def _can_discard(self) -> bool:
        """Lines of the shown diff can be discarded: a tracked file's unstaged diff."""
        file = self._shown

        if file is None or file.source is not FileSource.WORKTREE:
            return False

        return not any(f.path == file.path and f.is_untracked for f in self.ctx.session.status)

    def _apply(self, lines: frozenset[Line]) -> None:
        diff, file = self._diff, self._shown

        if diff is None or file is None or not lines:
            return

        if file.source is FileSource.WORKTREE:
            self.ctx.session.stage_lines(diff, lines)
        else:
            self.ctx.session.unstage_lines(diff, lines)

    def _discard(self, lines: frozenset[Line]) -> None:
        if self._diff is not None:
            self.ctx.actions.request_discard_lines(self._diff, lines)

    def _on_hunk_link(self, hunk: int) -> None:
        if self._diff is not None:
            self._apply(hunk_lines(self._diff, hunk))

    def menu_for(self, view: DiffView, pos: QPoint) -> QMenu:
        """The right-click menu at ``pos`` (viewport coordinates) of ``view``."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        verb, why = self._patching()
        diff = self._diff
        hunk_set: frozenset[Line] = frozenset()
        chosen: frozenset[Line] = frozenset()

        if diff is not None:
            row = view.row_at(pos)
            hunk = row.hunk if row is not None else None
            hunk_set = hunk_lines(diff, hunk) if hunk is not None else frozenset()
            chosen = view.selected_lines()

            if (not chosen and row is not None and row.line is not None and row.hunk is not None
                    and diff.hunks[row.hunk].lines[row.line].kind is not LineKind.CONTEXT):
                chosen = frozenset({(row.hunk, row.line)})

        if verb is not None and diff is not None:
            entries = [(f"{verb} Hunk", hunk_set, self._apply),
                       (f"{verb} Selected Lines", chosen, self._apply)]

            if self._can_discard():
                entries += [("Discard Hunk…", hunk_set, self._discard),
                            ("Discard Selected Lines…", chosen, self._discard)]

            for text, lines, run in entries:
                action = menu.addAction(text)
                action.setEnabled(bool(lines) and why is None)

                if why:
                    action.setToolTip(plain_tip(why))

                action.triggered.connect(lambda _=False, run=run, lines=lines: run(lines))

            if why:
                note = menu.addAction(why)
                note.setEnabled(False)

            menu.addSeparator()

        if self._whole:
            fold_all = menu.addAction("Fold All Unchanged")
            fold_all.setEnabled(any(s.key not in self._folded for s in self._stretches))
            fold_all.triggered.connect(self.fold_all)
            unfold_all = menu.addAction("Unfold All")
            unfold_all.setEnabled(bool(self._folded))
            unfold_all.triggered.connect(self.unfold_all)
            menu.addSeparator()

        copy = menu.addAction("Copy")
        copy.setEnabled(bool(view.selection) or view.text_range() is not None)
        copy.triggered.connect(view.copy)

        if diff is not None:  # Copy and Save as Patch (RZG-76, spec §5.4)
            reason = can_patch(diff)
            scopes = (("Hunk", hunk_set), ("Selected Lines", chosen), ("File", all_lines(diff)))

            for title, run, suffix, with_keys in (("Copy as Patch", self.copy_patch, "", True),
                                             ("Save as Patch", self._save_patch, "…", False)):
                submenu = menu.addMenu(title)
                submenu.menuAction().setEnabled(reason is None)

                if reason:
                    submenu.menuAction().setToolTip(plain_tip(reason))

                for name, lines in scopes:
                    text = name + suffix

                    if with_keys and name == "Selected Lines":
                        text += f"\t{COPY_PATCH_KEYS}"  # shown, not bound: the panel's shortcut is

                    action = submenu.addAction(text)
                    action.setEnabled(bool(lines) and reason is None)
                    action.triggered.connect(lambda _=False, run=run, lines=lines: run(lines))

        if self._shown is not None:  # RZG-96: the working-tree file, at the line under the pointer
            menu.addSeparator()
            line = new_line_at(view.rows, view.cursorForPosition(pos).blockNumber())
            menu.addAction(self.ctx.vscode.open_action((self._shown.path,), menu, line))
            symbol, line = symbol_line_at(view.rows, view.text_pos_at(pos))  # RZG-75
            menu.addAction(self.ctx.vscode.definition_action(
                symbol, self._shown.path, line, menu))

        if self.ctx.actions.open_diff_window.isVisible():  # not in a diff window (RZG-183)
            menu.addSeparator()
            menu.addAction(self.ctx.actions.open_diff_window)

        return menu

    def _patch(self, lines: frozenset[Line]) -> str | None:
        """The patch of ``lines`` of the shown diff (``copy_patch``), or None."""
        diff = self._diff

        if diff is None or not lines or can_patch(diff) is not None:
            return None

        return copy_patch(diff, lines)

    def copy_patch(self, lines: frozenset[Line]) -> None:
        """Put the patch of ``lines`` of the shown diff on the clipboard."""
        if (patch := self._patch(lines)) is not None:
            QGuiApplication.clipboard().setText(patch)

    def _save_patch(self, lines: frozenset[Line]) -> None:
        """Ask where to save the patch of ``lines`` of the shown diff, and save it (§8.3)."""
        if (patch := self._patch(lines)) is None or self._diff is None:
            return

        self.ctx.saver.ask_and_save(
            self, patch, kind="patch", title="Save Patch",
            suggested_name=f"{PurePosixPath(self._diff.path).name}.patch",
            filters="Patches (*.patch *.diff);;All Files (*)")

    def _copy_selected_patch(self) -> None:
        """Ctrl+Shift+C: copy the focused view's selected lines as a patch."""
        views = self.shown_views
        view = next((v for v in views if v.hasFocus()), None)

        if view is None:
            view = next((v for v in views if v.selected_lines()), None)

        if view is not None:
            self.copy_patch(view.selected_lines())

    # ---- VS Code and messages ----------------------------------------------

    def go_to_definition(self) -> bool:
        """F12 (RZG-75): the symbol at the text cursor of the focused view (the
        right one when none is), in VS Code; False if there's none."""
        views = self.shown_views

        if self._shown is None or not views:
            return False

        view = next((v for v in views if v.hasFocus()), views[-1])
        symbol, line = symbol_line_at(view.rows, view.text_cursor())
        return self.ctx.vscode.go_to_definition(symbol, self._shown.path, line, self)

    def _show_message(self, text: str, show_anyway: bool = False,
                      changes_only: bool = False) -> None:
        self._message.setText(text)
        self._show_anyway.setVisible(show_anyway)
        self._changes_only.setVisible(changes_only)
        self._hint.hide()
        self._stack.setCurrentWidget(self._message_page)
        self._steps.start()
        self.diff_find.search()  # nothing to find in a message
        self.diff_occurrences.clear()


    # ---- find (spec §5.4, RZG-74): diff_find.py ------------------------------

    def open_find(self) -> None:
        """Ctrl+F: open the find bar and search (``DiffFind.open``)."""
        self.diff_find.open()

    def find_step(self, delta: int) -> None:
        """F3 (``delta`` 1) or Shift+F3 (-1): the next or previous match, wrapping."""
        self.diff_find.step(delta)

    # ---- next and previous difference (spec §5.4, RZG-106) -------------------

    def next_difference(self) -> None:
        """F7: the next difference (``step_difference``). A bound slot for the action."""
        self.step_difference(1)

    def previous_difference(self) -> None:
        """Shift+F7: the previous difference."""
        self.step_difference(-1)

    def step_difference(self, delta: int) -> None:
        """The next (``delta`` 1) or previous (-1) block of changed lines from where
        you are: its first line a third of the way down, the caret on it, the view
        focused and this panel's tab in front. None past the last or the first."""
        found = self._difference(delta)

        if found is None:
            return

        view, row = found
        view.select_text(TextPos(row, 0), TextPos(row, 0))
        bar = view.verticalScrollBar()
        bar.setValue(max(0, row - bar.pageStep() // 3))
        self.request_activation()
        view.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _difference(self, delta: int) -> tuple[DiffView, int] | None:
        """Where ``step_difference`` goes: the view for the caret, and the row. From
        the caret while it's on screen in the view it last moved in, else from the
        top row; side by side, the caret goes on a side with a changed line there."""
        views = self.shown_views

        if not views:
            return None

        anchor = self._caret_view if self._caret_view in views else views[-1]
        caret = anchor.viewport().rect().intersects(anchor.cursorRect())
        row = anchor.text_cursor().row if caret else max(anchor.firstVisibleBlock().blockNumber(), 0)
        start = difference_from(self._starts(views[-1].rows), row, delta, caret=caret)

        if start is None:
            return None

        changed = [v for v in views if v.rows[start].kind in (RowKind.ADDED, RowKind.REMOVED)]
        return (anchor if anchor in changed else changed[-1]), start

    def _starts(self, rows: tuple[DiffRow, ...]) -> tuple[int, ...]:
        if self._differences[0] is not rows:
            self._differences = rows, difference_starts(rows)

        return self._differences[1]

    def _on_caret_moved(self, view: DiffView) -> None:
        self._caret_view = view
        self._steps.start()

    def _update_differences(self) -> None:
        self.ctx.actions.set_differences(self._difference(-1) is not None,
                                         self._difference(1) is not None)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """A view's new size can put its caret on or off screen."""
        if event.type() is QEvent.Type.Resize:
            self._steps.start()

        return super().eventFilter(watched, event)

    def _built_views(self) -> tuple[DiffView, ...]:
        """Every view made so far, shown or not."""
        return tuple(v for v in (self._unified, self._left, self._right) if v is not None)

    def _unfold(self, key: FoldKey | None) -> None:
        """Find went to a match in a fold row: show its stretch (rows searched again)."""
        if key is not None:
            self._folded.discard(key)

        self._rerender()


def _describe(file: FileSelection, diff: FileDiff | None) -> str:
    path = file.path

    if diff is not None and diff.old_path and diff.old_path != path:
        path = f"{diff.old_path} → {path}"

    source = _SOURCES.get(file.source) or short_sha(file.commit or "")
    return f"{path}  ·  {source}"


def _tool_button(metrics: ThemeMetrics) -> QToolButton:
    button = QToolButton()
    set_flat(button, metrics)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonFollowStyle)
    # Without an icon theme the button shows its text: let it be cut short then,
    # so the bar never makes the panel wider than its icons would.
    button.setMinimumWidth(button.sizeHint().height())
    button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    return button


def _sync(a: QScrollBar, b: QScrollBar) -> None:
    """Keep two scroll bars at the same value (setValue doesn't emit when equal)."""
    a.valueChanged.connect(b.setValue)
    b.valueChanged.connect(a.setValue)
