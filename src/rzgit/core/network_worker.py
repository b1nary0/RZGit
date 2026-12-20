"""Remote commands on a worker of their own (spec §4.1, "Network commands").

A fetch can take minutes, so it doesn't run on the session's worker: status,
diffs and history keep loading meanwhile. One command runs at a time. Git
runs in a session of its own, so it has no terminal to prompt on, and
cancelling kills its whole process group (git and the ssh or https helper it
started). Signals are emitted on the main thread.

**No clash with the session's worker:** a network command writes only
remote-tracking refs, ``FETCH_HEAD``, objects and (Push's ``-u``) the branch's
upstream config, never the working tree or the index; git retries a locked
``packed-refs`` itself.

**Fetch** is every remote with ``--prune``; Pull's fetch is the upstream's remote
only. **Push** pushes the current branch, never forced and with no tags: to its
upstream with an explicit refspec (``refs/heads/X:<branch.X.merge>``), so
``push.default`` and ``pushRemote`` don't change where it goes; or with ``-u`` to
a chosen remote, which sets the upstream. A rejected push (fetch first,
non-fast-forward) says "Pull first, then push" before git's output. **Delete**
(RZG-181) deletes one branch on a remote, ``git push --delete <remote>
refs/heads/<branch>``: the full name, so a tag of that name is never hit; never forced,
and git removes the remote-tracking branch with it. A remote that no longer has it
says so before git's output, and so does any other refusal (a protected branch).

**Progress:** a segment ending in ``\r`` is git's progress line, overwritten in
place; the latest is sent at most every 100 ms. **Cancel** stops git through
``git_runner.StopHandle`` (RZG-174), which sends SIGTERM to the process group: git's
own cleanup removes its lock files, and a cancelled command reports nothing. **Errors** are the output without progress lines, the last 200
lines, each cut at 1,000 characters, in one pass, so a remote that streams for
ever costs neither memory nor time. Anything failing before git starts, a bug
included, is an error too, so Fetch, Pull and Push are never left blocked.

**Authentication** works as in a terminal for an SSH agent and HTTPS credential
helpers. No prompt can hang: there's no terminal and ``GIT_TERMINAL_PROMPT=0``.
A desktop askpass answers if set (``SSH_ASKPASS``, with
``SSH_ASKPASS_REQUIRE=prefer`` unless set); otherwise an error that shows a prompt
starts with "RZGit can't ask for credentials: …".
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
import os
import re
import subprocess
import time
from types import MappingProxyType

from PySide6.QtCore import QObject, Signal

from rzgit.core.background_worker import BackgroundWorker, error_text
from rzgit.git.git_models import Branch
from rzgit.git.git_runner import stream_decoder
from rzgit.git.repo import GitError, Repo, StopHandle

PROGRESS_INTERVAL = 0.1  # s: at most this often a progress line goes out

CREDENTIALS_HINT = ("RZGit can't ask for credentials: use an SSH agent, a credential "
                    "helper or an askpass program.")
# In git's or ssh's output: a prompt that had no terminal and no askpass to answer it.
_PROMPT_FAILED = ("terminal prompts disabled", "could not read Username",
                  "could not read Password", "ssh_askpass", "Host key verification failed",
                  "Permission denied (publickey")
# git's progress lines, also when they end with ", done." on a line of their own.
_PROGRESS = re.compile(r"^(remote: )?[A-Z][\w ]*: +(\d+% \(\d+/\d+\)|\d+)(, .*)?$")


class NetworkKind(StrEnum):
    """What a network command does."""

    FETCH = "fetch"
    PULL = "pull"  # its fetch: the upstream's remote; the session then integrates
    PUSH = "push"  # the current branch: to its upstream, or to a remote it then tracks
    DELETE = "delete"  # one branch on a remote (RZG-181)


_ARGS = MappingProxyType({
    NetworkKind.FETCH: ("fetch", "--all", "--prune", "--progress"),
})


@dataclass(frozen=True, eq=False)
class NetworkCommand:
    """One network command; compared by identity, like ``GitCommand``."""

    kind: NetworkKind
    remote: str = ""  # PULL's: the remote to fetch; PUSH's: the one to push to; DELETE's
    branch: str = ""  # PULL's: the branch to pull into; PUSH's: the one pushed; DELETE's,
    #                   by its name on the remote
    stash: bool = False  # PULL's: stash the changes while integrating
    track: bool = False  # PUSH's: push to remote/branch and make it the upstream (-u)

    def git_args(self, repo: Repo) -> tuple[str, ...]:
        """Git's arguments; a push to an upstream reads where it goes (on the
        worker thread). Raises GitError."""
        if self.kind is NetworkKind.PULL:
            return ("fetch", "--prune", "--progress", "--", self.remote)
        if self.kind is NetworkKind.DELETE:
            return ("push", "--progress", "--delete", "--", self.remote,
                    f"refs/heads/{self.branch}")

        if self.kind is NetworkKind.PUSH:
            source = f"refs/heads/{self.branch}"

            if self.track:
                return ("push", "-u", "--progress", "--", self.remote, f"{source}:{source}")

            merge = repo.config_value(f"branch.{self.branch}.merge")

            if not merge:
                raise GitError(f"{self.branch} has no upstream to push to.")

            return ("push", "--progress", "--", self.remote, f"{source}:{merge}")

        return _ARGS[self.kind]


def pushes_to_upstream(branch: Branch) -> bool:
    """Whether Push sends ``branch`` to its upstream (spec §4.1): one on a remote
    (not ``.``) that isn't gone. Otherwise it is pushed to a remote it then tracks."""
    return bool(branch.remote) and branch.remote != "." and branch.ahead is not None


@dataclass(frozen=True)
class NetworkResult:
    command: NetworkCommand
    ok: bool
    cancelled: bool = False
    error: str | None = None  # a failed command's output, without its progress lines


class NetworkWorker(QObject):
    started = Signal(object)  # NetworkCommand
    progress_changed = Signal(object, str)  # NetworkCommand, its latest progress line
    finished = Signal(object)  # NetworkResult

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._worker = BackgroundWorker(self, name="network worker")
        self._running: NetworkCommand | None = None
        self._stop: StopHandle | None = None  # the running command's

    @property
    def running(self) -> NetworkCommand | None:
        """The command running, until its ``finished`` goes out."""
        return self._running

    def start(self, repo: Repo, command: NetworkCommand) -> bool:
        """Run ``command`` in ``repo`` in the background; False while another runs."""
        if self._running is not None:
            return False

        self._running, self._stop = command, StopHandle()
        stop = self._stop
        self.started.emit(command)
        self._worker.start(
            lambda emit: _run(repo, command, stop, emit), self._on_done,
            failed=lambda exc: self._on_done(NetworkResult(command, ok=False,
                                                             error=error_text(exc))),
            item=lambda line: self.progress_changed.emit(command, line))
        return True

    def cancel(self) -> None:
        """Kill the running command, if any; it finishes as cancelled."""
        if self._stop is not None:
            self._stop.kill()

    def shutdown(self) -> None:
        """Cancel the running command and wait for it to end (on quit). Nothing is
        emitted after it."""
        self.cancel()
        self._worker.shutdown()
        self._running, self._stop = None, None

    def _on_done(self, result: NetworkResult) -> None:
        self._running, self._stop = None, None
        self.finished.emit(result)


def _run(repo: Repo, command: NetworkCommand, stop: StopHandle,
         emit: Callable[[str], None]) -> NetworkResult:
    """The worker side: run ``command``, emitting its progress as it comes; ``stop``
    stops it (``cancel``), even before it starts. A bug goes to BackgroundWorker, which
    reports it (spec §4.1)."""
    try:
        popen = repo.start_network_git(*command.git_args(repo), stop=stop)
    except GitError as exc:
        return NetworkResult(command, ok=False, error=str(exc))

    assert popen.stdout is not None  # start_network_git pipes it

    try:
        lines = _read(popen, emit)
        code = popen.wait()
    except Exception:  # a bug must not leave the command running for ever
        stop.kill()
        popen.wait()
        raise
    finally:
        popen.stdout.close()

    if stop.killed:
        return NetworkResult(command, ok=False, cancelled=True)
    if code == 0:
        return NetworkResult(command, ok=True)

    error = error_message(lines, f"git {command.kind} failed ({code})")

    if command.kind is NetworkKind.PUSH and push_rejected(lines):
        error = (f"{command.remote} has commits that {command.branch} doesn't. "
                 f"Pull first, then push.\n\n{error}")
    elif command.kind is NetworkKind.DELETE:
        error = f"{delete_refused(command, lines)}\n\n{error}"

    return NetworkResult(command, ok=False, error=error)


def push_rejected(lines: list[str]) -> bool:
    """Whether git's push output says the remote has commits the branch doesn't."""
    return any("[rejected]" in line and ("(fetch first)" in line or "(non-fast-forward)" in line)
               for line in lines)


def delete_refused(command: NetworkCommand, lines: list[str]) -> str:
    """The first line of a failed delete's error: why, where git says."""
    if any("remote ref does not exist" in line for line in lines):
        return (f"{command.remote} no longer has {command.branch}. "
                "Fetch to update RZGit's list.")

    return f"{command.remote} didn't delete {command.branch}."


# What a remote's output may cost (spec §4.1, "Errors"): only its last lines are kept,
# each cut, so a remote that streams for ever uses neither memory nor time.
MAX_LINES = 200
MAX_LINE_LENGTH = 1_000
_LINE_ENDS = re.compile(r"([\r\n])")


def _read(popen: subprocess.Popen[bytes], progress: Callable[[str], None]) -> list[str]:
    """Read git's output to its end; send its latest line through ``progress``,
    at most every PROGRESS_INTERVAL. Returns its last ``MAX_LINES`` lines that end
    in a newline (and the last one, if it doesn't), not those ending in ``\\r``,
    each cut at ``MAX_LINE_LENGTH`` characters. One pass: each chunk is read once."""
    assert popen.stdout is not None  # start_network_git pipes it
    decoder = stream_decoder(display=True)  # shown only: the app's policy (spec §4.1)
    fd = popen.stdout.fileno()
    lines: deque[str] = deque(maxlen=MAX_LINES)
    line = ""  # the line being read, cut
    sent = 0.0

    while chunk := os.read(fd, 4096):
        latest = None

        for i, part in enumerate(_LINE_ENDS.split(decoder.decode(chunk))):
            if i % 2 == 0:  # text
                line += part[:MAX_LINE_LENGTH - len(line)]
                continue

            if part == "\n":
                lines.append(line)

            if line.strip():
                latest = line

            line = ""

        if latest is not None and time.monotonic() - sent >= PROGRESS_INTERVAL:
            sent = time.monotonic()
            progress(progress_text(latest))

    line += decoder.decode(b"", final=True)[:MAX_LINE_LENGTH - len(line)]

    if line.strip():
        lines.append(line)

    return list(lines)


def progress_text(line: str) -> str:
    """A line of git's output as the status bar shows it."""
    return line.strip().removeprefix("remote:").strip()


def error_message(lines: list[str], fallback: str) -> str:
    """A failed command's output, without its progress lines; with the
    credentials hint first when a prompt couldn't be answered."""
    kept = [line.rstrip() for line in lines if line.strip() and not _PROGRESS.match(line.strip())]
    message = "\n".join(kept) or fallback

    if any(marker in message for marker in _PROMPT_FAILED):
        message = f"{CREDENTIALS_HINT}\n\n{message}"

    return message
