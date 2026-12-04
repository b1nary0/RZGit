"""TrustGate: a repository opens only if the user trusts it, on every route
(spec §4.1, RZG-122)."""

from __future__ import annotations

import itertools
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from rzgit.core.app_settings import AppSettings
from rzgit.core.column_prefs import ColumnPrefs
from rzgit.core.commit_drafts import CommitDrafts
from rzgit.core.recent_repos import RecentRepos
from rzgit.core.repo_session import RepoSession
from rzgit.core.sort_prefs import SortPrefs
from rzgit.core.trust_gate import TrustGate, TrustRequest
from rzgit.git import repo as repo_module
from rzgit.git.repo import GitError, Repo, canonical_path
from rzgit.git.repo_trust import Risk
from rzgit.ui.app_windows import AppWindows
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.theme.app_theme import LIGHT_THEME
from rzgit.ui.trust_dialog import TrustDialog
from rzgit.ui.widgets.message_box import MessageBox
from tests.support import SignalRecorder, commit_file, git, make_repo, qt_app, wait_idle

OTHER_OWNER = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}


class Asker:
    """An ``ask`` that answers ``answer`` and keeps what it was asked."""

    def __init__(self, answer: bool):
        self.answer = answer
        self.requests: list[TrustRequest] = []

    def __call__(self, request: TrustRequest) -> bool:
        self.requests.append(request)
        return self.answer


class GateCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        # The process-wide list of allowed folders, empty for each test.
        patcher = mock.patch.object(repo_module, "_safe_directories", [])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = AppSettings(self.tmp / "settings.ini")
        self.clean = make_repo(self.tmp / "clean")
        commit_file(self.clean, "a.txt", "a\n", "a")
        self.risky = make_repo(self.tmp / "risky")
        commit_file(self.risky, "a.txt", "a\n", "a")
        git(self.risky, "config", "core.sshCommand", "./ssh")

    def common(self, path: Path) -> str:
        return str(canonical_path(Repo(path).common_dir))


class TrustGateTest(GateCase):
    def test_a_clean_repository_is_trusted_silently(self):
        ask = Asker(False)
        repo = TrustGate(self.settings).repo(self.clean, ask)
        self.assertEqual(repo.root, self.clean)
        self.assertEqual(ask.requests, [])
        self.assertEqual(self.settings.trusted_repos, [self.common(self.clean)])

    def test_a_risky_repository_asks_with_its_risks(self):
        ask = Asker(True)
        repo = TrustGate(self.settings).repo(self.risky, ask)
        self.assertEqual(repo.root, self.risky)
        self.assertEqual(ask.requests, [TrustRequest(
            self.risky, (Risk("core.sshcommand = ./ssh (.git/config)"),))])
        self.assertEqual(self.settings.trusted_repos, [self.common(self.risky)])

    def test_cancel_opens_nothing_and_trusts_nothing(self):
        gate = TrustGate(self.settings)
        self.assertIsNone(gate.repo(self.risky, Asker(False)))
        self.assertEqual(self.settings.trusted_repos, [])

        ask = Asker(True)  # asked again next time
        gate.repo(self.risky, ask)
        self.assertEqual(len(ask.requests), 1)

    def test_with_no_ask_a_risky_repository_is_refused(self):
        self.assertIsNone(TrustGate(self.settings).repo(self.risky, None))
        self.assertIsNotNone(TrustGate(self.settings).repo(self.clean, None))

    def test_a_trusted_repository_is_not_asked_about_again(self):
        TrustGate(self.settings).repo(self.risky, Asker(True))
        ask = Asker(False)
        self.assertIsNotNone(TrustGate(self.settings).repo(self.risky, ask))  # a new run
        self.assertEqual(ask.requests, [])

    def test_a_risk_added_after_a_clean_first_open_is_not_asked_about(self):
        """Old repositories are checked like new ones, once (the Decisions)."""
        gate = TrustGate(self.settings)
        gate.repo(self.clean, None)
        git(self.clean, "config", "core.pager", "./p")
        self.assertIsNotNone(gate.repo(self.clean, None))

    def test_every_worktree_of_a_trusted_repository_is_trusted(self):
        linked = self.tmp / "linked"
        git(self.risky, "worktree", "add", "-q", "-b", "side", str(linked))
        gate = TrustGate(self.settings)
        gate.repo(self.risky, Asker(True))
        ask = Asker(False)
        self.assertEqual(gate.repo(linked, ask).root, linked)
        self.assertEqual(ask.requests, [])

    def test_a_folder_that_isnt_a_repository_raises_as_before(self):
        (self.tmp / "plain").mkdir()

        with self.assertRaises(GitError):
            TrustGate(self.settings).repo(self.tmp / "plain", Asker(True))

    def test_check_asks_about_a_repo_already_read(self):
        ask = Asker(False)
        self.assertFalse(TrustGate(self.settings).check(Repo(self.risky), ask))
        self.assertEqual(len(ask.requests), 1)

    def test_a_trust_list_that_isnt_json_trusts_nothing(self):
        self.settings._settings.setValue("trust/repos", "{not json")
        self.assertEqual(self.settings.trusted_repos, [])


class OtherOwnerTest(GateCase):
    def test_git_refuses_it_without_trust(self):
        with mock.patch.dict(os.environ, OTHER_OWNER):
            with self.assertRaises(GitError) as caught:
                Repo(self.clean)

        self.assertEqual(repo_module.ownership_refusal(caught.exception), self.clean)

    def test_the_same_prompt_asks_and_yes_lets_git_in(self):
        ask = Asker(True)

        with mock.patch.dict(os.environ, OTHER_OWNER):
            repo = TrustGate(self.settings).repo(self.clean / "", ask)
            self.assertEqual(repo.head()[0], "main")  # later commands work too
            Repo(self.clean)

        self.assertEqual(ask.requests, [TrustRequest(self.clean, (), other_owner=True)])
        self.assertEqual(self.settings.safe_directories, [str(self.clean)])
        self.assertEqual(self.settings.trusted_repos, [self.common(self.clean)])

    def test_the_prompt_lists_what_the_folder_holds(self):
        ask = Asker(False)

        with mock.patch.dict(os.environ, OTHER_OWNER):
            self.assertIsNone(TrustGate(self.settings).repo(self.risky, ask))

        self.assertEqual(ask.requests[0].risks, (Risk("core.sshcommand = ./ssh (.git/config)"),))

    def test_no_leaves_git_refusing_it(self):
        with mock.patch.dict(os.environ, OTHER_OWNER):
            self.assertIsNone(TrustGate(self.settings).repo(self.clean, Asker(False)))

            with self.assertRaises(GitError):
                Repo(self.clean)

        self.assertEqual(self.settings.safe_directories, [])

    def test_a_trusted_folder_is_let_in_on_the_next_run(self):
        self.settings.safe_directories = [str(self.clean)]
        self.settings.trusted_repos = [self.common(self.clean)]
        TrustGate(self.settings)  # the app's start
        ask = Asker(False)

        with mock.patch.dict(os.environ, OTHER_OWNER):
            self.assertIsNotNone(TrustGate(self.settings).repo(self.clean, ask))

        self.assertEqual(ask.requests, [])


class SessionTest(GateCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def session(self, ask) -> RepoSession:
        session = RepoSession()
        session.trust_gate = TrustGate(self.settings)
        session.ask_trust = ask
        self.addCleanup(session.shutdown)
        return session

    def test_cancel_opens_nothing_and_shows_no_error(self):
        session = self.session(Asker(False))
        signals = SignalRecorder(session, "error_occurred", "repo_changed")
        self.assertFalse(session.open(self.risky))
        self.assertTrue(session.trust_declined)
        self.assertIsNone(session.repo)
        self.assertEqual(signals.events, [])

    def test_cancel_keeps_the_open_repository(self):
        session = self.session(Asker(False))
        session.open(self.clean)
        wait_idle(session)
        self.assertFalse(session.open(self.risky))
        self.assertEqual(session.repo.root, self.clean)

    def test_yes_opens_it(self):
        session = self.session(Asker(True))
        self.assertTrue(session.open(self.risky))
        self.assertFalse(session.trust_declined)
        wait_idle(session)
        self.assertEqual(session.repo.root, self.risky)

    def test_a_repo_already_read_is_checked_too(self):
        session = self.session(Asker(False))
        self.assertFalse(session.open(Repo(self.risky)))
        self.assertIsNone(session.repo)

    def test_without_a_gate_it_opens_as_before(self):
        session = RepoSession()
        self.addCleanup(session.shutdown)
        self.assertTrue(session.open(self.risky))
        wait_idle(session)


class RoutesTest(GateCase):
    """Every way a window opens a repository asks first."""

    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def setUp(self):
        super().setUp()
        self.windows = AppWindows(self.app, self.settings, ThemeManager(self.app, LIGHT_THEME),
                                  CommitDrafts(self.tmp / "drafts"), ColumnPrefs(), SortPrefs(),
                                  recent=RecentRepos(clock=itertools.count(1).__next__),
                                  layouts=SavedLayouts(self.settings))
        self.addCleanup(self.close_all)
        patcher = mock.patch.object(TrustDialog, "ask", side_effect=self.answer)
        self.dialog = patcher.start()
        self.addCleanup(patcher.stop)
        # An error box would wait for an answer: recorded instead, and checked none came.
        patcher = mock.patch.object(MessageBox, "error")
        self.errors = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: self.assertEqual(self.errors.call_args_list, []))
        self.trust = False

    def answer(self, parent, request):
        return self.trust

    def close_all(self):
        for window in self.windows.windows():
            window.close()

        self.windows.shutdown()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_windows_share_one_gate(self):
        one = self.windows.new_window()
        two = self.windows.new_window()
        self.assertIs(one.session.trust_gate, self.windows.gate)
        self.assertIs(two.session.trust_gate, self.windows.gate)

    def test_app_windows_open_asks(self):
        self.assertIsNone(self.windows.open(self.risky))
        self.assertEqual(self.windows.windows(), ())
        self.trust = True
        window = self.windows.open(self.risky)
        self.assertEqual(window.session.repo.root, self.risky)
        self.assertEqual(self.dialog.call_count, 2)

    def test_open_repo_asks_with_its_window(self):
        window = self.windows.open(self.clean)
        self.assertFalse(window.open_repo(self.risky))
        self.assertEqual(window.session.repo.root, self.clean)
        self.assertIs(self.dialog.call_args.args[0], window)
        self.trust = True
        self.assertTrue(window.open_repo(self.risky))
        self.assertEqual(window.session.repo.root, self.risky)

    def test_the_sessions_own_open_asks_with_its_window(self):
        """The command line, Recent and the Worktrees panel open through the session."""
        window = self.windows.new_window()
        self.assertFalse(window.session.open(self.risky))
        self.assertIs(self.dialog.call_args.args[0], window)

    def test_the_last_repository_says_it_wasnt_opened(self):
        self.settings.last_repo = str(self.risky)
        window = self.windows.new_window()
        window.open_last_repo()
        self.assertIsNone(window.session.repo)
        self.assertEqual(window.statusBar().currentMessage(),
                         f"Last repository not opened: {self.risky}")

    def test_open_repo_asks_about_another_users_folder(self):
        window = self.windows.open(self.clean)
        other = make_repo(self.tmp / "other")
        self.trust = True

        with mock.patch.dict(os.environ, OTHER_OWNER):
            self.assertTrue(window.open_repo(other))

        self.assertTrue(self.dialog.call_args.args[1].other_owner)
        self.assertEqual(window.session.repo.root, other)

    def test_open_in_window_asks(self):
        window = self.windows.open(self.clean)
        self.assertIsNone(window.open_in_window(self.risky))
        self.assertEqual(len(self.windows.windows()), 1)


class TrustDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = qt_app()

    def answer(self, click) -> tuple[bool, str]:
        """Show the dialog, answered by ``click(box)``: its answer and default button."""
        seen = []

        def press():
            box = next(w for w in QApplication.topLevelWidgets()
                       if isinstance(w, QMessageBox) and w.isVisible())
            seen.append(box.defaultButton().text())
            click(box)

        QTimer.singleShot(0, press)
        answer = TrustDialog.ask(None, TrustRequest(Path("/p"), (Risk("r"),)))
        return answer, seen[0]

    def test_cancel_is_the_default(self):
        self.assertEqual(self.answer(lambda box: box.defaultButton().click()), (False, "Cancel"))

    def test_escape_cancels(self):
        self.assertEqual(self.answer(lambda box: box.reject())[0], False)

    def test_trust_and_open_says_yes(self):
        def trust(box):
            next(b for b in box.buttons() if b.text() == "Trust and Open").click()

        self.assertEqual(self.answer(trust)[0], True)

    def test_the_text_lists_the_risks(self):
        request = TrustRequest(Path("/x/proj"), (Risk("hook post-checkout (h)"),))
        self.assertEqual(TrustDialog.text(request), (
            "proj's own settings can run programs when RZGit reads or changes it.\n\n"
            "Open it only if you trust where it came from.",
            "It has:\n• hook post-checkout (h)"))

    def test_another_owner_is_named(self):
        question, details = TrustDialog.text(TrustRequest(Path("/x/proj"), (), other_owner=True))
        self.assertTrue(question.startswith("The folder /x/proj belongs to another user."))
        self.assertEqual(details, "")

    def test_a_long_list_is_cut(self):
        risks = tuple(Risk(f"r{i}") for i in range(15))
        details = TrustDialog.text(TrustRequest(Path("/p"), risks))[1]
        self.assertTrue(details.endswith("• r11\n• … and 3 more"), details)


if __name__ == "__main__":
    unittest.main()
