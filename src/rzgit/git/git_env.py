"""The environment of every git command (spec §4.1).

**A repository's own config runs nothing on reads.** A downloaded folder's
``.git/config`` can name commands git runs on ``status``, ``log`` or ``diff``, so
every process (``command_env``) carries command-scope overrides, added after any
the environment has, which beat the local config and its includes:
``core.fsmonitor`` (a command only from the user's own config, see
``repo.fsmonitor_value``), ``log.showSignature=false`` (so ``gpg.program`` never
runs), ``safe.bareRepository=explicit`` (a bare folder inside a clone can't be
opened), ``core.hooksPath=/dev/null`` unless the command writes (``runs_hooks``: a
worktree ``git diff`` refreshes the index and would run ``post-index-change``), and
``safe.directory`` for each folder of another user the user trusted
(``allow_directories``). The app's own repository variables (``GIT_DIR``, …) are
dropped, so RZGit started from a hook acts on the repository it opened. git 2.31 is
the first with ``GIT_CONFIG_COUNT``, so an older git is refused
(``check_git_version``) rather than ignoring the overrides. What overrides can't
name (filters, hooks on writes, network keys) is ``repo_trust``'s.

**Reads write nothing:** ``GIT_OPTIONAL_LOCKS=0``, so ``git status`` doesn't
refresh ``.git/index`` (the watcher would see it and refresh for ever).
"""

from __future__ import annotations

import functools
import os
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from rzgit.git.git_runner import GitError, decode, run


# The first git with GIT_CONFIG_COUNT, which the overrides below need (spec §4.1).
MIN_GIT_VERSION = (2, 31)

# Variables that point git at a repository: RZGit started from a hook or an alias
# would otherwise act on that one, not the one it opened (spec §4.1).
_REPOSITORY_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                         "GIT_COMMON_DIR", "GIT_NAMESPACE")

# Commands that change the repository: they run its hooks, as in a terminal. Every
# other command runs with none, so a read never runs one (spec §4.1).
_HOOK_COMMANDS = frozenset({
    "add", "apply", "branch", "clean", "commit", "fetch", "merge", "pull", "push", "rebase",
    "reset", "restore", "rm", "stash", "switch", "tag", "worktree",
})

# Reads under a command that otherwise writes.
_READ_FORMS = frozenset({("stash", "list"), ("worktree", "list")})

# Folders owned by another user that the user trusted: every command passes them as
# safe.directory, so git's ownership check lets RZGit in (spec §4.1, RZG-122).
_safe_directories: list[str] = []

# git's refusal of a folder another user owns (LC_ALL=C).
_OWNERSHIP = re.compile(r"detected dubious ownership in repository at '(.+?)'")


def allow_directories(folders: Iterable[str | Path]) -> None:
    """Let git into each of ``folders`` though another user owns it (spec §4.1)."""
    for folder in folders:
        if str(folder) not in _safe_directories:
            _safe_directories.append(str(folder))


@contextmanager
def allowing_directory(folder: str | Path) -> Iterator[None]:
    """``folder`` allowed for the commands run inside, then not again (unless it was)."""
    added = str(folder) not in _safe_directories
    allow_directories([folder])

    try:
        yield
    finally:
        if added:
            _safe_directories.remove(str(folder))


def ownership_refusal(exc: GitError) -> Path | None:
    """The folder git refused because another user owns it, or None if ``exc`` is
    another error."""
    found = _OWNERSHIP.search(str(exc))
    return Path(found.group(1)) if found else None


def _subcommand(args: Sequence[str]) -> tuple[str, str]:
    """git's command in ``args`` and the word after it ("" if none), past the
    options before it (``--literal-pathspecs``, ``--git-dir=…``)."""
    words = [arg for arg in args if not arg.startswith("-")]
    return (words[0] if words else "", words[1] if len(words) > 1 else "")


def runs_hooks(args: Sequence[str]) -> bool:
    """Whether git runs the repository's hooks for ``args`` (spec §4.1)."""
    command = _subcommand(args)
    return command[0] in _HOOK_COMMANDS and command not in _READ_FORMS


def command_env(args: Sequence[str] = (), fsmonitor: str | None = "false") -> dict[str, str]:
    """The environment of the git command ``args``. ``fsmonitor`` is the value
    for ``core.fsmonitor`` (``Repo.fsmonitor``, ``repo.fsmonitor_value``); None leaves it as configured."""
    env = os.environ.copy()

    for name in _REPOSITORY_VARIABLES:
        env.pop(name, None)

    env["LC_ALL"] = "C"  # stable, parseable output
    env["GIT_TERMINAL_PROMPT"] = "0"  # never block on a hidden prompt
    env["GIT_EDITOR"] = "false"  # a command that wants an editor fails instead of waiting
    # Reads write nothing: `git status` would otherwise refresh .git/index, and the
    # repo watcher would see that and refresh again (spec §4.1, §4.3).
    env["GIT_OPTIONAL_LOCKS"] = "0"
    # The repository's own config names no command that a read runs (spec §4.1).
    # Command scope beats the local config and whatever it includes.
    overrides = [("log.showSignature", "false"), ("safe.bareRepository", "explicit")]

    if fsmonitor is not None:
        overrides.append(("core.fsmonitor", fsmonitor))

    if not runs_hooks(args):
        overrides.append(("core.hooksPath", os.devnull))

    # Folders of other users the user trusted (RZG-122): git honours this scope for it.
    # It compares them with "/", on Windows too.
    overrides += [("safe.directory", Path(folder).as_posix()) for folder in _safe_directories]

    try:
        count = int(env.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:  # git would refuse it anyway
        count = 0

    for key, value in overrides:  # after the environment's own, so they win
        env[f"GIT_CONFIG_KEY_{count}"] = key
        env[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1

    env["GIT_CONFIG_COUNT"] = str(count)
    return env


def network_env(args: Sequence[str] = (), fsmonitor: str = "false") -> dict[str, str]:
    """The environment of a git command that talks to a remote (spec §4.1): a
    desktop askpass, if one is set, answers ssh's prompts even without DISPLAY. On Windows
    git has a hidden console, where a prompt would wait for ever: ssh may only use an
    askpass, and fails without one."""
    env = command_env(args, fsmonitor)

    if sys.platform == "win32":
        env.setdefault("SSH_ASKPASS_REQUIRE", "force")
    elif env.get("SSH_ASKPASS") and "SSH_ASKPASS_REQUIRE" not in env:
        env["SSH_ASKPASS_REQUIRE"] = "prefer"

    return env


@functools.cache
def git_version() -> tuple[int, int]:
    """The installed git's (major, minor): ``git --version``, once per run."""
    out = decode(run(None, ("--version",), env=command_env()))

    match = re.search(r"(\d+)\.(\d+)", out)

    if match is None:
        raise GitError(f"Can't tell git's version from {out.strip()!r}")

    return int(match[1]), int(match[2])


def check_git_version() -> None:
    """Raise GitError if the installed git is older than ``MIN_GIT_VERSION``:
    the config overrides would be ignored without a word (spec §4.1)."""
    found = git_version()

    if found < MIN_GIT_VERSION:
        need = ".".join(map(str, MIN_GIT_VERSION))
        raise GitError(f"RZGit needs git {need} or later (found {found[0]}.{found[1]})")
