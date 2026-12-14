"""Holds the current AppTheme and applies it to the application (spec §7.3).

ThemeManager is the only code that calls QApplication.setStyle, setPalette,
setFont, setStyleSheet or QStyleHints.setColorScheme. One stylesheet for the
whole app: per-widget sheets are slow to apply and scatter the rules.

**Settings:** the theme mode, the colour-blind colours and the monospace font are
``Preferences`` settings declared here (spec §8.2, RZG-147), on the Appearance page.
ThemeManager follows them as they change, from the Settings window or the View
menu, whose ``set_mode`` and ``set_colour_blind`` set them. SYSTEM mode follows the
desktop's colour scheme while it stays the mode; starting applies the saved mode's
theme first, so a window never shows light first.
**Fonts:** Qt fills the desktop's per-class fonts (item views, menus, buttons, …)
in lazily and again whenever the application font or a stylesheet is set, so the
lists would be the desktop's size at startup and the theme's after a switch.
So every apply sets the application font and then an explicit font for every
per-class key, after the stylesheet, and again when the desktop's fonts change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from enum import StrEnum
from types import MappingProxyType

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from rzgit.core.preferences import Preferences, Setting, declare
from rzgit.ui.theme.app_theme import (DARK_THEME, LIGHT_THEME, AppTheme, FontKind,
                                            colour_blind_theme)

# The per-class font keys Qt's platform themes fill in (QApplication.font(className)),
# by the kind of text each is. Each gets an explicit font, so the desktop's sizes for
# them never show (spec §7.3, RZG-39).
QT_FONT_CLASSES: Mapping[FontKind, tuple[str, ...]] = MappingProxyType({
    FontKind.UI: ("QLabel", "QPushButton", "QCheckBox", "QRadioButton", "QToolButton",
                  "QComboBox", "QComboLineEdit", "QLineEdit", "QTextEdit", "QPlainTextEdit",
                  "QGroupBox", "QMessageBox", "QDockWidgetTitle", "QMdiSubWindowTitleBar",
                  "QSmallFont", "QMiniFont"),
    FontKind.MENU: ("QMenuBar", "QMenu", "QMenuItem", "QComboMenuItem"),
    FontKind.STATUS_BAR: ("QStatusBar",),
    FontKind.LIST: ("QAbstractItemView", "QListView", "QTreeView", "QListBox"),
    FontKind.COLUMN_HEADER: ("QHeaderView",),
    FontKind.TAB: ("QTabBar",),
    FontKind.TOOLTIP: ("QTipLabel",),
})


class ThemeMode(StrEnum):
    """Which theme the user chose; the value is what settings store. In the order the
    View menu and the Settings window list them."""

    SYSTEM = "system"  # follows the desktop's colour scheme
    LIGHT = "light"
    DARK = "dark"


THEME_MODE = declare(Setting(
    "appearance/theme_mode", ThemeMode.SYSTEM.value, "Theme", page="Appearance",
    choices=tuple((mode.value, mode.value.title()) for mode in ThemeMode),
    help="Light, Dark, or System to follow the desktop's colour scheme."))
COLOUR_BLIND = declare(Setting(
    "appearance/colour_blind", False, "Colour-blind friendly colours", page="Appearance",
    help="Colours for changes and branches that don't rely on telling red from green."))
# The monospaced font every mono_font() gives (the diff, SHAs), over the theme's (spec §8.2).
MONO_FAMILY = declare(Setting(
    "appearance/mono_family", "", "Monospace font", page="Appearance", editor="font",
    help="The font of the diff and of commit hashes."))
MONO_SIZE = declare(Setting(
    "appearance/mono_size", 0.0, "Monospace font size", page="Appearance", minimum=0.0,
    maximum=48.0, step=0.5, editor="font_size",
    help="The size, in points, of the diff's font and of commit hashes."))
_THEME_KEYS = (THEME_MODE.key, COLOUR_BLIND.key, MONO_FAMILY.key, MONO_SIZE.key)


class ThemeManager(QObject):
    theme_changed = Signal(object)  # AppTheme

    def __init__(self, app: QApplication, prefs: Preferences, parent: QObject | None = None):
        """Apply the theme ``prefs`` set (its mode, colour-blind colours and monospace
        font), and follow them as they change."""
        super().__init__(parent)
        self._app = app
        self._prefs = prefs
        prefs.changed.connect(self._on_pref_changed)

        self._hints = app.styleHints()
        # Fusion is a neutral base that honours stylesheets fully; the desktop
        # style (e.g. Breeze) would fight the custom look.
        app.setStyle("Fusion")
        self._hints.colorSchemeChanged.connect(self._on_color_scheme_changed)
        # The desktop's fonts changed (or Qt filled its own in): put the theme's back.
        app.fontChanged.connect(self._on_font_changed)
        self._current = self._theme_for_mode()
        self._apply(self._current)

    @property
    def current(self) -> AppTheme:
        return self._current

    @property
    def mode(self) -> ThemeMode:
        return ThemeMode(self._prefs.value(THEME_MODE))

    @property
    def colour_blind(self) -> bool:
        return self._prefs.value(COLOUR_BLIND)

    def set_colour_blind(self, on: bool) -> None:
        """Switch to the colour-blind variant of the mode's theme now, or back: sets
        the setting, which every window follows."""
        self._prefs.set(COLOUR_BLIND, bool(on))

    def set_mode(self, mode: ThemeMode) -> None:
        """Switch to the theme for ``mode`` now; SYSTEM keeps following the desktop.
        Sets the setting, which every window follows."""
        self._prefs.set(THEME_MODE, mode.value)

    def set_theme(self, theme: AppTheme) -> None:
        if theme == self._current:
            return

        self._current = theme
        self._apply(theme)
        self.theme_changed.emit(theme)

    def _theme_for_mode(self) -> AppTheme:
        mode = self.mode

        if mode is ThemeMode.SYSTEM:
            if hasattr(self._hints, "unsetColorScheme"):  # Qt >= 6.8
                self._hints.unsetColorScheme()  # so colorScheme() is the desktop's

            return self._theme_for_scheme(self._hints.colorScheme())

        return self._variant(DARK_THEME if mode is ThemeMode.DARK else LIGHT_THEME)

    def _theme_for_scheme(self, scheme: Qt.ColorScheme) -> AppTheme:
        return self._variant(DARK_THEME if scheme == Qt.ColorScheme.Dark else LIGHT_THEME)

    def _variant(self, base: AppTheme) -> AppTheme:
        theme = colour_blind_theme(base) if self.colour_blind else base
        family, size = self._prefs.value(MONO_FAMILY), self._prefs.value(MONO_SIZE)

        if not family and not size:
            return theme

        fonts = replace(theme.fonts, mono_family=family or theme.fonts.mono_family,
                        mono_point_size=size or theme.fonts.mono_point_size)
        return replace(theme, fonts=fonts)

    def _on_pref_changed(self, key: str, _value: object) -> None:
        if key in _THEME_KEYS:
            self.set_theme(self._theme_for_mode())

            if key == THEME_MODE.key:
                self._set_color_scheme(self._current)  # also when the theme didn't change

    def _on_color_scheme_changed(self, scheme: Qt.ColorScheme) -> None:
        if self.mode is ThemeMode.SYSTEM:
            self.set_theme(self._theme_for_scheme(scheme))

        QTimer.singleShot(0, self._check_fonts)

    def _set_color_scheme(self, theme: AppTheme) -> None:
        # In SYSTEM mode the scheme stays unset, or the desktop's changes
        # would no longer be reported.
        if self.mode is not ThemeMode.SYSTEM and hasattr(self._hints, "setColorScheme"):
            self._hints.setColorScheme(Qt.ColorScheme.Dark if theme.dark
                                       else Qt.ColorScheme.Light)

    def _apply(self, theme: AppTheme) -> None:
        self._set_color_scheme(theme)
        self._app.setPalette(theme.palette())
        self._app.setStyleSheet(theme.stylesheet())
        # Last: a new stylesheet makes Qt fill its per-class fonts in from the desktop again.
        self._apply_fonts(theme)

    def _font(self, theme: AppTheme, kind: FontKind) -> QFont:
        """The application font's family at ``kind``'s size."""
        font = QFont(self._app.font())
        font.setPointSizeF(theme.fonts.point_size(kind))
        return font

    def _apply_fonts(self, theme: AppTheme | None = None) -> None:
        """The UI size as the application font, then every per-class key at its kind's
        size. Setting the application font drops Qt's per-class fonts, so they go after."""
        theme = theme or self._current
        self._app.setFont(self._font(theme, FontKind.UI))

        for kind, classes in QT_FONT_CLASSES.items():
            font = self._font(theme, kind)

            for name in classes:
                self._app.setFont(font, name)

    def fonts_match(self) -> bool:
        """Every per-class font, and the application's, has its kind's size."""
        fonts = self._current.fonts

        if self._app.font().pointSizeF() != fonts.point_size(FontKind.UI):
            return False

        return all(self._app.font(name).pointSizeF() == fonts.point_size(kind)
                   for kind, classes in QT_FONT_CLASSES.items() for name in classes)

    def _on_font_changed(self, _font: QFont) -> None:
        QTimer.singleShot(0, self._check_fonts)  # after Qt has finished changing them

    def _check_fonts(self) -> None:
        if not self.fonts_match():
            self._apply_fonts()
