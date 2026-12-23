"""The status bar's version badge (ARCHITECTURE §11, RZG-182): a small circle beside
"RZGit <version>", painted from the theme, saying whether the running version is the
newest.

- The newest (or newer, not pushed yet): a white check on ``update_current``.
- A newer one on ``origin/main``: a white arrow, pointing up, on ``update_available``.
- No answer yet, or a failed check: a white "?" on ``update_unknown`` (RZG-185).
- An installed copy, which can't be checked: hidden. So is a badge never given a state
  (a window with no update check: tests, screenshots).

Its tooltip names both versions, when it last checked and, for the arrow, how to update;
for the "?", why there's no answer. Each says when the next check is. Clicking it sends
``clicked``, which checks at once (the status bar connects it).
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from rzgit.core.update_check import Status, UpdateState
from rzgit.ui.theme.app_theme import AppTheme
from rzgit.ui.widgets.plain_text import plain_tip


CLICK_HINT = "Click to check now."


def badge_tooltip(state: UpdateState) -> str:
    """What hovering the badge says; empty when it's hidden."""
    if state.status is Status.INSTALLED:
        return ""
    if state.checked is None:
        return f"Checking whether RZGit {state.running} is the newest version…"

    when = f"Checked at {state.checked:%H:%M}"
    when += f"; next check at {state.next_check:%H:%M}." if state.next_check else "."

    if state.status is Status.UNKNOWN:
        return (f"RZGit couldn't tell whether {state.running} is the newest version:\n"
                f"{state.reason.rstrip('.')}.\n"
                "If the fetch needs an SSH key that isn't in the agent yet, a fetch, pull "
                "or push in RZGit checks again once it is.\n"
                f"{when} {CLICK_HINT}")

    if state.status is Status.BEHIND:
        head = (f"RZGit {state.latest} is available (you have {state.running}): pull "
                "RZGit's checkout and restart.")
    elif state.ahead:
        head = (f"RZGit {state.running} is newer than origin/main's {state.latest}: "
                "not pushed yet.")
    else:
        head = f"RZGit {state.running} is the newest version."

    return f"{head}\n{when} {CLICK_HINT}"


class UpdateBadge(QWidget):
    clicked = Signal()  # left button, released over it

    def __init__(self, theme: AppTheme, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = theme
        self._status = Status.UNKNOWN
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setVisible(False)  # until it's given a state

    @property
    def status(self) -> Status:
        return self._status

    def set_theme(self, theme: AppTheme) -> None:
        self._theme = theme
        self.update()

    def set_state(self, state: UpdateState) -> None:
        self._status = state.status
        self.setToolTip(plain_tip(badge_tooltip(state)))
        self.setVisible(state.status is not Status.INSTALLED)
        self.update()

    def colours(self) -> tuple[str, str]:
        """The circle's colour and the glyph's, for the current status."""
        c = self._theme.colors
        circle = {Status.BEHIND: c.update_available,
                  Status.UNKNOWN: c.update_unknown}.get(self._status, c.update_current)
        return circle, c.update_glyph

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # Qt's name
        if (event.button() is Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()

        super().mouseReleaseEvent(event)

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
        """The check, the arrow or the "?", inside ``box``, in its own coordinates
        (0..1). The "?" is a hook and a dot (a short stroke, drawn round by the pen)."""
        def at(x: float, y: float) -> QPointF:
            return QPointF(box.left() + x * box.width(), box.top() + y * box.height())

        path = QPainterPath()

        if self._status is Status.UNKNOWN:  # a question mark
            path.moveTo(at(0.36, 0.38))
            path.cubicTo(at(0.36, 0.2), at(0.64, 0.2), at(0.64, 0.37))
            path.cubicTo(at(0.64, 0.5), at(0.5, 0.48), at(0.5, 0.6))
            path.moveTo(at(0.5, 0.75))
            path.lineTo(at(0.5, 0.76))
        elif self._status is Status.BEHIND:  # an arrow pointing up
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
