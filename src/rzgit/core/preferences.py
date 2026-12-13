"""The settings the Settings window shows (spec §8.2).

A module that uses a setting declares it at import, ``declare(Setting(...))``, and
reads its value from the app's one ``Preferences``, which panels get as
``PanelContext.prefs``. Values are saved through ``AppSettings``, under ``prefs/``.

A panel adds a setting without touching the window; a key declared twice is an
error. A stored value is checked as it is read (its type, its range, its choices);
anything else reads as the default, logged once. The default is stored as no
value. Every window follows ``changed``, so a change shows everywhere at once and
nothing needs a restart. The View menu's toggles aren't settings: they are per
window while it's open.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar, cast

from PySide6.QtCore import QObject, Signal

from rzgit.core.app_settings import AppSettings

log = logging.getLogger(__name__)

Value = bool | int | float | str
# A setting's kind. bool comes first, so a bool default makes a Setting[bool], not [int].
T = TypeVar("T", bool, int, float, str)


@dataclass(frozen=True)
class Setting(Generic[T]):
    """One setting: its type is its default's."""

    key: str  # saved as prefs/<key>
    default: T
    label: str
    page: str = "General"
    minimum: T | None = None  # for a number: its range, and the editor's step
    maximum: T | None = None
    step: T | None = None
    special: str = ""  # a text field's placeholder: "Automatic"
    choices: tuple[tuple[str, str], ...] = ()  # (value, label), for a str
    # "font": a monospaced font family; "font_size": its size. Their default ("", 0)
    # means the theme's, and the editor shows the font and size the theme has.
    editor: str = ""
    help: str = ""  # the editor's tooltip

    @property
    def kind(self) -> type[T]:
        return type(self.default)

    def check(self, value: object) -> T | None:
        """``value`` as this setting's type, clamped to its range; None if it isn't
        one (or isn't one of its choices)."""
        kind = self.kind

        result: Value | None

        try:
            if kind is bool:
                if isinstance(value, bool):
                    result = value
                elif isinstance(value, str) and value.lower() in ("true", "false"):
                    result = value.lower() == "true"
                else:
                    return None
            elif kind is int:
                if isinstance(value, (bool, float)):
                    return None

                result = int(value) if isinstance(value, (int, str)) else None
            elif kind is float:
                if isinstance(value, bool):
                    return None

                result = float(value) if isinstance(value, (int, float, str)) else None
            else:
                result = value if isinstance(value, str) else None
        except ValueError:
            return None

        if result is None:
            return None

        if isinstance(result, (int, float)) and not isinstance(result, bool):
            if self.minimum is not None:
                result = max(result, self.minimum)

            if self.maximum is not None:
                result = min(result, self.maximum)

            result = kind(result)

        if self.choices and result not in {v for v, _label in self.choices}:
            return None

        assert isinstance(result, kind)  # each branch above made it ``kind``
        return result


_DECLARED: dict[str, Setting[Any]] = {}


def declare(setting: Setting[T]) -> Setting[T]:
    """Add ``setting`` to the ones the Settings window shows; returns it."""
    if setting.key in _DECLARED:
        raise ValueError(f"setting {setting.key!r} is declared twice")
    if setting.check(setting.default) != setting.default:
        raise ValueError(f"setting {setting.key!r}: its default isn't a valid value")

    _DECLARED[setting.key] = setting
    return setting


def declared() -> tuple[Setting[Any], ...]:
    """Every declared setting, in declaration order."""
    return tuple(_DECLARED.values())


class Preferences(QObject):
    changed = Signal(str, object)  # key, the new value

    def __init__(self, settings: AppSettings | None = None, parent: QObject | None = None):
        """``settings``: where values are saved; None keeps them in memory (tests)."""
        super().__init__(parent)
        self._settings = settings
        self._values: dict[str, Value] = {}

    def value(self, setting: Setting[T]) -> T:
        if setting.key not in self._values:
            raw = self._settings.pref(setting.key) if self._settings is not None else None
            value = setting.check(raw) if raw is not None else setting.default

            if value is None:
                log.warning("Setting %s isn't valid (%.80r); using its default",
                            setting.key, raw)
                value = setting.default

            self._values[setting.key] = value

        return cast(T, self._values[setting.key])  # set only from check() or the default

    def set(self, setting: Setting[T], value: object) -> None:
        """Save ``value`` (checked; an invalid one is ignored, logged) and emit
        ``changed`` if it is new."""
        checked = setting.check(value)

        if checked is None:
            log.warning("Not a valid value for %s: %.80r", setting.key, value)
            return

        if checked == self.value(setting):
            return

        self._values[setting.key] = checked

        if self._settings is not None:
            self._settings.set_pref(setting.key, None if checked == setting.default else checked)

        self.changed.emit(setting.key, checked)

    def reset(self, settings: Iterable[Setting[Any]]) -> None:
        """Set each of ``settings`` back to its default."""
        for setting in settings:
            self.set(setting, setting.default)
