"""Python's garbage collection, on the main thread only (spec §4.1).

The cyclic collector runs on whichever thread is allocating when a threshold is
crossed, the session's worker too. A cycle holding main-thread widgets would then
be destroyed there, and a widget's timer can't be stopped from a thread without
an event dispatcher: it fires later at freed memory. So automatic collection is
turned off, and a main-thread timer collects instead.

**A full collection follows CPython's own rule** (spec §9, RZG-167): ``gc.collect(2)``
skips the check CPython makes before one, that the objects which reached the oldest
generation since the last full collection are at least a quarter of those it kept.
Without it a full pass ran about once a minute of activity, 61 ms at 100k commits
loaded. So the timer collects generation 1 instead until that growth is there,
counting the young survivors each one moves up; after a full pass it counts what
the oldest generation holds, on the next turn of the event loop (26 ms at 1.6M
objects), so the pause isn't longer.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer

INTERVAL_MS = 500
FULL_GROWTH = 0.25  # CPython's: new long-lived objects / those the last full pass kept


class GcOnMainThread(QObject):
    """Turns automatic collection off and collects from a main-thread timer,
    only the generations over their thresholds."""

    def __init__(self, parent: QObject | None = None, interval_ms: int = INTERVAL_MS) -> None:
        super().__init__(parent)
        gc.disable()
        self._long_lived = 0  # objects the last full collection kept (CPython starts at 0 too)
        self._pending = 0  # objects moved to the oldest generation since
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(interval_ms)

    @classmethod
    def install(cls, app: QCoreApplication) -> GcOnMainThread:
        """The app's one collector, made on its first call (on the main thread)."""
        if QThread.currentThread() is not app.thread():
            raise RuntimeError("GcOnMainThread must be installed on the main thread")

        existing = app.findChild(cls)
        return existing if existing is not None else cls(app)

    def check(self) -> int | None:
        """Collect the oldest generation over its threshold (and the younger ones
        with it), the oldest only after CPython's growth; the generation collected,
        or None when none is over."""
        counts, thresholds = gc.get_count(), gc.get_threshold()
        over = [g for g in range(3) if counts[g] > thresholds[g]]

        if not over:
            return None

        generation = over[-1]

        if generation == 2 and self._pending < self._long_lived * FULL_GROWTH:
            generation = 1

        if generation == 2:
            gc.collect(2)
            self._pending = 0
            QTimer.singleShot(0, self, self._count_long_lived)  # after this pause
        elif generation == 1:
            young = len(gc.get_objects(0)) + len(gc.get_objects(1))
            self._pending += max(young - gc.collect(1), 0)  # the survivors move up
        else:
            gc.collect(0)

        return generation

    def _count_long_lived(self) -> None:
        self._long_lived = len(gc.get_objects(2))
