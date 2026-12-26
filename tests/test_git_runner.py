"""The git runner: the one way git is started, and the decoding policy (spec §4.1,
"One git runner" and "Output decoding", RZG-135)."""

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from rzgit.git import git_runner
from rzgit.git.git_runner import (
    MESSAGE_LIMIT,
    GitError,
    StopHandle,
    decode,
    display_text,
    run,
    run_limited,
    start,
    stream_decoder,
    stream_records,
)
from tests.support import KILLED, POPEN, TERMINATED, not_on_windows, remove_tree

ENV = {**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}
# A background job's process id, as the system knows it: Git for Windows' sh has its own.
PID = "$(cat /proc/$!/winpid)" if sys.platform == "win32" else "$!"
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"  # git hash-object of nothing


class _Chunks(io.RawIOBase):
    """A pipe that hands out ``size`` bytes per read, as git's may."""

    def __init__(self, data: bytes, size: int):
        self._data, self._size = data, size

    def read1(self, _n: int = -1) -> bytes:
        chunk, self._data = self._data[:self._size], self._data[self._size:]
        return chunk


class _Proc:
    """Enough of a Popen for ``stream_records``."""

    def __init__(self, out: bytes, *, code: int = 0, err: bytes = b"", size: int = 3):
        self.args = ["git", "log"]
        self.stdout, self.stderr = _Chunks(out, size), io.BytesIO(err)
        self.returncode: int | None = None
        self._code = code
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self):
        self.returncode = self._code
        return self._code

    def kill(self):
        self.killed = True
        self._code = -9


class StartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, self.tmp)

    def test_a_missing_folder_is_a_git_error(self):
        missing = Path(self.tmp) / "gone"

        with self.assertRaises(GitError) as caught:
            start(missing, ("status",), env=ENV)

        self.assertIn(f"Can't run git in {missing}", str(caught.exception))
        self.assertIsNone(caught.exception.returncode)

    def test_stdin_is_closed_without_input(self):
        out = run(self.tmp, ("hash-object", "--stdin"), env=ENV)  # reads nothing, at once
        self.assertEqual(out.decode().strip(), EMPTY_BLOB)

    def test_input_is_written_as_it_is(self):
        out = run(self.tmp, ("hash-object", "--stdin"), env=ENV, input=b"caf\xe9\n")
        blob = subprocess.run(["git", "hash-object", "--stdin"], input=b"caf\xe9\n",
                              capture_output=True, check=True).stdout
        self.assertEqual(out, blob)

    def test_merged_stderr(self):
        proc = start(self.tmp, ("no-such-command",), env=ENV, merge_stderr=True)
        out, err = proc.communicate()
        self.assertIsNone(err)
        self.assertIn(b"no-such-command", out)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_no_console_window_and_git_by_its_whole_path(self):
        with mock.patch(POPEN) as popen:
            start(self.tmp, ("status",), env=ENV)

        self.assertEqual(popen.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertTrue(os.path.isabs(popen.call_args.args[0][0]))

    @not_on_windows("a job, not a session")
    def test_a_session_of_its_own(self):
        proc = start(self.tmp, ("hash-object", "--stdin"), env=ENV, input=True,
                     new_session=True)  # waits for its input meanwhile

        try:
            self.assertEqual(os.getpgid(proc.pid), proc.pid)  # os.killpg reaches all it starts
            self.assertNotEqual(os.getpgid(proc.pid), os.getpgid(0))
        finally:
            proc.communicate(b"")

    def test_a_failure_carries_gits_error_and_code(self):
        with self.assertRaises(GitError) as caught:
            run(self.tmp, ("rev-parse", "HEAD"), env=ENV)

        self.assertIn("not a git repository", str(caught.exception))
        self.assertEqual(caught.exception.returncode, 128)

    def test_ok_codes(self):
        out = run(self.tmp, ("config", "--file", "none", "--get", "a.b"), env=ENV,
                  ok_codes=(0, 1))
        self.assertEqual(out, b"")


class StopHandleTests(unittest.TestCase):
    """RZG-168: a git that hasn't printed yet is killed from another thread."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, self.tmp)

    def waiting_git(self, stop):
        """A git that prints nothing until its stdin closes, which it never does here:
        as a log still sorting the history before its first record."""
        proc = start(self.tmp, ("hash-object", "--stdin"), env=ENV, input=True, stop=stop)
        self.addCleanup(proc.stdin.close)
        # Should the kill fail, git ends normally after a while: the test fails, not hangs.
        safety = threading.Timer(10, proc.stdin.close)
        safety.start()
        self.addCleanup(safety.cancel)
        return proc

    def test_kill_ends_a_blocked_read_at_once(self):
        stop = StopHandle()
        proc = self.waiting_git(stop)
        killer = threading.Timer(0.2, stop.kill)
        killer.start()
        self.addCleanup(killer.cancel)
        began = time.monotonic()

        with self.assertRaises(GitError):  # killed: no clean end
            list(stream_records(proc, 1))

        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(proc.returncode, KILLED)
        self.assertTrue(stop.killed)

    def test_killed_before_git_starts_kills_it_as_it_starts(self):
        stop = StopHandle()
        stop.kill()
        proc = self.waiting_git(stop)
        self.assertEqual(proc.wait(5), KILLED)

    def test_killing_a_finished_git_does_nothing(self):
        stop = StopHandle()
        proc = start(self.tmp, ("hash-object", "--stdin"), env=ENV, stop=stop)  # ends at once
        out, _err = proc.communicate()  # reaped
        self.assertEqual(out.decode().strip(), EMPTY_BLOB)
        stop.kill()  # no signal sent
        self.assertEqual(proc.returncode, 0)


class GroupStopTests(unittest.TestCase):
    """RZG-174: a git started in a session of its own (a network command) is stopped
    with its whole process group, by SIGTERM, so git cleans up and its helpers end."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, self.tmp)

    def helper_git(self, stop):
        """A git with a helper it can't clean up itself: git kills a shell alias's own
        child as it exits, so the helper is that child's background job, as the
        processes an ssh starts would be. It prints the helper's pid, then waits."""
        proc = start(self.tmp, ("-c", f"alias.wait=!sh -c 'sleep 30 & echo {PID}; wait'", "wait"),
                     env=ENV, new_session=True, stop=stop)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(_kill_group, proc)  # whatever a failing test left running
        return proc

    def test_kill_stops_git_and_its_helper(self):
        stop = StopHandle()
        proc = self.helper_git(stop)
        helper = int(proc.stdout.readline())
        stop.kill()
        self.assertEqual(proc.wait(5), TERMINATED)
        deadline = time.monotonic() + 5

        while not _ended(helper) and time.monotonic() < deadline:
            time.sleep(0.01)

        self.assertTrue(_ended(helper))  # the group got it, not git alone

    def test_killed_before_it_starts_stops_it_as_it_starts(self):
        stop = StopHandle()
        stop.kill()
        proc = self.helper_git(stop)
        self.assertEqual(proc.wait(5), TERMINATED)

    @not_on_windows("a job, not a group")
    def test_a_reaped_git_s_group_gets_no_signal(self):
        """Its group id may be another process's by now."""
        stop = StopHandle()
        proc = start(self.tmp, ("--version",), env=ENV, new_session=True, stop=stop)
        proc.communicate()  # reaped

        with mock.patch.object(git_runner.os, "killpg") as killpg:
            stop.kill()

        killpg.assert_not_called()
        self.assertTrue(stop.killed)


def _kill_group(proc):
    if sys.platform == "win32":
        proc.kill()
        return

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


def _ended(pid):
    """Whether ``pid`` no longer runs (gone, or a zombie no one reaped yet)."""
    if sys.platform == "win32":
        listed = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/nh"], capture_output=True)
        return str(pid).encode() not in listed.stdout

    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1].startswith("Z")
    except (FileNotFoundError, IndexError):
        return True


class RunLimitedTests(unittest.TestCase):
    """Reading stops at the limit and git is killed (RZG-125)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(remove_tree, self.tmp)
        run(self.tmp, ("init", "-q"), env=ENV)
        big = Path(self.tmp) / "big"
        big.write_bytes((b"x" * 99 + b"\n") * 50_000)  # 5 MB
        self.blob = run(self.tmp, ("hash-object", "-w", "big"), env=ENV).decode().strip()
        self.started = []
        real = git_runner.start

        def start_and_keep(*args, **kwargs):
            proc = real(*args, **kwargs)
            self.started.append(proc)
            return proc

        patch = mock.patch.object(git_runner, "start", start_and_keep)
        patch.start()
        self.addCleanup(patch.stop)

    def test_under_the_limit_the_whole_output(self):
        args = ("cat-file", "blob", self.blob)
        self.assertEqual(run_limited(self.tmp, args, env=ENV, limit=5_000_000),
                         run(self.tmp, args, env=ENV))

    def test_over_the_limit_none_and_git_is_killed(self):
        out = run_limited(self.tmp, ("cat-file", "blob", self.blob), env=ENV, limit=100_000)
        self.assertIsNone(out)
        proc, = self.started
        self.assertEqual(proc.returncode, KILLED)  # killed mid-write, and reaped
        self.assertTrue(proc.stdout.closed and (proc.stderr is None or proc.stderr.closed))

    def test_a_long_error_cant_stall_it(self):
        # 100 KB of stderr fills its pipe: read only stdout, and git would wait for ever.
        paths = [f"missing-{n}" for n in range(2000)]  # a command line Windows allows

        with self.assertRaises(GitError) as caught:
            run_limited(self.tmp, ("ls-files", "--error-unmatch", *paths), env=ENV, limit=1000)

        self.assertEqual(caught.exception.returncode, 1)
        self.assertTrue(str(caught.exception).startswith("error: pathspec 'missing-0'"))
        self.assertLessEqual(len(str(caught.exception)), MESSAGE_LIMIT)

    def test_ok_codes(self):
        args = ("config", "--file", "none", "--get", "a.b")
        self.assertEqual(run_limited(self.tmp, args, env=ENV, limit=10, ok_codes=(0, 1)), b"")


class DecodingTests(unittest.TestCase):
    """surrogateescape for what goes back to git, replace for what is only shown."""

    def test_decode_keeps_every_byte(self):
        text = decode(b"caf\xe9\r\nok")
        self.assertEqual(text, "caf\udce9\nok")
        self.assertEqual(text.encode("utf-8", "surrogateescape"), b"caf\xe9\nok")

    def test_display_text_shows_a_stray_byte_as_replacement_and_cuts(self):
        self.assertEqual(display_text("caf\udce9"), "caf�")
        self.assertEqual(display_text("x" * 5, limit=3), "xx…")

    def test_stream_decoders_join_a_character_split_across_chunks(self):
        raw = "é".encode()
        decoder = stream_decoder()
        self.assertEqual(decoder.decode(raw[:1]) + decoder.decode(raw[1:]), "é")
        self.assertEqual(stream_decoder().decode(b"\xe9", final=True), "\udce9")
        self.assertEqual(stream_decoder(display=True).decode(b"\xe9", final=True), "�")


class StreamRecordsTests(unittest.TestCase):
    def test_records_across_chunks(self):
        out = "a\0é1\0b\0é2\0".encode()
        proc = _Proc(out, size=3)  # splits fields, separators and "é"
        self.assertEqual(list(stream_records(proc, 2)), [["a", "é1"], ["b", "é2"]])

    def test_a_stray_byte_goes_back_to_git_exactly(self):
        (record,) = stream_records(_Proc(b"caf\xe9\0x\0"), 2)
        self.assertEqual(record[0].encode("utf-8", "surrogateescape"), b"caf\xe9")

    def test_a_record_cut_short_is_an_error(self):
        with self.assertRaisesRegex(GitError, "git log output: a record cut short"):
            list(stream_records(_Proc(b"a\0b\0c\0"), 2))

    def test_a_failing_git_raises_its_error(self):
        with self.assertRaises(GitError) as caught:
            list(stream_records(_Proc(b"", code=128, err=b"fatal: bad \xe9"), 2))

        self.assertEqual(str(caught.exception), "fatal: bad �")
        self.assertEqual(caught.exception.returncode, 128)

    def test_closing_early_kills_git(self):
        proc = _Proc(b"a\0b\0c\0d\0")
        records = stream_records(proc, 2)
        self.assertEqual(next(records), ["a", "b"])
        records.close()
        self.assertTrue(proc.killed)

    def test_a_long_error_is_cut(self):
        with self.assertRaises(GitError) as caught:
            list(stream_records(_Proc(b"", code=1, err=b"e" * (MESSAGE_LIMIT + 10)), 2))

        self.assertEqual(len(str(caught.exception)), MESSAGE_LIMIT)
