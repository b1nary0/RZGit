"""show_menu: how every context menu is shown and then freed (spec §5.2, RZG-134)."""

from __future__ import annotations

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QMenu, QWidget


def show_menu(menu: QMenu, widget: QWidget, pos: QPoint) -> None:
    """Show ``menu`` at ``pos`` in ``widget``'s coordinates until it closes (its action,
    if one was chosen, has run by then), then free it: a menu built per right-click
    would otherwise stay, with whatever its actions hold, until its parent goes."""
    menu.exec(widget.mapToGlobal(pos))
    menu.deleteLater()
