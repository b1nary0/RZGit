"""One area of the window (spec §6.1, §6.2): its tree's widget on the area's
surface, or, when the area is empty, the surface alone at ``EMPTY_AREA_MIN``,
so it stays a drop target."""

from __future__ import annotations

from types import MappingProxyType

from PySide6.QtWidgets import QVBoxLayout, QWidget

from rzgit.ui.layout.layout_model import Area
from rzgit.ui.theme.style_roles import Surface, set_surface

# An empty area never shrinks below this, so it stays a drop target (spec §6.2).
EMPTY_AREA_MIN = 48
# Each area's background (spec §6.1, §7.2): its panels take it, wherever they came from.
AREA_SURFACES = MappingProxyType({Area.CONTROLS: Surface.CHROME, Area.SIDEBAR: Surface.SIDEBAR,
                 Area.MAIN: Surface.CONTENT})


class AreaPane(QWidget):
    """One area (spec §6.2): its tree's widget on the area's surface, or, when
    the area is empty, the surface alone."""

    def __init__(self, area: Area, content: QWidget | None):
        super().__init__()
        self.area = area
        self.content = content
        set_surface(self, AREA_SURFACES[area])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        if content is not None:
            layout.addWidget(content)
        else:
            self.setMinimumSize(EMPTY_AREA_MIN, EMPTY_AREA_MIN)
