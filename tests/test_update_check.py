"""Whether the running RZGit is the newest version (ARCHITECTURE §11, RZG-182): the
comparison, the worker side against a checkout laid out as RZGit's with a bare origin,
and UpdateCheck's answers."""

import tempfile
import unittest
from pathlib import Path

from rzgit.core.update_check import (VERSION_FILE, Status, UpdateCheck, UpdateState, compare,
                                     read_latest, version_in, version_key)
from rzgit.git.repo import GitError, StopHandle
from tests.support import SignalRecorder, clone_repo, commit_file, git, make_repo, qt_app, wait_until


class VersionTests(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertEqual(version_key("0.10.2"), (0, 10, 2))
        self.assertGreater(version_key("0.10.0"), version_key("0.9.0"))
        self.assertIsNone(version_key("0.4.0rc1"))
        self.assertIsNone(version_key(""))

    def test_the_answer_for_each_pair(self):
        self.assertIs(compare("0.4.0", "0.4.0"), Status.NEWEST)
        self.assertIs(compare("0.5.0", "0.4.9"), Status.NEWEST)  # ahead: not pushed yet
        self.assertIs(compare("0.9.0", "0.10.0"), Status.BEHIND)
        self.assertIs(compare("0.4.0", "dev"), Status.UNKNOWN)

    def test_ahead_is_newer_than_origin(self):
        self.assertTrue(UpdateState(Status.NEWEST, "0.5.0", "0.4.0").ahead)
        self.assertFalse(UpdateState(Status.NEWEST, "0.4.0", "0.4.0").ahead)
        self.assertFalse(UpdateState(Status.UNKNOWN, "0.4.0", None).ahead)

    def test_the_version_a_module_sets(self):
        self.assertEqual(version_in('"""Doc."""\n\n__version__ = "0.4.0"\n'), "0.4.0")
        self.assertIsNone(version_in('VERSION = "1"\n'))


def write_version(repo: Path, version: str, message: str = "version") -> None:
    (repo / VERSION_FILE).parent.mkdir(parents=True, exist_ok=True)
    commit_file(repo, VERSION_FILE, f'"""RZGit."""\n\n__version__ = "{version}"\n', message)


class Checkout:
    """A mixin: ``self.checkout``, a clone laid out as RZGit's (``src/rzgit/__init__.py``)
    of a bare ``origin`` at ``version``; ``self.module``, its VERSION_FILE;
    ``self.publish(v)`` puts ``v`` on origin/main from another clone."""

    def make_checkout(self, version="0.4.0"):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tmp = Path(folder.name)
        seed = make_repo(tmp / "seed")
        write_version(seed, version)
        git(tmp, "clone", "-q", "--bare", str(seed), "origin.git")
        self.checkout = clone_repo(tmp / "origin.git", tmp / "rzgit")
        self.module = self.checkout / VERSION_FILE
        self.other = clone_repo(tmp / "origin.git", tmp / "other")

    def publish(self, version):
        write_version(self.other, version, f"v{version}")
        git(self.other, "push", "-q", "origin", "main")


class ReadLatestTests(Checkout, unittest.TestCase):
    def setUp(self):
        self.make_checkout()

    def test_it_fetches_main_and_reads_its_version(self):
        self.publish("0.5.0")
        self.assertEqual(read_latest(self.module, StopHandle()), "0.5.0")
        self.assertEqual(git(self.checkout, "rev-parse", "origin/main"),
                         git(self.other, "rev-parse", "HEAD"))  # as a Fetch of main
        self.assertEqual(self.module.read_text().count("0.4.0"), 1)  # the work tree: untouched
        self.assertFalse((self.checkout / ".git" / "FETCH_HEAD").exists())

    def test_a_module_that_isnt_the_checkouts_has_no_answer(self):
        copy = self.checkout / "build" / "lib" / "rzgit" / "__init__.py"
        copy.parent.mkdir(parents=True)
        copy.write_text('__version__ = "0.4.0"\n')
        self.assertIsNone(read_latest(copy, StopHandle()))

    def test_a_fetch_that_fails_raises(self):
        git(self.checkout, "remote", "set-url", "origin", str(self.checkout.parent / "nowhere"))

        with self.assertRaises(GitError):
            read_latest(self.module, StopHandle())

    def test_outside_a_git_checkout_it_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder) / "rzgit" / "__init__.py"
            module.parent.mkdir()
            module.write_text('__version__ = "0.4.0"\n')

            with self.assertRaises(GitError):
                read_latest(module, StopHandle())

    def test_a_fetch_that_takes_too_long_is_stopped(self):
        # A remote whose upload-pack hangs: the time limit ends it.
        git(self.checkout, "config", "remote.origin.uploadpack", "sleep 30; git-upload-pack")

        with self.assertRaises(GitError) as raised:
            read_latest(self.module, StopHandle(), timeout=0.5)

        self.assertIn("took over 0.5 s", str(raised.exception))


class UpdateCheckTests(Checkout, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        qt_app()

    def setUp(self):
        self.make_checkout()

    def check(self, running="0.4.0", **options):
        updates = UpdateCheck(running, self.module, **options)
        self.addCleanup(updates.shutdown)
        rec = SignalRecorder(updates, "changed")
        return updates, rec

    def answer(self, updates, rec, count=1):
        wait_until(lambda: len(rec.values("changed")) >= count, 30, "the check's answer")
        return updates.state

    def test_nothing_runs_until_it_starts(self):
        updates, rec = self.check()
        self.assertEqual(updates.state, UpdateState(running="0.4.0"))
        qt_app().processEvents()
        self.assertEqual(rec.values("changed"), [])

    def test_the_same_version_is_the_newest(self):
        updates, rec = self.check()
        updates.start()
        state = self.answer(updates, rec)
        self.assertEqual((state.status, state.running, state.latest), (Status.NEWEST, "0.4.0",
                                                                       "0.4.0"))
        self.assertIsNotNone(state.checked)

    def test_a_newer_one_on_origin_is_behind_and_the_running_one_is_compared(self):
        self.publish("0.6.0")
        write_version(self.checkout, "0.9.0")  # the checkout's file moved: not what runs
        updates, rec = self.check("0.4.0")
        updates.start()
        state = self.answer(updates, rec)
        self.assertEqual((state.status, state.latest), (Status.BEHIND, "0.6.0"))

    def test_running_ahead_of_origin_is_the_newest(self):
        updates, rec = self.check("0.5.0")
        updates.start()
        state = self.answer(updates, rec)
        self.assertEqual(state.status, Status.NEWEST)
        self.assertTrue(state.ahead)

    def test_a_failed_check_has_no_answer_and_drops_the_last(self):
        updates, rec = self.check()
        updates.start()
        self.assertIs(self.answer(updates, rec).status, Status.NEWEST)
        git(self.checkout, "remote", "set-url", "origin", str(self.checkout.parent / "nowhere"))
        updates.check()
        state = self.answer(updates, rec, 2)
        self.assertEqual((state.status, state.latest), (Status.UNKNOWN, None))

    def test_it_checks_again_on_its_timer_and_one_at_a_time(self):
        updates, rec = self.check(interval_ms=200)
        updates.start()
        updates.check()  # one is running: nothing more
        self.answer(updates, rec)
        self.publish("0.7.0")
        state = self.answer(updates, rec, 2)  # the timer's
        self.assertIs(state.status, Status.BEHIND)

    def test_after_shutdown_nothing_comes(self):
        updates, rec = self.check()
        updates.start()
        updates.shutdown()
        qt_app().processEvents()
        self.assertEqual(rec.values("changed"), [])


if __name__ == "__main__":
    unittest.main()
