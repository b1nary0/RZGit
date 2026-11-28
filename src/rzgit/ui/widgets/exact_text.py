"""ExactText: a path or ref name kept exactly in a Qt item's data (spec §4.1)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExactText:
    """A str that keeps every character through a Qt role or an action's data.

    PySide stores a plain str as a QString, which drops a lone surrogate: a byte
    git wrote that isn't UTF-8, in a path or ref name ("Output decoding", spec
    §4.1). A Python object is stored as it is, so the name goes back to git
    exactly.
    """

    text: str

    @staticmethod
    def of(data: object) -> str | None:
        """The text an item's data holds; None when it holds no ExactText."""
        return data.text if isinstance(data, ExactText) else None
