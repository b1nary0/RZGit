"""show_menu: how every context menu is shown and then freed (spec §5.2, RZG-134);
menu_text: a name as menu text."""

from __future__ import annotations

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QMenu, QWidget


def show_menu(menu: QMenu, widget: QWidget, pos: QPoint) -> None:
    """Show ``menu`` at ``pos`` in ``widget``'s coordinates until it closes (its action,
    if one was chosen, has run by then), then free it: a menu built per right-click
    would otherwise stay, with whatever its actions hold, until its parent goes."""
    menu.exec(widget.mapToGlobal(pos))
    menu.deleteLater()


def menu_text(name: str) -> str:
    """``name`` (a branch's, a tag's) as button or menu text: it may hold "&", which Qt
    reads as a shortcut mark."""
    return name.replace("&", "&&")
