"""set_flat: a tool button like a toolbar's, set up the same way everywhere (§7.1)."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QToolButton

from rzgit.ui.theme.app_theme import ThemeMetrics


def set_flat(button: QToolButton, metrics: ThemeMetrics) -> None:
    """Flat until hovered, out of the Tab order, with the theme's icon size."""
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setIconSize(QSize(metrics.icon_size, metrics.icon_size))
