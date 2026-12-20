"""The status bar's version badge (ARCHITECTURE §11, RZG-182): a small circle beside
"RZGit <version>", painted from the theme, saying whether the running version is the
newest.

- The newest (or newer, not pushed yet): a white check on ``update_current``.
- A newer one on ``origin/main``: a white arrow, pointing up, on ``update_available``.
- No answer: hidden.

Its tooltip names both versions, when it last checked and, for the arrow, how to update.
Clicking it does nothing for now.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from rzgit.core.update_check import Status, UpdateState
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.plain_text import plain_tip


def badge_tooltip(state: UpdateState) -> str:
    """What hovering the badge says; empty when it's hidden."""
    if state.status is Status.UNKNOWN or state.checked is None:
        return ""

    checked = f"Checked at {state.checked:%H:%M}."

    if state.status is Status.BEHIND:
        return (f"RZGit {state.latest} is available (you have {state.running}): pull "
                f"RZGit's checkout and restart. {checked}")
    if state.ahead:
        return (f"RZGit {state.running} is newer than origin/main's {state.latest}: "
                f"not pushed yet. {checked}")

    return f"RZGit {state.running} is the newest version. {checked}"


class UpdateBadge(QWidget):
    def __init__(self, theme: AppTheme, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = theme
        self._status = Status.UNKNOWN
        self.setVisible(False)

    @property
    def status(self) -> Status:
        return self._status

    def set_theme(self, theme: AppTheme) -> None:
        self._theme = theme
        self.update()

    def set_state(self, state: UpdateState) -> None:
        self._status = state.status
        self.setToolTip(plain_tip(badge_tooltip(state)))
        self.setVisible(state.status is not Status.UNKNOWN)
        self.update()

    def colours(self) -> tuple[str, str]:
        """The circle's colour and the glyph's, for the current status."""
        c = self._theme.colors
        circle = c.update_available if self._status is Status.BEHIND else c.update_current
        return circle, c.update_glyph

    def sizeHint(self) -> QSize:  # Qt's name
        side = self.fontMetrics().height()
        return QSize(side, side)

    def minimumSizeHint(self) -> QSize:  # Qt's name
        return self.sizeHint()

    def paintEvent(self, _event: QPaintEvent) -> None:  # Qt's name
        circle, glyph = self.colours()
        side = min(self.width(), self.height()) - 2.0
        box = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(circle))
        painter.drawEllipse(box)
        pen = QPen(QColor(glyph), max(1.5, side / 8))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._glyph(box))
        painter.end()

    def _glyph(self, box: QRectF) -> QPainterPath:
        """The check, or the arrow, inside ``box``, in its own coordinates (0..1)."""
        def at(x: float, y: float) -> QPointF:
            return QPointF(box.left() + x * box.width(), box.top() + y * box.height())

        path = QPainterPath()

        if self._status is Status.BEHIND:  # an arrow pointing up
            path.moveTo(at(0.5, 0.75))
            path.lineTo(at(0.5, 0.27))
            path.moveTo(at(0.3, 0.46))
            path.lineTo(at(0.5, 0.26))
            path.lineTo(at(0.7, 0.46))
        else:  # a check
            path.moveTo(at(0.28, 0.52))
            path.lineTo(at(0.44, 0.68))
            path.lineTo(at(0.73, 0.36))

        return path
