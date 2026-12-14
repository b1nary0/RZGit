"""bring_to_front: how every window is shown and raised (§11)."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget


def bring_to_front(window: QWidget) -> None:
    """Show ``window``, restored if it's minimized, above the others, with focus."""
    if window.isMinimized():
        window.showNormal()

    window.show()
    window.raise_()
    window.activateWindow()
