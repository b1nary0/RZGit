"""TrustDialog: Trust and Open / Cancel for a repository whose own settings run
programs, or a folder another user owns (spec §4.1, RZG-122)."""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget

from rzgit.core.trust_gate import TrustRequest
from rzgit.ui.widgets.message_box import MessageBox

TRUST = "Trust and Open"

# The risks listed in full; past this many, a line says how many more.
SHOWN_RISKS = 12


class TrustDialog:
    @staticmethod
    def text(request: TrustRequest) -> tuple[str, str]:
        """The question and the details below it, in plain words."""
        if request.other_owner:
            question = (f"The folder {request.folder} belongs to another user.\n\n"
                        f"Opening it lets its settings run programs when RZGit reads or "
                        f"changes it.")
        else:
            question = (f"{request.name}'s own settings can run programs when RZGit reads "
                        f"or changes it.\n\nOpen it only if you trust where it came from.")

        lines = [risk.text for risk in request.risks[:SHOWN_RISKS]]

        if len(request.risks) > SHOWN_RISKS:
            lines.append(f"… and {len(request.risks) - SHOWN_RISKS} more")

        details = ("It has:\n" + "\n".join(f"• {line}" for line in lines)) if lines else ""
        return question, details

    @staticmethod
    def ask(parent: QWidget | None, request: TrustRequest) -> bool:
        """Whether the user trusts ``request``'s repository; Cancel is the default."""
        question, details = TrustDialog.text(request)
        box = MessageBox(QMessageBox.Icon.Warning, "Open Repository?", question,
                         QMessageBox.StandardButton.NoButton, parent)

        if details:
            box.setInformativeText(details)

        trust = box.addButton(TRUST, QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is trust
