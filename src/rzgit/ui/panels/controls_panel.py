"""The bar of controls across the top: Open, Refresh, Fetch, Pull, Push, the branch button (spec §5.4).

It replaces the toolbar: the buttons show the same ``AppActions`` objects as the
menus, so text, shortcut and enabled state come from one place. Pull and Push show
their ↓n and ↑n in colours of their own (RZG-94). Right-clicking Push lists the
commits a push would send (``session.outgoing``), up to its limit and then how many
more; choosing one selects it in History (RZG-178).

The branch button's menu lists the local branches, then a submenu per remote with
its branches (RZG-67): choosing one checks it out as ``RefMenus.add_checkout`` says.
Below them, Open in New Window has the local branches again, each opening as
``RefMenus.add_open_window`` says (RZG-85). With more than ``FILTER_AT`` entries in
all, a filter box on top narrows them all, hides a submenu with no match, and Enter
switches when one branch to switch to is left.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMenu, QSizePolicy, QStyle, QStyleOptionToolButton,
    QStylePainter, QToolButton, QWidgetAction,
)

from rzgit.core.remote_branch import remote_branches
from rzgit.git.git_models import Commit
from rzgit.ui.app_actions import OPEN_WINDOW_TEXT, BranchOp, upstream_count
from rzgit.ui.display_text import head_label
from rzgit.ui.panels.panel import Panel
from rzgit.ui.panels.ref_menus import RefMenus
from rzgit.ui.theme.app_theme import ThemeMetrics
from rzgit.ui.theme.style_roles import Role, set_role
from rzgit.ui.widgets.context_menu import menu_text, show_menu
from rzgit.ui.widgets.flat_button import set_flat
from rzgit.ui.widgets.plain_text import plain_tip

FILTER_AT = 15  # more branches (local and remote) than this: a filter box on top of the menu
LABEL_WIDTH = 360  # px; a longer label is cut short in the middle
MIN_LABEL_WIDTH = 60  # px: in a narrow window, the label gives up width down to this
COUNT_GAP = 4  # px between Pull's or Push's text and its count
NO_REPO = "No repository"
NOTHING_TO_PUSH = "Nothing to push"


class ControlsPanel(Panel):
    panel_id = "controls"
    title = "Controls"
    show_header = False
    fixed_height = True
    always_shown = True
    movable = False

    _branch: _BranchButton
    _push: _CountButton
    _menu: QMenu
    _remote_menus: list[QMenu]  # a submenu per remote
    _open_menu: QMenu | None  # Open in New Window's submenu
    _label: str  # the branch button's full label, before it is cut short
    _filter: QLineEdit | None
    _branch_actions: list[QAction]  # the entries Enter may switch to
    _open_actions: list[QAction]  # Open in New Window's

    # ---- reads (spec §5.2: for tests, screenshots and scripting) ----------

    @property
    def branch_button(self) -> QToolButton:
        """The current branch, its menu switching branches."""
        return self._branch

    @property
    def push_button(self) -> QToolButton:
        """Push, its right-click menu listing what a push would send (RZG-178)."""
        return self._push

    @property
    def branch_menu(self) -> QMenu:
        """The branch button's menu, filled as it opens."""
        return self._menu

    @property
    def filter_box(self) -> QLineEdit | None:
        """The menu's filter box; None with few branches."""
        return self._filter

    @property
    def branch_actions(self) -> tuple[QAction, ...]:
        """The menu's branch entries, local then remote, filtered ones hidden."""
        return tuple(self._branch_actions)

    def _setup(self) -> None:
        layout = QHBoxLayout(self)
        # The old toolbar's metrics, so the window looks the same: a 39 px bar.
        layout.setContentsMargins(6, 6, 6, 5)
        layout.setSpacing(2)
        actions = self.ctx.actions

        metrics = self.ctx.theme.current.metrics

        for action in (actions.open_repo, actions.refresh, actions.fetch):
            layout.addWidget(_button(action, metrics))

        layout.addWidget(_CountButton(actions.pull, Role.UPSTREAM_BEHIND, metrics))
        self._push = _CountButton(actions.push, Role.UPSTREAM_AHEAD, metrics)
        self._push.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._push.customContextMenuRequested.connect(self._show_push_menu)
        layout.addWidget(self._push)
        layout.addStretch(1)

        self._branch = _BranchButton()
        set_role(self._branch, Role.BRANCH_BUTTON)
        self._branch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._branch.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._branch.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._menu = QMenu(self._branch)
        self._menu.aboutToShow.connect(self._fill_menu)
        self._branch.setMenu(self._menu)
        layout.addWidget(self._branch)
        self._label = ""
        self._filter = None
        self._branch_actions = []
        self._remote_menus = []
        self._open_menu = None
        self._open_actions = []
        self._menus = RefMenus(self.ctx)

        session = self.ctx.session
        session.repo_changed.connect(self._render_branch)
        session.head_changed.connect(self._render_branch)
        session.head_sha_changed.connect(self._render_branch)
        self._render_branch()

    # ---- the label ------------------------------------------------------

    def _render_branch(self, *_args: object) -> None:
        session = self.ctx.session
        self._label = _branch_label(session.repo is not None, session.head, session.head_sha)
        self._branch.set_label(self._label)
        self._branch.setToolTip(plain_tip(self._label))
        self._branch.setEnabled(session.repo is not None)

    # ---- Push's right-click menu (RZG-178) ----------------------------------

    def _show_push_menu(self, pos: QPoint) -> None:
        show_menu(self.push_menu(), self._push, pos)

    def push_menu(self) -> QMenu:
        """The commits a push would send, newest first: each one's short SHA and
        subject, then how many more past the limit, or "Nothing to push"."""
        menu = QMenu(self)
        outgoing = self.ctx.session.outgoing

        for commit in outgoing.commits:
            action = menu.addAction(f"{commit.short_sha}  {menu_text(commit.subject)}")
            action.triggered.connect(lambda _on=False, c=commit: self._select(c))

        more = outgoing.total - len(outgoing.commits)

        if not outgoing.commits or more > 0:
            note = menu.addAction(f"…and {more} more" if outgoing.commits else NOTHING_TO_PUSH)
            note.setEnabled(False)

        return menu

    def _select(self, commit: Commit) -> None:
        """Select ``commit`` in History, which scrolls to it, loading down to it if need be."""
        self.ctx.selection.commit = commit

    # ---- the menu (spec §5.4): built each time it opens ---------------------

    def _fill_menu(self) -> None:
        session, menu = self.ctx.session, self._menu
        menu.clear()
        self._filter = None
        self._branch_actions = []
        self._remote_menus = []
        self._open_menu = None
        self._open_actions = []
        branches = session.branches
        remotes = remote_branches(session.refs, session.remotes)

        if len(branches) + len(remotes) > FILTER_AT:
            self._filter = QLineEdit(menu)
            self._filter.setPlaceholderText("Filter branches")
            self._filter.setClearButtonEnabled(True)
            self._filter.textChanged.connect(self._apply_filter)
            self._filter.returnPressed.connect(self._switch_to_only_match)
            box = QWidgetAction(menu)
            box.setDefaultWidget(self._filter)
            menu.addAction(box)
            QTimer.singleShot(0, self._filter.setFocus)  # once the menu is up

        for b in branches:
            action = menu.addAction(menu_text(b.name))
            action.setCheckable(True)
            action.setChecked(b.is_current)
            action.setEnabled(not b.is_current)
            action.setData(b.name)
            action.triggered.connect(lambda _=False, name=b.name: self._switch(name))
            self._branch_actions.append(action)

        if not branches and session.head:
            # Fresh repo: the branch is in HEAD but has no ref yet.
            fresh = menu.addAction(menu_text(head_label(session.head, None)))
            fresh.setCheckable(True)
            fresh.setChecked(True)
            fresh.setEnabled(False)

        for remote in dict.fromkeys(b.remote for b in remotes):
            submenu = menu.addMenu(menu_text(remote))
            self._remote_menus.append(submenu)

            for branch in (b for b in remotes if b.remote == remote):
                action = self._menus.add_checkout(submenu, branch, branch.name)
                action.setData(branch.short)
                self._branch_actions.append(action)

        menu.addSeparator()

        if branches:
            self._open_menu = menu.addMenu(OPEN_WINDOW_TEXT)

            for b in branches:
                action = self._menus.add_open_window(self._open_menu, b.name, menu_text(b.name))
                action.setData(b.name)
                self._open_actions.append(action)

        new = menu.addAction("New Branch…")
        start = session.head or session.head_sha
        new.setEnabled(start is not None and session.head_sha is not None)

        if start is not None:
            new.triggered.connect(
                lambda _=False: self.ctx.actions.request_branch(BranchOp.NEW, start))

    def _apply_filter(self, text: str) -> None:
        needle = text.casefold()

        for action in self._branch_actions + self._open_actions:
            action.setVisible(needle in action.data().casefold())

        for submenu in self._remote_menus + ([self._open_menu] if self._open_menu else []):
            submenu.menuAction().setVisible(any(a.isVisible() for a in submenu.actions()))

    def _switch_to_only_match(self) -> None:
        shown = [a for a in self._branch_actions if a.isVisible() and a.isEnabled()]

        if len(shown) == 1:
            self._menu.close()
            shown[0].trigger()

    def _switch(self, name: str) -> None:
        self.ctx.actions.request_branch(BranchOp.SWITCH, name)


class _CountButton(QToolButton):
    """Pull or Push: its action's icon text, then its count (``upstream_count``) in a
    label of its own, so the stylesheet colours it by ``role`` (spec §5.4, RZG-94).
    With a count, the button is wider by the label and draws its icon and text where
    it would without one; the background still fills the whole button."""

    def __init__(self, action: QAction, role: Role, metrics: ThemeMetrics) -> None:
        super().__init__()
        _set_up(self, action, metrics)
        self.count = QLabel(self)
        set_role(self.count, role)
        # A click or hover on the count is the button's.
        self.count.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.count.hide()
        action.changed.connect(self._show_count)
        self._show_count()

    def _show_count(self) -> None:
        count = upstream_count(self.defaultAction())
        shown = not self.count.isHidden()

        if count == self.count.text() and shown == bool(count):
            return

        self.count.setText(count)
        self.count.setVisible(bool(count))
        self.updateGeometry()
        self._place_count()
        self.update()

    def _label_rect(self, option: QStyleOptionToolButton) -> QRect:
        """Where the style lays out the icon and text in the button without a count:
        its contents, between equal margins (as QToolButton.sizeHint sizes them)."""
        fm = self.fontMetrics()
        icon = option.iconSize.width()
        text = fm.size(Qt.TextFlag.TextShowMnemonic, option.text).width()
        text += 2 * fm.horizontalAdvance(" ")
        style = option.toolButtonStyle

        if style == Qt.ToolButtonStyle.ToolButtonIconOnly:
            width = icon
        elif style == Qt.ToolButtonStyle.ToolButtonTextBesideIcon:
            width = icon + 4 + text  # Qt's own 4 px between them
        elif style == Qt.ToolButtonStyle.ToolButtonTextUnderIcon:
            width = max(icon, text)
        else:
            width = text

        margin = (super().sizeHint().width() - width) // 2
        return QRect(margin, 0, width, self.height())

    def _count_x(self, option: QStyleOptionToolButton) -> int:
        """The count's left edge: COUNT_GAP after the icon or text the style draws."""
        rect = self._label_rect(option)
        fm = self.fontMetrics()
        text = fm.size(Qt.TextFlag.TextShowMnemonic, option.text).width()

        if option.toolButtonStyle == Qt.ToolButtonStyle.ToolButtonTextBesideIcon:
            end = rect.left() + option.iconSize.width() + 4 + text  # drawn from the left
        elif option.toolButtonStyle == Qt.ToolButtonStyle.ToolButtonIconOnly:
            end = rect.right() + 1
        else:  # centred
            end = rect.left() + (rect.width() + text) // 2

        return end + COUNT_GAP

    def _option(self) -> QStyleOptionToolButton:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)  # the style it follows, resolved
        return option

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()

        if self.count.isHidden():
            return hint

        option = self._option()
        right = hint.width() - self._label_rect(option).right() - 1  # the margin, again
        width = self._count_x(option) + self.count.sizeHint().width() + right
        return QSize(max(width, hint.width()), hint.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_count()

    def _place_count(self) -> None:
        if self.count.isHidden():
            return

        size = self.count.sizeHint()
        self.count.setGeometry(self._count_x(self._option()), (self.height() - size.height()) // 2,
                               size.width(), size.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        if self.count.isHidden():
            super().paintEvent(event)
            return

        painter = QStylePainter(self)
        option = self._option()
        label = QStyleOptionToolButton(option)
        option.text, option.icon = "", QIcon()  # the background alone, over the whole button
        painter.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, option)
        label.rect = self._label_rect(label)
        painter.drawControl(QStyle.ControlElement.CE_ToolButtonLabel, label)


class _BranchButton(QToolButton):
    """The branch button. It asks for its label's width, up to LABEL_WIDTH, but
    gives it up first when the bar is narrow: the label is then cut short in the
    middle to fit, down to MIN_LABEL_WIDTH (spec §5.4)."""

    def __init__(self) -> None:
        super().__init__()
        # Shrinkable (a tool button is Fixed): the layout may give it less than its hint.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._label = ""
        self._hint: QSize | None = None  # for the label cut at LABEL_WIDTH
        self._chrome = 0  # px around the text: padding and the menu arrow

    def set_label(self, label: str) -> None:
        self._label = label
        self._hint = None
        self.setText(self._elided(LABEL_WIDTH))
        self._hint = super().sizeHint()
        self._chrome = self._hint.width() - self._text_width()
        self.updateGeometry()

        if self.isVisible():
            self._fit()

    def sizeHint(self) -> QSize:
        return self._hint if self._hint is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        hint = self.sizeHint()
        return QSize(min(hint.width(), self._chrome + MIN_LABEL_WIDTH), hint.height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        text = self._elided(min(LABEL_WIDTH, self.width() - self._chrome))

        if text != self.text():
            self.setText(text)

    def _elided(self, width: int) -> str:
        return menu_text(self.fontMetrics().elidedText(
            self._label, Qt.TextElideMode.ElideMiddle, max(width, 0)))

    def _text_width(self) -> int:
        return self.fontMetrics().size(Qt.TextFlag.TextShowMnemonic, self.text()).width()


def _branch_label(has_repo: bool, head: str | None, head_sha: str | None) -> str:
    """The branch button's label: the branch, a detached HEAD, or a fresh repo's branch."""
    return head_label(head, head_sha) if has_repo else NO_REPO


def _button(action: QAction, metrics: ThemeMetrics) -> QToolButton:
    """A button like a toolbar's: flat, no keyboard focus, the action's icon text."""
    button = QToolButton()
    _set_up(button, action, metrics)
    return button


def _set_up(button: QToolButton, action: QAction, metrics: ThemeMetrics) -> None:
    button.setDefaultAction(action)
    set_flat(button, metrics)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonFollowStyle)
