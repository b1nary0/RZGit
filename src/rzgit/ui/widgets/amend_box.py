"""The question before amending a commit that is already pushed (spec §8).

Every window passes ``confirm_pushed_amend`` to its AppActions at construction, so a
window can't leave the question out. The Commit panel asks it, with its box over the
panel.
"""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox, QWidget

from rzgit.git.git_models import LastCommit
from rzgit.ui.widgets.message_box import MessageBox


def confirm_pushed_amend(last: LastCommit, parent: QWidget) -> bool:
    """Amend ``last``? Asked only if it's pushed, with Cancel the default."""
    if not last.pushed:
        return True

    box = MessageBox(QMessageBox.Icon.Warning, "Amend",
                     f"Amend {last.sha[:8]}, a pushed commit?", parent=parent)
    box.setInformativeText(
        "It is already on a remote branch. Amending replaces it here only: the remote "
        "keeps the old commit, so pushing this branch will need a force push.")
    amend = box.addButton("Amend", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is amend
