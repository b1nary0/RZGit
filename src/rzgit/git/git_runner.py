"""The one way git is started, and the app's decoding policy (spec §4.1, "One git
runner" and "Output decoding", RZG-135).

Every git process starts in ``start()``; no other module calls ``subprocess``.
The caller passes the environment (``repo._git_env`` or ``repo.network_env``):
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
"""

from __future__ import annotations

import codecs
import io
import subprocess
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import cast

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


def start(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
          input: bool = False, merge_stderr: bool = False,
          new_session: bool = False) -> subprocess.Popen[bytes]:
    """Start ``git *args`` in ``cwd`` (None: the app's own folder) with ``env``.
    Its stdout is a pipe, read as bytes; its stderr a pipe too, or with
    ``merge_stderr`` part of stdout. stdin is closed unless ``input``: git can never wait on
    the app's terminal. ``new_session``: a session of its own, with no terminal to
    prompt on, so ``os.killpg`` kills whatever it started. Raises GitError if git
    can't start (a missing ``cwd``, no git installed)."""
    try:
        return subprocess.Popen(
            ["git", *args], cwd=cwd, env=dict(env),
            stdin=subprocess.PIPE if input else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            start_new_session=new_session,
        )
    except OSError as exc:
        where = f" in {cwd}" if cwd is not None else ""
        raise GitError(f"Can't run git{where}: {exc.strerror or exc}") from exc


def run(cwd: str | Path | None, args: Sequence[str], *, env: Mapping[str, str],
        ok_codes: Collection[int] = (0,), input: bytes | None = None) -> bytes:
    """git's output, exactly as written. ``input`` is written to its stdin.
    Raises GitError for an exit code not in ``ok_codes``, with git's error (or
    its output, if stderr says nothing)."""
    proc = start(cwd, args, env=env, input=input is not None)
    out, err = proc.communicate(input)

    if proc.returncode not in ok_codes:
        message = (display_text(decode(err), MESSAGE_LIMIT).strip()
                   # Some failures (a hook, "nothing to commit") explain themselves on stdout.
                   or display_text(decode(out), MESSAGE_LIMIT).strip()
                   or f"git {' '.join(args)} failed")
        raise GitError(message, proc.returncode)

    return out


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
