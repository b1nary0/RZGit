import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from rzgit.core.file_saver import FileSaver
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.widgets.message_box import Prompts
from tests.support import SignalRecorder, fake_prompts, memory_settings, qt_app


class SaveDialogTests(unittest.TestCase):
    """Asking where to save and saying if it failed (RZG-76, spec §8.3)."""

    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.prompts = fake_prompts()
        self.dialog = SaveDialog(FileSaver(memory_settings()), self.prompts)
        self.parent = QWidget()
        self.addCleanup(self.parent.deleteLater)
        self.asked: list[tuple[str, Path, str]] = []
        self.answer = ""
        self.dialog.ask_path = self.ask_path

    def ask_path(self, parent, title, suggested, filters):
        self.assertIs(parent, self.parent)
        self.asked.append((title, suggested, filters))
        return str(self.answer)

    def save(self, **kwargs):
        return self.dialog.ask_and_save(self.parent, "data\n", kind="patch",
                                        suggested_name="a.patch", title="Save Patch",
                                        filters="Patches (*.patch)", **kwargs)

    def test_it_starts_in_the_kinds_last_folder_else_home(self):
        self.save()
        self.assertEqual(self.asked[-1], ("Save Patch", Path.home() / "a.patch", "Patches (*.patch)"))
        folder = self.dir / "patches"
        folder.mkdir()
        self.answer = folder / "chosen.patch"
        self.assertEqual(self.save(), self.answer.resolve())
        self.answer = ""
        self.save()
        self.assertEqual(self.asked[-1][1], folder.resolve() / "a.patch")

    def test_it_saves_with_the_parent_as_origin(self):
        got = SignalRecorder(self.dialog, "saved")
        self.answer = self.dir / "out.patch"
        path = self.save()
        self.assertEqual(path.read_text(), "data\n")
        self.assertEqual(got.args(), [(path, self.parent)])

    def test_cancel_saves_nothing(self):
        got = SignalRecorder(self.dialog, "saved")
        self.assertIsNone(self.save())
        self.assertEqual(got.args(), [])
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_failed_write_is_shown_and_gives_none(self):
        self.answer = self.dir / "missing" / "out.patch"

        self.assertIsNone(self.save())
        [box] = self.prompts.asked
        self.assertIs(box.parent, self.parent)
        self.assertEqual((box.kind, box.title, box.options["warn"]),
                         ("tell", "Couldn't save", True))
        self.assertIn(str(self.answer), box.text)
        self.assertIn("No such file or directory", box.text)


    # ---- a chosen path that is a symlink (RZG-123) -----------------------------------

    def answer_link_box(self, button: str) -> list[str]:
        """Click ``button`` ("Replace" or "Cancel") on the next box; its text, once shown."""
        seen = []

        def click():
            box = QApplication.activeModalWidget()
            seen.append(box.text())
            [chosen] = [b for b in box.buttons() if b.text().replace("&", "") == button]
            seen.append(box.defaultButton().text().replace("&", ""))
            chosen.click()

        QTimer.singleShot(0, click)
        return seen

    def test_an_existing_link_names_its_target_and_cancel_keeps_it(self):
        self.dialog = SaveDialog(FileSaver(memory_settings()), Prompts())  # the real box
        self.dialog.ask_path = self.ask_path
        target = self.dir / "bashrc"
        target.write_text("keep\n")
        self.answer = self.dir / "a.patch"
        self.answer.symlink_to(target)
        seen = self.answer_link_box("Cancel")
        self.assertIsNone(self.save())
        self.assertEqual(seen[0], f"a.patch is a link to {target.resolve()}.\n\n"
                                  f"Saving writes {target.resolve()}, not the link.")
        self.assertEqual(seen[1], "Cancel")  # the default
        self.assertEqual(target.read_text(), "keep\n")
        self.assertIsNone(self.dialog.saver.folder("patch"))

    def test_replace_writes_the_target(self):
        target = self.dir / "real.patch"
        target.write_text("old\n")
        self.answer = self.dir / "a.patch"
        self.answer.symlink_to(target)
        self.prompts.answers = [True]
        self.assertEqual(self.save(), target.resolve())
        [box] = self.prompts.asked
        # Replace isn't destructive: the box is the warning, Cancel its default.
        self.assertEqual((box.kind, box.title, box.options["yes"], box.options["destructive"]),
                         ("confirm", "Save Patch", "Replace", False))
        self.assertEqual(target.read_text(), "data\n")
        self.assertTrue(self.answer.is_symlink())

    def test_a_dangling_link_asks_too(self):
        target = self.dir / "autostart" / "x.desktop"
        target.parent.mkdir()
        self.answer = self.dir / "a.patch"
        self.answer.symlink_to(target)
        self.assertIsNone(self.save())
        self.assertIn(f"is a link to {target.resolve()}", self.prompts.asked[0].text)
        self.assertFalse(target.exists())

    def test_a_plain_file_or_a_folder_link_on_the_path_doesnt_ask(self):
        real = self.dir / "real"
        real.mkdir()
        (self.dir / "linked").symlink_to(real)

        for answer in (self.dir / "plain.patch", self.dir / "linked" / "in.patch"):
            self.answer = answer
            self.assertIsNotNone(self.save())

        self.assertEqual(self.prompts.asked, [])
        self.assertEqual((real / "in.patch").read_text(), "data\n")
