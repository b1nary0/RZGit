"""The one way git is started, and the app's decoding policy (spec §4.1, "One git
runner" and "Output decoding", RZG-135).

Every git process starts in ``start()``; no other module calls ``subprocess``.
The caller passes the environment (``git_env.command_env`` or ``git_env.network_env``):
the runner knows how to start git, not what is safe for a repository. stdin is
closed unless a command passes input, so nothing can wait on a prompt.

**Decoding:** a cloned repository can hold any bytes in a file name, ref name,
author or message. Text that goes back to git (paths, ref names) keeps a byte
that isn't UTF-8 as a lone surrogate (``decode``); text only read goes through
``display_text``, as U+FFFD, cut at ``NAME_LIMIT`` (subjects, authors, emails) or
``MESSAGE_LIMIT`` (a full message), so one crafted commit can't make History
paint millions of characters. Ref names and paths are never cut. Diff content
keeps its own ``replace`` decoding. PySide drops a lone surrogate when a str
becomes a QString, so the UI keeps such text in a Qt role as an ``ExactText``,
and a signal carrying one is typed ``object``.

**On Windows** git is started by the full path found on the PATH, never from the current
folder (``program_path``), with no console window, and in a job of its own (``process_job``),
so a stop reaches the git behind the ``git.exe`` wrapper and whatever it started. Windows
can't ask a process with no console to end: a stop there is always a kill, which may leave a
lock file behind.
"""

from __future__ import annotations

import codecs
import contextlib
import io
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import IO, cast

from rzgit.git.program_path import find_program

if sys.platform == "win32":
    from rzgit.git.process_job import JobPopen

# The longest subject, author or email the app reads, and the longest message or
# error (spec §4.1, "Caps"): one crafted commit can't make History paint 10⁷ characters.
NAME_LIMIT = 1_000
MESSAGE_LIMIT = 100_000


class GitError(Exception):
    """Raised when a git command fails, or can't be run at all.

    ``returncode`` is git's exit code, or None when git never ran (for
    example, the repository folder no longer exists).
    """

    def __init__(self, message: str, returncode: int | None = None):
        super().__init__(message)
        self.returncode = returncode


class StopHandle:
    """The one way to stop a git that another thread reads (RZG-168, RZG-174):
    ``start`` hands it the process, and ``kill``, from any thread, stops it at once,
    or as soon as it starts. A read blocked on it then ends, as git's output does.

    How follows the start: git started in a session of its own (``new_session``, a
    network command) gets SIGTERM for its whole process group, so it removes its
    lock files and the ssh or https helper it started ends with it; any other git
    is killed alone (SIGKILL). On Windows either is killed with all it
    started. A git already reaped is left alone: its pid, and so
    its group's id, may be another process's by then. Plain Python."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._group = False
        self.killed = False

    def attach(self, proc: subprocess.Popen[bytes], group: bool = False) -> None:
        """``group``: ``proc`` leads a session of its own; stop the whole group."""
        with self._lock:
            self._proc, self._group = proc, group

            if self.killed:  # stopped before git started
                self._stop(proc)

    def kill(self) -> None:
        with self._lock:
            self.killed = True

            if self._proc is not None:
                self._stop(self._proc)

    def _stop(self, proc: subprocess.Popen[bytes]) -> None:
        if sys.platform == "win32" or not self._group:
            proc.kill()  # Popen skips a process it has already reaped
            return

        if proc.poll() is not None:  # ended and reaped: its group id may be reused
            return

        with contextlib.suppress(ProcessLookupError, PermissionError):  # gone meanwhile
            os.killpg(proc.pid, signal.SIGTERM)


def start(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
          input: bool = False, merge_stderr: bool = False,
          new_session: bool = False, stop: StopHandle | None = None,
          stderr: IO[bytes] | None = None) -> subprocess.Popen[bytes]:
    """Start ``git *args`` in ``cwd`` (None: the app's own folder) with ``env``.
    Its stdout is a pipe, read as bytes; its stderr a pipe too, or with
    ``merge_stderr`` part of stdout. stdin is closed unless ``input``: git can never wait on
    the app's terminal. ``new_session``: a session of its own, with no terminal to
    prompt on, so a ``stop`` reaches whatever it started. ``stop``: a handle that
    stops it from another thread (its whole group with ``new_session``). ``stderr``: a file
    for its stderr, instead of a pipe. Raises GitError if git can't start (a missing
    ``cwd``, no git installed)."""
    err = subprocess.STDOUT if merge_stderr else subprocess.PIPE if stderr is None else stderr
    stdin = subprocess.PIPE if input else subprocess.DEVNULL
    proc: subprocess.Popen[bytes]

    try:
        if sys.platform == "win32":
            if (program := find_program("git")) is None:
                raise GitError("Can't run git: it isn't on the PATH")

            proc = JobPopen([program, *args], cwd=cwd, env=dict(env), stdin=stdin,
                            stdout=subprocess.PIPE, stderr=err,
                            creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            proc = subprocess.Popen(["git", *args], cwd=cwd, env=dict(env), stdin=stdin,
                                    stdout=subprocess.PIPE, stderr=err,
                                    start_new_session=new_session)
    except OSError as exc:
        where = f" in {cwd}" if cwd is not None else ""
        raise GitError(f"Can't run git{where}: {exc.strerror or exc}") from exc

    if stop is not None:
        stop.attach(proc, group=new_session)

    return proc


def run(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
        ok_codes: Collection[int] = (0,), input: bytes | None = None) -> bytes:
    """git's output, exactly as written. ``input`` is written to its stdin.
    Raises GitError for an exit code not in ``ok_codes``, with git's error (or
    its output, if stderr says nothing)."""
    proc = start(cwd, args, env=env, input=input is not None)
    out, err = proc.communicate(input)
    _check(args, proc.returncode, out, err, ok_codes)
    return out


def run_limited(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
                limit: int, ok_codes: Collection[int] = (0,)) -> bytes | None:
    """As ``run``, or None once git's output passes ``limit`` bytes: then reading
    stops and git is killed, so a huge output (a text file just under git's 512 MiB
    binary threshold) never sits in memory (RZG-125). stdout and stderr are read
    together, so git can't wait on a full stderr pipe."""
    if sys.platform == "win32":  # it can't wait on two pipes: stderr goes to a file
        return _run_limited_windows(cwd, args, env=env, limit=limit, ok_codes=ok_codes)

    proc = start(cwd, args, env=env)
    assert proc.stdout is not None and proc.stderr is not None  # start() pipes both
    out: list[bytes] = []
    err: list[bytes] = []
    size = err_size = 0

    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, out)
            selector.register(proc.stderr, selectors.EVENT_READ, err)

            while selector.get_map():
                for key, _events in selector.select():
                    chunk = os.read(key.fd, 1 << 16)

                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif key.data is out:
                        size += len(chunk)

                        if size > limit:
                            return None

                        out.append(chunk)
                    elif err_size < _ERR_KEPT:  # the rest is read and dropped
                        err_size += len(chunk)
                        err.append(chunk)

        _check(args, proc.wait(), b"".join(out), b"".join(err), ok_codes)
        return b"".join(out)
    finally:
        if proc.poll() is None:  # stopped at the limit
            proc.kill()
            proc.wait()

        proc.stdout.close()
        proc.stderr.close()


def _run_limited_windows(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
                         limit: int, ok_codes: Collection[int]) -> bytes | None:
    """``run_limited`` with stderr in a temporary file, which git never waits on."""
    with tempfile.TemporaryFile() as err:
        proc = start(cwd, args, env=env, stderr=err)
        assert proc.stdout is not None  # start() pipes it
        out: list[bytes] = []
        size = 0

        try:
            while chunk := os.read(proc.stdout.fileno(), 1 << 16):
                size += len(chunk)

                if size > limit:
                    return None

                out.append(chunk)

            code = proc.wait()
            err.seek(0)
            _check(args, code, b"".join(out), err.read(_ERR_KEPT), ok_codes)
            return b"".join(out)
        finally:
            if proc.poll() is None:  # stopped at the limit
                proc.kill()
                proc.wait()

            proc.stdout.close()


_ERR_KEPT = 4 * MESSAGE_LIMIT  # bytes of stderr kept: more than an error shows


def _check(args: Sequence[str], returncode: int, out: bytes, err: bytes,
           ok_codes: Collection[int]) -> None:
    """Raise GitError for an exit code not in ``ok_codes``, with git's error (or its
    output, if stderr says nothing)."""
    if returncode not in ok_codes:
        message = (display_text(decode(err), MESSAGE_LIMIT).strip()
                   # Some failures (a hook, "nothing to commit") explain themselves on stdout.
                   or display_text(decode(out), MESSAGE_LIMIT).strip()
                   or f"git {' '.join(args)} failed")
        raise GitError(message, returncode)


def stream_records(proc: subprocess.Popen[bytes], size: int) -> Iterator[list[str]]:
    """The records of ``proc``'s ``-z`` output whose fields are joined by
    ``%x00``, ``size`` fields each, decoded as ``decode`` does, as git writes them.
    Raises GitError if git fails or a record is cut short. Closing the iterator
    early kills git."""
    assert proc.stdout is not None and proc.stderr is not None  # start() pipes both
    stdout = cast(io.BufferedReader, proc.stdout)  # start() leaves it buffered: it has read1
    decoder = stream_decoder()
    fields: list[str] = []
    rest = ""

    try:
        while chunk := stdout.read1(1 << 16):
            *done, rest = (rest + decoder.decode(chunk)).split("\0")
            fields += done

            while len(fields) >= size:
                yield fields[:size]
                del fields[:size]

        rest += decoder.decode(b"", final=True)
        err = display_text(decode(proc.stderr.read()), MESSAGE_LIMIT)

        command = " ".join(proc.args[:2]) if isinstance(proc.args, list) else "git"

        if proc.wait() != 0:
            raise GitError(err.strip() or f"{command} failed", proc.returncode)
        if rest or fields:  # -z ends the last record with a NUL too
            raise GitError(f"Unexpected {command} output: a record cut short")
    finally:
        if proc.poll() is None:  # stopped early
            proc.kill()
            proc.wait()

        proc.stdout.close()
        proc.stderr.close()


# ---- the decoding policy (spec §4.1, "Output decoding") ----------------------------


def decode(raw: bytes) -> str:
    """git's output as text. git writes UTF-8 whatever the locale; a byte that
    isn't is kept as a lone surrogate (``surrogateescape``), so a path or ref name
    goes back to git exactly. Newlines are normalised, as in text mode."""
    return raw.decode("utf-8", "surrogateescape").replace("\r\n", "\n").replace("\r", "\n")


def display_text(text: str, limit: int = NAME_LIMIT) -> str:
    """``text`` from ``decode`` for reading only (a message, an author): each
    byte that isn't UTF-8 becomes U+FFFD, as git's own ``log`` shows it, and the
    text is cut at ``limit`` characters, with "…"."""
    if len(text) > limit:
        text = text[:limit - 1] + "…"

    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def stream_decoder(*, display: bool = False) -> codecs.IncrementalDecoder:
    """A decoder for output read in chunks, which may split a character: as
    ``decode`` (``surrogateescape``), or with ``display`` as ``display_text``
    (``replace``: text only shown, like a network command's progress)."""
    return codecs.getincrementaldecoder("utf-8")("replace" if display else "surrogateescape")
