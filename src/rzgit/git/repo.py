"""Thin wrapper around the git command-line tool.

Using the CLI (rather than libgit2) means the user's existing config,
credential helpers, SSH keys and hooks all behave exactly as in a terminal.
"""

from __future__ import annotations

import codecs
import dataclasses
import functools
import os
import re
import subprocess
from collections.abc import Collection, Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from rzgit.git.git_models import (
    Branch,
    Commit,
    CommitDetails,
    DiffLine,
    DiffSource,
    FileDiff,
    FileStatus,
    HistoryOrder,
    Hunk,
    LastCommit,
    LineKind,
    Ref,
    Remotes,
    Stash,
    Worktree,
    WorktreeState,
)


def canonical_path(path: str | Path) -> Path:
    """The one path the app stores and compares for a folder: ``~`` expanded and
    symlinks resolved (spec §6.3). The folder doesn't have to exist."""
    return Path(path).expanduser().resolve()


class GitError(Exception):
    """Raised when a git command fails, or can't be run at all.

    ``returncode`` is git's exit code, or None when git never ran (for
    example, the repository folder no longer exists).
    """

    def __init__(self, message: str, returncode: int | None = None):
        super().__init__(message)
        self.returncode = returncode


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
    "reset", "restore", "rm", "stash", "switch", "worktree",
})

# Reads under a command that otherwise writes.
_READ_FORMS = frozenset({("stash", "list"), ("worktree", "list")})

# A config value git reads as a boolean (git-config(1), "boolean").
_BOOLEAN = re.compile(r"(?i)(?:true|yes|on|false|no|off|-?\d+)")

# Scopes of the user's own config, not the repository's: system, global, and the
# command line or environment RZGit was started with.
_USER_SCOPES = frozenset({"system", "global", "command"})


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


def _git_env(args: Sequence[str] = (), fsmonitor: str | None = "false") -> dict[str, str]:
    """The environment of the git command ``args``. ``fsmonitor`` is the value
    for ``core.fsmonitor`` (``Repo.fsmonitor``); None leaves it as configured."""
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
    overrides += [("safe.directory", folder) for folder in _safe_directories]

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
    desktop askpass, if one is set, answers ssh's prompts even without DISPLAY."""
    env = _git_env(args, fsmonitor)

    if env.get("SSH_ASKPASS") and "SSH_ASKPASS_REQUIRE" not in env:
        env["SSH_ASKPASS_REQUIRE"] = "prefer"

    return env


@functools.cache
def git_version() -> tuple[int, int]:
    """The installed git's (major, minor): ``git --version``, once per run."""
    try:
        out = subprocess.run(["git", "--version"], env=_git_env(), capture_output=True,
                             text=True, stdin=subprocess.DEVNULL, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GitError(f"Can't run git: {exc}") from exc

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


def fsmonitor_value(cwd: str | Path) -> str:
    """The ``core.fsmonitor`` the app runs git with in ``cwd`` (spec §4.1): a
    boolean as set; a command only from the user's own config; else ``false``."""
    # fsmonitor=None: read the config as set (git config runs no fsmonitor).
    out = run_git(cwd, "config", "--show-scope", "--get", "core.fsmonitor", ok_codes=(0, 1),
                  fsmonitor=None)
    scope, _, value = out.rstrip("\n").partition("\t")

    if not scope:  # not set
        return "false"
    if not value.strip():  # no value is true, an empty one false: git tells them apart
        return run_git(cwd, "config", "--type=bool", "--get", "core.fsmonitor",
                       fsmonitor=None).strip()
    if _BOOLEAN.fullmatch(value.strip()):
        return value.strip()

    return value if scope in _USER_SCOPES else "false"


def _short(refname: str) -> str:
    """A branch's or remote-tracking branch's name from its full refname. Not
    ``%(refname:short)``: with a tag of the same name, git shortens a branch to
    ``heads/<name>`` (spec §4.1, RZG-124)."""
    for prefix in ("refs/heads/", "refs/remotes/"):
        if refname.startswith(prefix):
            return refname.removeprefix(prefix)

    return refname


def _ahead_behind(upstream: str, track: str) -> tuple[int | None, int | None]:
    """``%(upstream:track,nobracket)`` as (ahead, behind): both 0 when even, None
    without an upstream or when it's gone."""
    if not upstream or track == "gone":
        return None, None

    counts = dict(part.split() for part in track.split(", ") if part)
    return int(counts.get("ahead", 0)), int(counts.get("behind", 0))


# A commit's details (spec §4.1): ``_details`` reads these 10 NUL-separated fields.
_DETAILS_FORMAT = "%x00".join(("%H", "%P", "%an", "%ae", "%aI", "%cn", "%ce", "%cI", "%D", "%B"))


def _details(fields: list[str]) -> CommitDetails:
    """A ``CommitDetails`` from the 10 fields of ``_DETAILS_FORMAT``."""
    full, parents, an, ae, ad, cn, ce, cd, refs, message = fields
    return CommitDetails(
        sha=full, parents=tuple(parents.split()), author=display_text(an),
        author_email=display_text(ae), author_date=datetime.fromisoformat(ad),
        committer=display_text(cn), committer_email=display_text(ce),
        committer_date=datetime.fromisoformat(cd),
        refs=tuple(r for r in refs.split(", ") if r),
        message=display_text(message.rstrip("\n"), MESSAGE_LIMIT))


def _name_status(fields: list[str]) -> list[FileStatus]:
    """``--name-status -z`` output, split at its NULs, as ``FileStatus`` rows: like a
    staged change, a code in ``index`` and " " in ``worktree``."""
    result = []
    i = 0

    while i < len(fields):
        code = fields[i].strip()
        i += 1

        if not code:
            continue

        if code[0] in "RC":  # R100 old new
            orig, path = fields[i], fields[i + 1]
            i += 2
        else:
            orig, path = None, fields[i]
            i += 1

        result.append(FileStatus(code[0], " ", path, orig))

    return result


def merged_key(branches: Sequence[Branch]) -> tuple[str, tuple[tuple[str, str | None], ...]] | None:
    """What every ``Branch.merged`` depends on: the current branch, so HEAD's commit, and
    each branch's tip. None without a current branch (HEAD detached or unborn)."""
    current = next((b.name for b in branches if b.is_current), None)
    return None if current is None else (current, tuple((b.name, b.sha) for b in branches))


def run_git(
    cwd: str | Path, *args: str, ok_codes: Collection[int] = (0,), input: str | None = None,
    fsmonitor: str | None = "false",
) -> str:
    """git's output as text (newlines normalised). Raises GitError for any
    exit code not in ``ok_codes``. ``input`` is written to git's stdin, which
    is otherwise closed. ``fsmonitor``: as ``_git_env``."""
    return _decode(_run(cwd, args, ok_codes, input=input, fsmonitor=fsmonitor))


def run_git_bytes(cwd: str | Path, *args: str, ok_codes: Collection[int] = (0,),
                  input: bytes | None = None, fsmonitor: str = "false") -> bytes:
    """git's output exactly as written, e.g. a diff whose CRLF line ends matter.
    ``input`` is written to git's stdin as it is."""
    return _run(cwd, args, ok_codes, input=input, fsmonitor=fsmonitor)


def _run(cwd: str | Path, args: tuple[str, ...], ok_codes: Collection[int], *,
         input: str | bytes | None = None, fsmonitor: str | None = "false") -> bytes:
    if isinstance(input, str):  # a path or message from git goes back as it came
        input = input.encode("utf-8", "surrogateescape")

    # With no input, stdin is closed: git can never wait on the app's terminal.
    stdin = subprocess.DEVNULL if input is None else None

    try:
        proc = subprocess.run(["git", *args], cwd=cwd, env=_git_env(args, fsmonitor),
                              capture_output=True, input=input, stdin=stdin)
    except OSError as exc:  # missing cwd, git not installed, …
        raise GitError(f"Can't run git in {cwd}: {exc.strerror or exc}") from exc

    if proc.returncode not in ok_codes:
        out, err = (display_text(_decode(proc.stdout), MESSAGE_LIMIT),
                    display_text(_decode(proc.stderr), MESSAGE_LIMIT))
        # Some failures (a hook, "nothing to commit") explain themselves on stdout.
        raise GitError(
            err.strip() or out.strip() or f"git {' '.join(args)} failed",
            proc.returncode,
        )

    return proc.stdout


def _decode(raw: bytes) -> str:
    """git's output as text (spec §4.1, "Output decoding"). git writes UTF-8
    whatever the locale; a byte that isn't is kept as a lone surrogate
    (``surrogateescape``), so a path or ref name goes back to git exactly.
    Newlines are normalised, as in text mode."""
    return raw.decode("utf-8", "surrogateescape").replace("\r\n", "\n").replace("\r", "\n")


# The longest subject, author or email the app reads, and the longest message or
# error (spec §4.1, "Caps"): one crafted commit can't make History paint 10⁷ characters.
NAME_LIMIT = 1_000
MESSAGE_LIMIT = 100_000


def display_text(text: str, limit: int = NAME_LIMIT) -> str:
    """``text`` from ``_decode`` for reading only (a message, an author): each
    byte that isn't UTF-8 becomes U+FFFD, as git's own ``log`` shows it, and the
    text is cut at ``limit`` characters, with "…"."""
    if len(text) > limit:
        text = text[:limit - 1] + "…"

    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _records(out: str, size: int) -> Iterator[list[str]]:
    """The records of ``-z`` output whose fields are joined by ``%x00``: every
    ``size`` fields. NUL can't be in a field (git cuts a message at one)."""
    fields = out.split("\0")

    if fields and fields[-1] == "":  # -z ends each record with a NUL
        fields.pop()

    if len(fields) % size:
        raise GitError(f"Unexpected git output: {len(fields)} fields, not a multiple of {size}")

    for start in range(0, len(fields), size):
        yield fields[start:start + size]



# ``Repo.search_log``'s fields, each record ended by a NUL (-z).
_SEARCH_FORMAT = "%x00".join(("%H", "%P", "%an", "%ae", "%aI", "%D", "%B"))
_SEARCH_FIELDS = 7


def _search_record(fields: list[str]) -> tuple[Commit, str, str, str]:
    """One ``Repo.search_log`` record: ``%H %P %an %ae %aI %D %B``."""
    sha, parents, author, email, date, refs, message = fields
    message = display_text(message.strip("\n"), MESSAGE_LIMIT)
    # as %s: the first paragraph
    subject = display_text(" ".join(message.split("\n\n", 1)[0].split("\n")))
    commit = Commit(sha, display_text(author), datetime.fromisoformat(date), subject,
                    parents=tuple(parents.split()))
    return commit, display_text(email), refs, message


class Repo:
    # ``core.fsmonitor`` for this repository's git commands (spec §4.1).
    fsmonitor = "false"

    def __init__(self, path: str | Path):
        path = Path(path).expanduser()

        if not path.is_dir():
            raise GitError(f"Not a directory: {path}")

        check_git_version()

        # One process: the top level, and the dirs that tell a linked worktree (spec §6.3).
        out = run_git(path, "rev-parse", "--show-toplevel", "--path-format=absolute",
                      "--git-dir", "--git-common-dir")
        top, git_path, common_path = out.splitlines()[:3]
        self.root = canonical_path(top)
        git_dir, common_dir = canonical_path(git_path), canonical_path(common_path)
        linked = git_dir != common_dir
        self.git_dir = git_dir  # this worktree's: HEAD, index
        self.common_dir = common_dir  # shared by every worktree of the repository
        self.worktree_name = git_dir.name if linked else self.root.name
        self.main_root = (common_dir.parent if linked and common_dir.name == ".git"
                          else self.root)
        self.fsmonitor = fsmonitor_value(self.root)

    def git(self, *args: str, ok_codes: Collection[int] = (0,), input: str | None = None) -> str:
        """``run_git`` in this repository, with its ``fsmonitor``."""
        return run_git(self.root, *args, ok_codes=ok_codes, input=input, fsmonitor=self.fsmonitor)

    def git_bytes(self, *args: str, ok_codes: Collection[int] = (0,),
                  input: bytes | None = None) -> bytes:
        """``run_git_bytes`` in this repository, with its ``fsmonitor``."""
        return run_git_bytes(self.root, *args, ok_codes=ok_codes, input=input,
                             fsmonitor=self.fsmonitor)

    @property
    def name(self) -> str:
        return self.root.name

    def has_commits(self) -> bool:
        return self.head_sha() is not None

    def head_sha(self) -> str | None:
        """The commit HEAD points at, or None before the first commit."""
        try:
            return self.git("rev-parse", "--verify", "-q", "HEAD").strip()
        except GitError as exc:
            if exc.returncode == 1:  # -q: HEAD doesn't resolve yet
                return None

            raise

    def head(self) -> tuple[str | None, str | None]:
        """HEAD's branch (None if detached) and commit (None before the first), in one
        process (RZG-156). Before the first commit ``rev-parse`` can't resolve HEAD, so
        the branch comes from ``symbolic-ref`` then."""
        try:
            out = self.git("rev-parse", "HEAD", "--symbolic-full-name", "HEAD", "--")
        except GitError as exc:
            if exc.returncode != 128 or self.head_sha() is not None:
                raise

            return self.current_branch(), None

        sha, name = out.splitlines()[:2]
        return (_short(name) if name != "HEAD" else None), sha

    def current_branch(self) -> str | None:
        """Branch name (exact: RZG-124), or None if HEAD is detached."""
        try:
            return _short(self.git("symbolic-ref", "-q", "HEAD").strip()) or None
        except GitError as exc:
            if exc.returncode == 1:  # -q: HEAD isn't a symbolic ref (detached)
                return None

            raise

    def branches(self, known: Sequence[Branch] = ()) -> list[Branch]:
        """The local branches. ``known``: an earlier read; when HEAD's commit and every
        tip are the same as in it, its ``merged`` flags are kept instead of walking the
        history again (``--merged``, RZG-154)."""
        out = self.git(
            "for-each-ref",
            "--format=%(HEAD)%00%(refname)%00%(upstream)%00%(upstream:track,nobracket)"
            "%00%(committerdate:iso-strict)%00%(upstream:remotename)%00%(objectname)",
            "refs/heads",
        )
        rows = [line.split("\0") for line in out.splitlines()]
        tips = [(_short(ref), sha) for _head, ref, *_rest, sha in rows]
        current = next((_short(ref) for head, ref, *_rest in rows if head == "*"), None)
        merged: set[str] = set()

        if current is not None and merged_key(known) == (current, tuple(tips)):
            merged = {b.name for b in known if b.merged}
        elif rows:
            try:
                merged = {_short(ref) for ref in self.git(
                    "for-each-ref", "--merged", "HEAD", "--format=%(refname)",
                    "refs/heads").splitlines()}
            except GitError:  # HEAD has no commit yet: nothing is merged into it
                pass

        branches = []

        for head, ref, upstream, track, date, remote, sha in rows:
            ahead, behind = _ahead_behind(upstream, track)
            branches.append(Branch(
                name=_short(ref), is_current=head == "*", merged=_short(ref) in merged,
                upstream=_short(upstream) or None, ahead=ahead, behind=behind,
                date=datetime.fromisoformat(date) if date else None,
                remote=(remote or None) if upstream else None, sha=sha or None))

        return branches

    def remotes(self) -> list[str]:
        """The remotes' names, in git's order (spec §4.1)."""
        return self.git("remote").split()

    def push_default(self) -> str | None:
        """``remote.pushDefault``: the remote to push to by default; None if unset."""
        return self.config_value("remote.pushDefault") or None

    def remotes_config(self) -> Remotes:
        """The remotes' names, sorted as ``git remote`` lists them, and
        ``remote.pushDefault``, from one ``config`` read (RZG-156). A remote is any
        ``remote.<name>.*`` section; the pre-2007 ``.git/remotes/`` files aren't read."""
        out = self.git("config", "-z", "--get-regexp", r"^remote\.", ok_codes=(0, 1))
        names: set[str] = set()
        push_default = None

        for entry in filter(None, out.split("\0")):
            key, _, value = entry.partition("\n")
            name, dot, _var = key.removeprefix("remote.").rpartition(".")

            if dot and name:
                names.add(name)
            elif key == "remote.pushdefault":  # git lowercases the section and the key
                push_default = value or None

        return Remotes(tuple(sorted(names)), push_default)

    def refs(self) -> list[Ref]:
        """The branches, remote-tracking branches and tags, each with the commit it
        points at (an annotated tag peeled), in git's order (spec §4.1, RZG-77)."""
        out = self.git("for-each-ref", "--format=%(objectname)%00%(*objectname)%00%(refname)",
                       "refs/heads", "refs/remotes", "refs/tags")
        refs = []

        for line in out.splitlines():
            sha, peeled, name = line.split("\0", 2)
            refs.append(Ref(name, peeled or sha))

        return refs

    def start_network_git(self, *args: str) -> subprocess.Popen[bytes]:
        """Start a git command that talks to a remote (spec §4.1, "Network commands").

        It runs in a session of its own, so it has no terminal to prompt on and
        can be killed with whatever it started (``os.killpg``). Its stdin is
        closed and its stderr goes into its stdout, read as bytes.
        """
        try:
            return subprocess.Popen(
                ["git", *args], cwd=self.root, env=network_env(args, self.fsmonitor),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise GitError(f"Can't run git in {self.root}: {exc.strerror or exc}") from exc

    def last_commit(self) -> LastCommit | None:
        """HEAD's commit: its full message and whether it's on a remote-tracking
        branch. None before the first commit."""
        sha = self.head_sha()

        if sha is None:
            return None

        message = display_text(self.git("log", "-1", "--format=%B", sha).rstrip("\n"),
                               MESSAGE_LIMIT)
        pushed = self.git("for-each-ref", "--count=1", "--contains", sha,
                          "--format=%(refname)", "refs/remotes").strip()
        return LastCommit(sha, message, bool(pushed))

    def commit_count(self, sha: str | None = None) -> int:
        """How many commits HEAD (or the commit ``sha``) reaches; 0 before the first commit."""
        if sha is None and not self.has_commits():
            return 0

        return int(self.git("rev-list", "--count", sha or "HEAD", "--"))

    def log(self, limit: int = 500, skip: int = 0,
            order: HistoryOrder = HistoryOrder.DATE, head: str | None = None) -> list[Commit]:
        """Up to ``limit`` commits reachable from HEAD, after ``skip``, in ``order``
        (newest first; every commit above its parents), with their parents. ``head``:
        HEAD's sha, if already read, so it isn't resolved again (RZG-156)."""
        if head is None and not self.has_commits():
            return []

        fmt = "%x00".join(("%H", "%P", "%an", "%aI", "%s"))
        out = self.git("log", "-z", str(order), f"--format={fmt}", f"-n{limit}", f"--skip={skip}",
                       head or "HEAD", "--")
        return [Commit(sha, display_text(author), datetime.fromisoformat(date),
                       display_text(subject), parents=tuple(parents.split()))
                for sha, parents, author, date, subject in _records(out, 5)]

    def search_log(self, order: HistoryOrder = HistoryOrder.DATE,
                   ) -> Generator[tuple[Commit, str, str, str], None, None]:
        """Every commit reachable from HEAD, in ``order``, as ``(commit, author
        email, refs, message)``: git's ``%D`` and ``%B`` (History's filter, spec
        §4.1). Streamed as git writes it; closing the iterator early kills git."""
        if not self.has_commits():
            return

        args = ["git", "log", "-z", str(order), f"--format={_SEARCH_FORMAT}"]

        try:
            proc = subprocess.Popen(args, cwd=self.root, env=_git_env(args[1:], self.fsmonitor),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except OSError as exc:
            raise GitError(f"Can't run git in {self.root}: {exc.strerror or exc}") from exc

        assert proc.stdout is not None and proc.stderr is not None
        decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
        fields: list[str] = []
        rest = ""

        try:
            while chunk := proc.stdout.read1(1 << 16):
                *done, rest = (rest + decoder.decode(chunk)).split("\0")
                fields += done

                while len(fields) >= _SEARCH_FIELDS:
                    yield _search_record(fields[:_SEARCH_FIELDS])
                    del fields[:_SEARCH_FIELDS]

            rest += decoder.decode(b"", final=True)
            err = proc.stderr.read().decode("utf-8", "replace")

            if proc.wait() != 0:
                raise GitError(err.strip() or "git log failed", proc.returncode)
            if rest or fields:  # -z ends the last record with a NUL too
                raise GitError("Unexpected git log output: a record cut short")
        finally:
            if proc.poll() is None:  # stopped early
                proc.kill()
                proc.wait()

            proc.stdout.close()
            proc.stderr.close()

    def status(self, untracked: Literal["all", "normal", "no"] = "all") -> list[FileStatus]:
        """The working tree's and the index's changes. ``untracked``: git's
        ``--untracked-files``: every untracked file, an untracked folder as one row, or
        none (no walk for them, the costly part in a big tree: RZG-155)."""
        out = self.git("status", "--porcelain=v1", "-z", f"--untracked-files={untracked}")
        entries = out.split("\0")
        result = []
        i = 0

        while i < len(entries):
            entry = entries[i]
            i += 1

            if len(entry) < 4:
                continue

            x, y, path = entry[0], entry[1], entry[3:]
            orig = None

            if x in "RC":  # rename/copy: next NUL field is the source path
                orig = entries[i]
                i += 1

            result.append(FileStatus(x, y, path, orig))

        return result

    def commit_files(self, sha: str) -> list[FileStatus]:
        """The files commit ``sha`` changed, compared with its first parent (with
        nothing, for the first commit). Each is a ``FileStatus`` whose ``index``
        is the change's code and whose ``worktree`` is " ", as for a staged
        change; ``orig_path`` is a rename's or copy's source (spec §4.1)."""
        out = self.git("show", "--format=", "--name-status", "-z", "--no-color", "-M",
                       "--diff-merges=first-parent", sha, "--")
        return _name_status(out.split("\0"))

    def commit_files_and_details(self, sha: str) -> tuple[list[FileStatus], CommitDetails]:
        """``commit_files(sha)`` and ``commit_details(sha)`` from one ``git show``
        (RZG-156): the details' fields, then the files, all NUL-separated."""
        out = self.git("show", "-z", "--no-color", "--no-show-signature", "--decorate=short",
                       f"--format={_DETAILS_FORMAT}", "--name-status", "-M",
                       "--diff-merges=first-parent", sha, "--")
        fields = out.split("\0")
        return _name_status(fields[10:]), _details(fields[:10])

    def commit_details(self, sha: str) -> CommitDetails:
        """Commit ``sha`` in full: message, author, committer, parents and the
        refs that point at it (spec §4.1)."""
        out = self.git("show", "-s", "--no-color", "--no-show-signature", "--decorate=short",
                       f"--format={_DETAILS_FORMAT}", sha, "--")
        return _details(out.split("\0", 9))

    # ---- for the repo watcher (spec §4.3) ----------------------------------

    def git_dirs(self) -> tuple[Path, Path]:
        """The git dir (HEAD, index) and the common dir (refs, packed-refs).
        They differ in a linked worktree. Read when the repository was opened."""
        return self.git_dir, self.common_dir

    # ---- worktrees (spec §4.4) -----------------------------------------------

    def worktrees(self) -> list[Worktree]:
        """Every worktree of the repository, the main one first; a bare main
        repository's entry is left out."""
        return list_worktrees(self.common_dir)

    def worktree_add(self, path: str | Path, branch: str, start: str | None = None) -> None:
        """A worktree at ``path``: on a new branch ``branch`` from ``start``, or,
        without ``start``, on the existing branch ``branch`` (spec §4.1)."""
        if start is None:
            self.git("worktree", "add", "--quiet", "--", str(path), branch)
        else:
            self.git("worktree", "add", "--quiet", "-b", branch, "--", str(path),
                     self._start_point(start))

    def worktree_remove(self, path: str | Path, *, force: bool = False) -> None:
        """Delete the worktree at ``path`` and git's record of it; git refuses one
        with changes unless ``force``, and a locked one either way."""
        self.git("worktree", "remove", *(["--force"] if force else []), "--", str(path))

    def worktree_prune(self) -> None:
        """Drop the records of worktrees whose folders are gone (not locked ones)."""
        self.git("worktree", "prune")

    def listed_files(self) -> list[str]:
        """Tracked files and untracked ones git doesn't ignore, relative to the root."""
        out = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return [p for p in out.split("\0") if p]

    def workspace_files(self) -> list[str]:
        """Tracked VS Code workspace files (``*.code-workspace``, in any folder),
        relative to the root, in git's order (spec §4.1, RZG-96)."""
        out = self.git("ls-files", "-z", "--", "*.code-workspace")  # a pattern: not _literal
        return [p for p in out.split("\0") if p]

    def untracked_folders(self) -> list[str]:
        """Untracked folders git doesn't ignore, empty ones too, relative to the
        root and without the trailing slash. Only the top one of an untracked tree."""
        out = self.git("ls-files", "-z", "--others", "--exclude-standard", "--directory")
        return [p.rstrip("/") for p in out.split("\0") if p.endswith("/")]

    def untracked_among(self, paths: Collection[str]) -> set[str]:
        """Those of ``paths`` (relative to the root) that are untracked files git doesn't
        ignore: the walk for untracked files, over these paths only (RZG-155)."""
        if not paths:
            return set()

        out = self._literal("ls-files", "-z", "--others", "--exclude-standard", "--", *paths)
        return {p for p in out.split("\0") if p}

    def ignored(self, paths: Sequence[str]) -> set[str]:
        """Those of ``paths`` (relative to the root) that git ignores. Tracked
        files are never ignored."""
        if not paths:
            return set()

        out = self.git("check-ignore", "-z", "--stdin", ok_codes=(0, 1),
                      input="\0".join(paths) + "\0")
        return {p for p in out.split("\0") if p}

    # ---- commands: they change the repository ------------------------------

    def stage(self, paths: Sequence[str]) -> None:
        """Stage ``paths`` as they are now: changes, new files and deletions."""
        if paths:
            self._literal("add", "-A", "--", *paths)

    def unstage(self, paths: Sequence[str]) -> None:
        """Take ``paths`` out of the index, back to HEAD (or untracked, before
        the first commit). The working tree is left alone."""
        if not paths:
            return

        if self.has_commits():
            self._literal("restore", "--staged", "--", *paths)
        else:
            self._literal("rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", *paths)

    def stage_all(self) -> None:
        self.git("add", "-A")

    def unstage_all(self) -> None:
        if self.has_commits():
            self.git("reset", "-q")
        else:
            self.git("rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", ".")

    def restore(self, paths: Sequence[str]) -> None:
        """Throw away the unstaged changes to tracked ``paths``: the working
        tree goes back to the index, so staged changes are kept."""
        if paths:
            self._literal("restore", "--worktree", "--", *paths)

    def commit(self, message: str) -> None:
        """Commit the staged changes with ``message``, passed on stdin: no
        editor opens. Hooks run; one that fails raises GitError with its output.
        Only surrounding blank lines and trailing spaces are cleaned up, so a
        line starting with "#" is kept."""
        self.git("commit", "-q", "--cleanup=whitespace", "-F", "-", input=message)

    # Branches (spec §4.1, "Branch commands"). Names are git's to check. They go to git
    # exactly (RZG-124): after --end-of-options where git takes a name, as
    # refs/heads/<name> where it takes a revision (a tag can share the name).

    def switch(self, name: str) -> None:
        self.git("switch", "-q", "--end-of-options", name)

    def create_branch(self, name: str, start: str, *, switch: bool = False) -> None:
        start = self._start_point(start)

        if switch:
            self.git("switch", "-q", "-c", name, "--end-of-options", start)
        else:
            self.git("branch", "--end-of-options", name, start)

    def rename_branch(self, old: str, new: str) -> None:
        self.git("branch", "-m", "--end-of-options", old, new)

    def delete_branch(self, name: str, *, force: bool = False) -> None:
        """``git branch -d``, which refuses an unmerged branch; ``-D`` with ``force``."""
        self.git("branch", "-D" if force else "-d", "--end-of-options", name)

    def _start_point(self, start: str) -> str:
        """``refs/heads/<start>`` when ``start`` names a branch, else ``start`` as
        given (a sha, ``HEAD``, a tag, ``@{u}``): a branch wins over a tag of its name."""
        branch = f"refs/heads/{start}"
        return branch if self._branch_sha(start) is not None else start

    def _branch_sha(self, name: str) -> str | None:
        """The commit of branch ``name`` exactly, or None if there is none. A
        ``for-each-ref`` pattern has no revision syntax, so ``main~1`` or ``@{u}`` is
        no branch; it also matches the refs below it, so the name is compared."""
        ref = f"refs/heads/{name}"
        out = self.git("for-each-ref", "--format=%(objectname)%00%(refname)", ref)
        return next((sha for sha, found in (line.split("\0", 1) for line in out.splitlines())
                     if found == ref), None)

    def stash_push(self, message: str, *, untracked: bool = True) -> bool:
        """Stash staged and unstaged changes, and with ``untracked`` untracked
        files too (never ignored ones). An empty ``message`` gives git's own.
        True if a stash was made: with nothing to stash, git makes none."""
        before = self._resolve("refs/stash")
        args = ["stash", "push", "-q"]

        if untracked:
            args.append("--include-untracked")

        if message:
            args += ["-m", message]

        self.git(*args)
        return self._resolve("refs/stash") != before

    def stashes(self) -> list[Stash]:
        """The stashes, newest first (spec §4.1)."""
        fmt = "%x00".join(("%H", "%P", "%an", "%cI", "%gs"))
        out = self.git("stash", "list", "-z", f"--format={fmt}")
        result = []

        for index, (sha, parents, author, date, subject) in enumerate(_records(out, 5)):
            branch, message = _stash_subject(subject)
            author, message = display_text(author), display_text(message)
            shas = tuple(parents.split())  # its base commit first (History's labels, RZG-77)
            result.append(Stash(sha=sha, author=author, date=datetime.fromisoformat(date),
                                subject=message, index=index, branch=branch, message=message,
                                untracked=len(shas) > 2, parents=shas))

        return result

    def stash_files(self, stash: Stash) -> list[FileStatus]:
        """The files ``stash`` holds: its tracked changes, as a commit's, then its
        untracked files, each with ``index`` "?"."""
        files = self.commit_files(stash.sha)

        if stash.untracked:
            files += [FileStatus("?", "?", path) for path in self.stash_untracked(stash.sha)]

        return files

    def stash_untracked(self, sha: str) -> list[str]:
        """The files of stash ``sha``'s untracked part."""
        out = self.git("ls-tree", "-r", "-z", "--name-only", f"{sha}^3")
        return [p for p in out.split("\0") if p]

    def stash_apply(self, sha: str, *, index: bool = True) -> None:
        """Apply stash ``sha``, its untracked files too; with ``index``, its staged
        changes staged again. A failure can leave the work tree half-applied; its
        error is git's CONFLICT and error lines, without the status after them."""
        try:
            self.git("stash", "apply", *(["--index"] if index else []), sha)
        except GitError as exc:
            lines = [line for line in str(exc).splitlines()
                     if line.startswith(("CONFLICT", "error:", "fatal:"))]

            if not lines:
                raise

            raise GitError("\n".join(lines), exc.returncode) from exc

    def stash_drop(self, ref: str) -> None:
        """Drop the stash ``ref`` (``stash@{n}``)."""
        self.git("stash", "drop", "-q", ref)

    def reset_hard(self) -> None:
        """The index and tracked files back to HEAD."""
        self.git("reset", "--hard", "-q")

    def clean(self, paths: Collection[str]) -> None:
        """Delete the untracked files ``paths`` (only those, never ignored ones)."""
        if paths:
            self._literal("clean", "-f", "-q", "--", *paths)

    def stash_pop(self) -> None:
        """Put the newest stash back, staged changes staged again."""
        self.git("stash", "pop", "-q", "--index")

    def merge(self, name: str) -> None:
        """Merge ``name`` into the current branch. If it fails part-way (a
        conflict), the merge is aborted, so the repository is as it was.

        A branch goes as ``refs/heads/<name>``, with git's usual message made by
        ``fmt-merge-msg`` from its exact name (spec §4.1, RZG-124); anything else
        (``@{u}``) as it is, with git's own message."""
        branch = f"refs/heads/{name}"
        sha = self._branch_sha(name)

        if sha is None:
            args = ["merge", "--no-edit", "--end-of-options", name]
        else:
            message = self.git("fmt-merge-msg", input=f"{sha}\t\tbranch '{name}' of .\n")
            # --no-log: the message already has merge.log's list, if it's on.
            args = ["merge", "--no-edit", "--no-log", "-m", message.rstrip("\n"), branch]

        try:
            self.git(*args)
        except GitError as exc:
            if self._resolve("MERGE_HEAD") is None:
                raise

            self.git("merge", "--abort")
            raise _aborted(exc, "merge") from exc

    def merge_ff_only(self, name: str) -> None:
        """Fast-forward the current branch to ``name``; git refuses anything else."""
        self.git("merge", "-q", "--ff-only", name)

    def upstream_counts(self) -> tuple[int, int]:
        """How many commits the current branch is ahead of and behind its upstream."""
        ahead, behind = self.git("rev-list", "--left-right", "--count", "HEAD...@{u}").split()
        return int(ahead), int(behind)

    def config_value(self, key: str) -> str | None:
        """``key``'s value in git's config, or None if it isn't set."""
        out = self.git("config", "--get", key, ok_codes=(0, 1))
        return out.rstrip("\n") if out else None

    def pull_rebases(self, branch: str) -> bool:
        """Whether a diverged pull of ``branch`` rebases by default (spec §4.1):
        ``branch.<name>.rebase``, else ``pull.rebase``; any value but false."""
        value = self.config_value(f"branch.{branch}.rebase")

        if value is None:
            value = self.config_value("pull.rebase")

        return value is not None and value.strip().lower() not in ("false", "no", "off", "0", "")

    def rebase(self, onto: str) -> None:
        """Rebase the current branch onto ``onto``. If it stops part-way (a
        conflict), the rebase is aborted, so the repository is as it was."""
        try:
            self.git("rebase", "--end-of-options", self._start_point(onto))
        except GitError as exc:
            if not self._rebasing():
                raise

            self.git("rebase", "--abort")
            raise _aborted(exc, "rebase") from exc

    def _resolve(self, ref: str) -> str | None:
        """The object ``ref`` names, or None if it doesn't exist."""
        try:
            return self.git("rev-parse", "-q", "--verify", ref).strip()
        except GitError as exc:
            if exc.returncode == 1:
                return None

            raise

    def _rebasing(self) -> bool:
        out = self.git("rev-parse", "--git-path", "rebase-merge", "--git-path", "rebase-apply")
        return any((self.root / p).exists() for p in out.splitlines())

    def amend(self, message: str) -> None:
        """Replace HEAD's commit with the staged changes (if any) and ``message``,
        cleaned up as by ``commit``. git keeps the author and author date."""
        self.git("commit", "-q", "--amend", "--cleanup=whitespace", "-F", "-",
                input=message)

    def apply(self, patch: str, *, cached: bool = False, reverse: bool = False) -> None:
        """Apply ``patch`` (a ``core.diff_patch`` patch): to the index with
        ``cached``, else to the working tree; backwards with ``reverse``. git
        checks it all first, so a patch that doesn't fit changes nothing."""
        args = ["apply", "--whitespace=nowarn"]

        if cached:
            args.append("--cached")

        if reverse:
            args.append("--reverse")

        self.git_bytes(*args, "-", input=patch.encode("utf-8"))

    def staged_as_empty_new_file(self, path: str) -> bool:
        """The index holds ``path`` as a new file (not in HEAD) with nothing in it."""
        status = self._literal("diff", "--cached", "--name-status", "-z", "--", path)

        if not status.startswith("A\0"):
            return False

        return self.git("cat-file", "-s", f":{path}").strip() == "0"

    def _literal(self, *args: str) -> str:
        """Run git with paths that mean themselves: ":x" or "*.c" aren't patterns."""
        return self.git("--literal-pathspecs", *args)

    def diff(
        self,
        path: str,
        source: DiffSource,
        *,
        commit: str | None = None,
        old_path: str | None = None,
        max_bytes: int | None = None,
        max_lines: int | None = None,
        context: int | None = None,
    ) -> FileDiff:
        """The changes to ``path`` that ``source`` names.

        ``commit`` is needed for ``DiffSource.COMMIT``. ``old_path`` (a staged
        or committed rename's source) lets git show the change as a rename.
        Output over ``max_bytes`` or ``max_lines`` isn't parsed: the result
        is ``too_large`` and has no hunks. ``context``: lines of context around
        each change (git's default, 3, when None).
        """
        paths = (old_path, path) if old_path else (path,)
        ok_codes: tuple[int, ...] = (0,)
        options = _DIFF_OPTIONS if context is None else (*_DIFF_OPTIONS, f"--unified={context}")

        match source:
            case DiffSource.WORKTREE:
                args = ["diff", *options, "--", path]
            case DiffSource.INDEX:
                args = ["diff", "--cached", *options, "--", *paths]
            case DiffSource.UNTRACKED:
                # --no-index exits with 1 when the files differ, which they do.
                args = ["diff", "--no-index", *options, "--", "/dev/null", path]
                ok_codes = (0, 1)
            case DiffSource.COMMIT:
                if commit is None:
                    raise ValueError("a commit diff needs the commit")

                args = ["show", "--format=", "--diff-merges=first-parent", *options,
                        commit, "--", *paths]
            case _:
                raise ValueError(f"not a diff source: {source!r}")

        raw = self.git_bytes(*args, ok_codes=ok_codes)

        if source is DiffSource.UNTRACKED and not raw:
            # Exit code 1 also means "can't read it"; a readable file always has a header.
            raise GitError(f"Can't read {path}", 1)

        return parse_diff(raw, path, max_bytes=max_bytes, max_lines=max_lines)


# Plain output whatever the user's config says; -M: show renames as renames.
# --no-textconv: a diff driver the repository's config names doesn't run (spec §4.1).
_DIFF_OPTIONS = ("--no-color", "--no-ext-diff", "--no-textconv", "-M")
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def list_worktrees(common_dir: str | Path) -> list[Worktree]:
    """The worktrees of the repository whose common dir is ``common_dir``. Run
    there, so it works whichever worktree is gone (spec §4.4)."""
    # --git-dir: safe.bareRepository=explicit refuses a bare common dir found from cwd.
    return parse_worktrees(run_git(common_dir, f"--git-dir={common_dir}", "worktree", "list",
                                   "--porcelain", "-z"))


def parse_worktrees(out: str) -> list[Worktree]:
    """``git worktree list --porcelain -z``: attributes end in NUL, a record in
    a second NUL. Git lists the main worktree first."""
    worktrees: list[Worktree] = []

    for number, record in enumerate(r for r in out.split("\0\0") if r.strip("\0")):
        fields: dict[str, str] = {}

        for attribute in record.split("\0"):
            if attribute:
                key, _, value = attribute.partition(" ")
                fields[key] = value

        if "worktree" not in fields or "bare" in fields:
            continue

        path = str(canonical_path(fields["worktree"]))
        head = fields.get("HEAD", "")
        branch = fields.get("branch")
        worktrees.append(Worktree(
            path=path,
            head=head if head.strip("0") else None,  # all zeros before the first commit
            branch=branch.removeprefix("refs/heads/") if branch is not None else None,
            main=number == 0,
            locked="locked" in fields,
            lock_reason=fields.get("locked", ""),
            missing="prunable" in fields or not os.path.isdir(path),
        ))

    return worktrees


def worktree_state(path: str | Path) -> WorktreeState:
    """One ``git status`` in the worktree at ``path``: its changed files and how
    far it is from its upstream (spec §4.4)."""
    return parse_worktree_status(run_git(path, "status", "--porcelain=v2", "--branch", "-z"))


def parse_worktree_status(out: str) -> WorktreeState:
    changed = 0
    upstream: str | None = None
    ahead = behind = None
    fields = iter(out.split("\0"))

    for entry in fields:
        if entry.startswith("# branch.upstream "):
            upstream = entry.removeprefix("# branch.upstream ")
        elif entry.startswith("# branch.ab "):
            plus, minus = entry.removeprefix("# branch.ab ").split()
            ahead, behind = int(plus), -int(minus)
        elif entry[:2] in ("1 ", "u ", "? "):
            changed += 1
        elif entry.startswith("2 "):  # a rename: its old path follows
            changed += 1
            next(fields, None)

    return WorktreeState(changed, upstream, ahead, behind)


def parse_diff(
    raw: bytes, path: str, *, max_bytes: int | None = None, max_lines: int | None = None
) -> FileDiff:
    """Parse ``git diff`` output for one file (several file sections are merged).

    Hunks are read by their line counts, so a removed line that starts with
    "--" can't be taken for a header. Text is UTF-8; bytes that aren't are
    replaced.
    """
    line_count = raw.count(b"\n")

    if (max_bytes is not None and len(raw) > max_bytes) or (
        max_lines is not None and line_count > max_lines
    ):
        return FileDiff(path, too_large=True, line_count=line_count)

    hunks: list[Hunk] = []
    old_path: str | None = None
    new_mode: str | None = None
    deleted_mode: str | None = None
    binary = False
    lines: list[DiffLine] = []
    header = ""
    old_start = new_start = old_no = new_no = old_left = new_left = 0

    def end_hunk() -> None:
        if header:
            hunks.append(Hunk(header, old_start, new_start, tuple(lines)))

    for line in raw.decode("utf-8", "replace").split("\n"):
        if old_left > 0 or new_left > 0:  # inside a hunk
            kind = line[:1]

            if kind == "+":
                lines.append(DiffLine(LineKind.ADDED, None, new_no, line[1:]))
                new_no, new_left = new_no + 1, new_left - 1
                continue

            if kind == "-":
                lines.append(DiffLine(LineKind.REMOVED, old_no, None, line[1:]))
                old_no, old_left = old_no + 1, old_left - 1
                continue

            if kind == " " or line == "":  # some tools strip the space of a blank line
                lines.append(DiffLine(LineKind.CONTEXT, old_no, new_no, line[1:]))
                old_no, new_no = old_no + 1, new_no + 1
                old_left, new_left = old_left - 1, new_left - 1
                continue

        if line.startswith("\\"):  # "\ No newline at end of file"
            if lines:
                last = lines[-1]
                lines[-1] = dataclasses.replace(last, no_newline=True)

            continue

        if m := _HUNK_HEADER.match(line):
            end_hunk()
            lines = []
            header = line
            old_start, new_start = int(m[1]), int(m[3])
            old_left = int(m[2]) if m[2] is not None else 1
            new_left = int(m[4]) if m[4] is not None else 1
            old_no, new_no = old_start, new_start
            continue

        if line.startswith("diff "):  # another file section: close this one's hunk
            end_hunk()
            header, lines = "", []
        elif line.startswith(("rename from ", "copy from ")):
            old_path = _unquote(line.split(" ", 2)[2])
        elif line.startswith("new file mode "):
            new_mode = line[len("new file mode "):]
        elif line.startswith("deleted file mode "):
            deleted_mode = line[len("deleted file mode "):]
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            binary = True

    end_hunk()
    return FileDiff(path, tuple(hunks), old_path, binary, line_count=line_count,
                    new_mode=new_mode, deleted_mode=deleted_mode)


_STASH_SUBJECT = re.compile(r"^(?:WIP on|On) (.+?): (.*)$", re.DOTALL)


def _stash_subject(subject: str) -> tuple[str, str]:
    """The branch and message of a stash's reflog subject, "On main: message"
    (or "WIP on main: a1b2c3d subject" when made without a message)."""
    match = _STASH_SUBJECT.match(subject)

    if match is None:
        return "", subject

    return match.group(1), match.group(2)


def _aborted(exc: GitError, what: str) -> GitError:
    """``exc``, after its merge or rebase was aborted. git's hints (resolve the
    conflicts, then continue) no longer apply, so they are left out."""
    lines = [line for line in str(exc).splitlines() if not line.startswith("hint:")]
    return GitError("\n".join(lines) + f"\n\nThe {what} was aborted, so nothing changed.",
                    exc.returncode)


def _unquote(name: str) -> str:
    """A path as git prints it in headers: C-quoted if it has unusual characters."""
    if not (len(name) >= 2 and name[0] == name[-1] == '"'):
        return name

    raw = name[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
    return raw.encode("latin-1", "replace").decode("utf-8", "replace")
