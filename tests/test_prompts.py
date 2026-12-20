"""Prompts, the one way the app asks or tells the user something (spec §8, RZG-141):
the real boxes, answered by clicking them."""

import unittest

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QLineEdit,
                               QMessageBox, QWidget)

from rzgit.ui.widgets.message_box import ButtonRole, Prompts
from tests.support import qt_app

_Button = QMessageBox.StandardButton


def answer_later(act) -> None:
    """Run ``act(box)`` on the next modal box, then close it whatever happens."""
    def run():
        box = QApplication.activeModalWidget()

        try:
            act(box)
        finally:
            if box is not None and box.isVisible():
                box.reject()  # never leave the test waiting on a box

    QTimer.singleShot(0, run)


def labels(box: QMessageBox) -> list[str]:
    return [b.text().replace("&", "") for b in box.buttons()]


def click(box: QMessageBox, label: str) -> None:
    next(b for b in box.buttons() if b.text().replace("&", "") == label).click()


class PromptsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.prompts = Prompts()
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.seen = {}

    def look(self, box, then=None):
        """Note what ``box`` shows, then click ``then`` (a label) if given."""
        self.seen.update(
            title=box.windowTitle(), text=box.text(), info=box.informativeText(),
            icon=box.icon(), labels=labels(box), parent=box.parent(),
            default=box.defaultButton().text().replace("&", "") if box.defaultButton() else None,
            roles={b.text().replace("&", ""): box.buttonRole(b) for b in box.buttons()})

        if then is not None:
            click(box, then)

    # ---- ask --------------------------------------------------------------------

    def test_ask_returns_the_label_clicked_and_defaults_to_cancel(self):
        buttons = [("Stash", ButtonRole.AcceptRole), ("Bring", ButtonRole.AcceptRole)]
        answer_later(lambda box: self.look(box, "Bring"))
        self.assertEqual(self.prompts.ask(self.window, "T", "Text", "More", buttons), "Bring")
        self.assertEqual({k: self.seen[k] for k in ("title", "text", "info", "default")},
                         {"title": "T", "text": "Text", "info": "More", "default": "Cancel"})
        self.assertCountEqual(self.seen["labels"], ["Stash", "Bring", "Cancel"])
        self.assertIs(self.seen["icon"], QMessageBox.Icon.Question)
        self.assertIs(self.seen["parent"], self.window)

    def test_ask_s_default_names_a_button_and_cancel_gives_none(self):
        buttons = [("Merge", ButtonRole.AcceptRole)]
        answer_later(lambda box: self.look(box, "Cancel"))
        self.assertIsNone(self.prompts.ask(self.window, "T", "Text", buttons=buttons,
                                           default="Merge"))
        self.assertEqual(self.seen["default"], "Merge")
        answer_later(lambda box: box.reject())  # Escape
        self.assertIsNone(self.prompts.ask(self.window, "T", "Text", buttons=buttons,
                                           default="Merge"))

    def test_ask_greys_out_the_disabled_buttons(self):  # RZG-180
        buttons = [("Stash", ButtonRole.AcceptRole), ("Bring", ButtonRole.AcceptRole)]
        enabled = {}

        def act(box):
            enabled.update({b.text().replace("&", ""): b.isEnabled() for b in box.buttons()})
            click(box, "Bring")  # a disabled button ignores the click

        answer_later(act)
        self.assertIsNone(self.prompts.ask(self.window, "T", "Text", buttons=buttons,
                                           default="Stash", disabled=("Bring",)))
        self.assertEqual(enabled, {"Stash": True, "Bring": False, "Cancel": True})

    def test_ask_with_warn_shows_a_warning(self):
        answer_later(self.look)
        self.prompts.ask(self.window, "T", "Text", warn=True)
        self.assertIs(self.seen["icon"], QMessageBox.Icon.Warning)
        self.assertEqual(self.seen["labels"], ["Cancel"])

    # ---- confirm ----------------------------------------------------------------

    def test_confirm_is_a_destructive_warning_with_cancel_the_default(self):
        answer_later(lambda box: self.look(box, "Drop"))
        self.assertTrue(self.prompts.confirm(self.window, "T", "Drop it?", "Lost.", yes="Drop"))
        self.assertEqual((self.seen["default"], self.seen["info"]), ("Cancel", "Lost."))
        self.assertIs(self.seen["icon"], QMessageBox.Icon.Warning)
        self.assertIs(self.seen["roles"]["Drop"], ButtonRole.DestructiveRole)
        answer_later(lambda box: box.defaultButton().click())
        self.assertFalse(self.prompts.confirm(self.window, "T", "Drop it?", yes="Drop"))
        answer_later(lambda box: box.reject())
        self.assertFalse(self.prompts.confirm(self.window, "T", "Drop it?", yes="Drop"))

    def test_confirm_that_isn_t_destructive_accepts(self):
        answer_later(lambda box: self.look(box, "Trust and Open"))
        self.assertTrue(self.prompts.confirm(self.window, "T", "Open?", yes="Trust and Open",
                                             destructive=False))
        self.assertIs(self.seen["roles"]["Trust and Open"], ButtonRole.AcceptRole)
        self.assertEqual(self.seen["default"], "Cancel")

    def test_confirm_checked_has_an_unticked_checkbox_and_answers_both(self):  # RZG-181
        shown = {}

        def tick_then(label):
            def act(box):
                shown.update(text=box.checkBox().text(), ticked=box.checkBox().isChecked())
                self.look(box)
                box.checkBox().setChecked(True)
                click(box, label)

            return act

        answer_later(tick_then("Delete"))
        self.assertEqual(self.prompts.confirm_checked(self.window, "T", "Delete x?",
                                                      yes="Delete", check="Also there"),
                         (True, True))
        self.assertEqual(shown, {"text": "Also there", "ticked": False})
        self.assertEqual((self.seen["default"], sorted(self.seen["labels"])),
                         ("Cancel", ["Cancel", "Delete"]))
        answer_later(tick_then("Cancel"))
        self.assertEqual(self.prompts.confirm_checked(self.window, "T", "Delete x?",
                                                      yes="Delete", check="Also there"),
                         (False, True))
        answer_later(lambda box: click(box, "Delete"))
        self.assertEqual(self.prompts.confirm_checked(self.window, "T", "Delete x?",
                                                      yes="Delete", check="Also there"),
                         (True, False))

    def test_a_box_without_check_has_no_checkbox(self):
        answer_later(lambda box: self.seen.update(check=box.checkBox()))
        self.prompts.confirm(self.window, "T", "Drop it?", yes="Drop")
        self.assertIsNone(self.seen["check"])

    # ---- tell and error -------------------------------------------------------------

    def test_tell_has_only_ok_with_an_information_or_warning_icon(self):
        for warn, icon in ((False, QMessageBox.Icon.Information),
                           (True, QMessageBox.Icon.Warning)):
            with self.subTest(warn=warn):
                answer_later(self.look)
                self.assertIsNone(self.prompts.tell(self.window, "T", "Done.", "Info",
                                                    warn=warn))
                self.assertEqual(self.seen["labels"], ["OK"])
                self.assertEqual(self.seen["info"], "Info")
                self.assertIs(self.seen["icon"], icon)

    def test_a_short_error_has_no_details(self):
        answer_later(lambda box: self.seen.update(text=box.text(), details=box.detailedText(),
                                                  icon=box.icon()))
        self.prompts.error(self.window, "Git error", "fatal: short")
        self.assertEqual(self.seen, {"text": "fatal: short", "details": "",
                                     "icon": QMessageBox.Icon.Warning})

    def test_every_box_is_freed(self):
        answer_later(lambda box: box.reject())
        self.prompts.confirm(self.window, "T", "Text", yes="Go")
        answer_later(lambda box: box.button(_Button.Ok).click())
        self.prompts.tell(self.window, "T", "Text")
        answer_later(lambda dialog: dialog.reject())
        self.prompts.ask_line(self.window, "T", "Name:")
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual([w for w in self.window.findChildren(QDialog)
                          if shiboken6.isValid(w)], [])

    # ---- ask_line ---------------------------------------------------------------

    def test_ask_line_strips_and_reports_the_check(self):
        def fill(dialog):
            self.seen["checked"] = dialog.findChild(QCheckBox).isChecked()
            self.seen["title"] = dialog.windowTitle()
            dialog.findChild(QLineEdit).setText("  topic  ")
            dialog.findChild(QCheckBox).setChecked(False)
            dialog.accept()

        answer_later(fill)
        self.assertEqual(self.prompts.ask_line(self.window, "New", "Name:",
                                               check=("Switch to it", True)), ("topic", False))
        self.assertEqual(self.seen, {"checked": True, "title": "New"})

    def test_ask_line_without_a_check_and_cancelled(self):
        def fill(dialog):
            self.seen["boxes"] = dialog.findChildren(QCheckBox)
            self.seen["text"] = dialog.findChild(QLineEdit).text()
            dialog.accept()

        answer_later(fill)
        self.assertEqual(self.prompts.ask_line(self.window, "Rename", "Name:", "old"),
                         ("old", False))
        self.assertEqual(self.seen, {"boxes": [], "text": "old"})
        answer_later(lambda dialog: dialog.reject())
        self.assertIsNone(self.prompts.ask_line(self.window, "Rename", "Name:", "old"))

    def ok_button(self, dialog) -> QWidget:
        return dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)

    def test_a_required_line_cannot_be_blank_and_ok_has_its_label(self):
        def look(dialog):
            ok = self.ok_button(dialog)
            self.seen["label"] = ok.text()
            self.seen["empty"] = ok.isEnabled()
            dialog.findChild(QLineEdit).setText("   ")
            self.seen["blank"] = ok.isEnabled()
            dialog.findChild(QLineEdit).setText("x")
            self.seen["filled"] = ok.isEnabled()
            dialog.reject()

        answer_later(look)
        self.assertIsNone(self.prompts.ask_line(self.window, "Save", "Name:", ok="Save"))
        self.assertEqual(self.seen, {"label": "Save", "empty": False, "blank": False,
                                     "filled": True})

    def test_a_line_that_isn_t_required_may_be_blank(self):
        def accept_empty(dialog):
            self.seen["enabled"] = self.ok_button(dialog).isEnabled()
            dialog.accept()

        answer_later(accept_empty)
        self.assertEqual(self.prompts.ask_line(self.window, "Stash", "Message:",
                                               check=("Untracked", True), required=False),
                         ("", True))
        self.assertTrue(self.seen["enabled"])
