"""Asking where to save, and saying if it failed (spec §8.3).

Every save in the app goes through ``SaveDialog.ask_and_save``; the writing and the
folders it remembers are ``FileSaver``'s (``core/file_saver.py``).

It starts in the kind's last folder, else home: **never the repository**, where a
clone could ship a link named like the suggested file (RZG-123). A chosen name
that is a symlink, existing or dangling, asks again, naming where it leads
(Cancel the default): a dangling link gets no overwrite prompt from the file
dialog, and an existing one's doesn't say it's a link. Only the chosen name is
checked, not the folders on its path. Callers do nothing more after it returns.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from rzgit.core.file_saver import FileSaver
from rzgit.ui.widgets.message_box import MessageBox


class SaveDialog:
    def __init__(self, saver: FileSaver | None = None):
        """``saver``: the app's; one in memory if not given (tests)."""
        self.saver = saver if saver is not None else FileSaver()
        self.saved = self.saver.saved  # (Path, origin) after each save

    def ask_and_save(self, parent: QWidget | None, data: str | bytes, *, kind: str,
                     suggested_name: str, title: str, filters: str = "") -> Path | None:
        """Ask for a path (in the last folder of ``kind``, else home: never the
        repository, RZG-123), confirm it if it is a symlink, then save ``data`` there.
        The path saved, or None if cancelled or it failed (the error is shown)."""
        folder = self.saver.folder(kind) or Path.home()
        path = self.ask_path(parent, title, folder / suggested_name, filters)

        if not path or not self.confirm_link(parent, title, path):
            return None

        try:
            return self.saver.save(path, data, kind=kind, origin=parent)
        except OSError as exc:
            MessageBox.warning(parent, "Couldn't save",
                                f"Couldn't save {path}:\n{exc.strerror or exc}")
            return None

    def ask_path(self, parent: QWidget | None, title: str, suggested: Path,
                 filters: str) -> str:
        """The path chosen, or "" if cancelled. The dialog asks before overwriting."""
        path, _filter = QFileDialog.getSaveFileName(parent, title, str(suggested), filters)
        return path

    def confirm_link(self, parent: QWidget | None, title: str, path: str) -> bool:
        """True unless ``path`` is a symlink, existing or dangling, and the user doesn't
        agree to write where it leads. The file dialog gives a dangling link no prompt,
        and an existing one's doesn't say it's a link."""
        target = self.saver.link_target(path)

        if target is None:
            return True

        box = MessageBox(QMessageBox.Icon.Warning, title,
                         f"{Path(path).name} is a link to {target}.\n\n"
                         f"Saving writes {target}, not the link.", parent=parent)
        replace = box.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is replace
