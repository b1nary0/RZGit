"""What in a repository's own config and hooks runs programs (spec §4.1, RZG-122).

RZGit's command-scope overrides (``git_env.command_env``) stop what a read would run, but not a
filter, a hook on Stage or Switch, a network key on Fetch, or a key git adds later.
``inspect`` lists those before a repository is first opened, so the user can decide.
Pure: git and the file system only, no Qt.

Config keys are checked against an **allowlist** of keys that run nothing: anything
else is a risk, so a key this list doesn't know is shown rather than missed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
import sys
from pathlib import Path
from types import MappingProxyType

from rzgit.git.repo import GitError, canonical_path, list_worktrees, run_git

# Keys (``section.key``, as git lists them: lowercased) that run nothing.
ALLOWED = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates",
    "core.ignorecase", "core.precomposeunicode", "core.symlinks", "core.autocrlf", "core.eol",
    "core.safecrlf", "core.quotepath", "core.worktree", "core.sparsecheckout",
    "core.sparsecheckoutcone", "core.splitindex", "core.untrackedcache", "core.commitgraph",
    "core.multipackindex", "core.abbrev", "core.longpaths", "core.checkstat",
    "core.trustctime", "core.preloadindex", "core.compression", "core.loosecompression",
    "core.whitespace", "core.excludesfile", "core.attributesfile", "core.warnambiguousrefs",
    "core.protectntfs", "core.protecthfs",
    "user.name", "user.email", "user.useconfigonly", "user.signingkey",
    "author.name", "author.email", "committer.name", "committer.email",
    "init.defaultbranch", "remote.pushdefault",
    "branch.autosetupmerge", "branch.autosetuprebase", "branch.sort",
    "pull.rebase", "pull.ff",
    "push.default", "push.autosetupremote", "push.followtags",
    "fetch.prune", "fetch.prunetags", "fetch.writecommitgraph", "fetch.parallel",
    "fetch.recursesubmodules",
    "merge.ff", "merge.conflictstyle", "merge.log", "merge.stat", "merge.autostash",
    "merge.renames", "merge.verbosity", "merge.defaulttoupstream",
    "rebase.autostash", "rebase.autosquash", "rebase.updaterefs", "rebase.stat",
    "rebase.abbreviatecommands", "rebase.missingcommitscheck",
    "diff.renames", "diff.algorithm", "diff.mnemonicprefix", "diff.noprefix",
    "diff.colormoved", "diff.indentheuristic", "diff.submodule", "diff.ignoresubmodules",
    "diff.context", "diff.renamelimit",
    "status.showuntrackedfiles", "status.submodulesummary", "status.branch", "status.short",
    "status.relativepaths", "status.renames",
    "commit.gpgsign", "commit.verbose", "commit.cleanup", "tag.gpgsign", "tag.sort",
    "log.decorate", "log.date", "log.follow", "log.abbrevcommit", "log.showroot",
    "index.version", "index.threads", "index.sparse", "index.skiphash",
    "feature.manyfiles", "feature.experimental",
    "rerere.enabled", "rerere.autoupdate",
    "gc.auto", "gc.autopacklimit", "gc.autodetach", "gc.pruneexpire", "gc.reflogexpire",
    "gc.reflogexpireunreachable", "gc.writecommitgraph",
    "submodule.recurse", "submodule.active",
    "lfs.repositoryformatversion", "lfs.url",
    "maintenance.auto", "maintenance.strategy",
})

# Keys under a named subsection (``section.<name>.key``): the keys allowed for any
# name, "*" for every key.
ALLOWED_PATTERNS: Mapping[str, frozenset[str]] = MappingProxyType({
    "branch": frozenset({"*"}),  # remote, merge, rebase, description, an editor's own
    "remote": frozenset({
        "url", "pushurl", "fetch", "push", "prune", "prunetags", "tagopt", "mirror",
        "skipdefaultupdate", "skipfetchall", "promisor", "partialclonefilter",
        "followremotehead",
    }),
    "submodule": frozenset({"url", "path", "branch", "active", "shallow",
                            "fetchrecursesubmodules", "ignore"}),
    "lfs": frozenset({"access", "locksverify"}),
})

# Sections whose every key runs nothing.
ALLOWED_SECTIONS = frozenset({"color", "advice", "gui", "extensions"})

# Keys that run nothing as a boolean, and a program otherwise.
BOOLEAN_ONLY = frozenset({"core.fsmonitor"})

_BOOLEANS = frozenset({"true", "false", "yes", "no", "on", "off", "1", "0", ""})

# The scopes of the repository's own config (an included file has its includer's).
_OWN_SCOPES = frozenset({"local", "worktree"})


@dataclass(frozen=True)
class Risk:
    """Something in the repository that runs a program, in plain words."""

    text: str


def allowed(key: str, value: str) -> bool:
    """Whether config ``key`` (lowercased, as git lists it) set to ``value`` runs nothing."""
    section, _, rest = key.partition(".")
    name = rest.rpartition(".")[2]
    subsection = "." in rest

    if section in ALLOWED_SECTIONS:
        return True

    if subsection:
        keys = ALLOWED_PATTERNS.get(section, frozenset())
        return "*" in keys or name in keys

    if key in BOOLEAN_ONLY:
        return value.strip().lower() in _BOOLEANS

    return key in ALLOWED


def inspect(top: str | Path, common_dir: str | Path) -> list[Risk]:
    """What in the repository whose worktree is ``top`` and common dir ``common_dir``
    runs a program: its own config keys outside the allowlist (included files and
    linked worktrees' too), hooks that aren't samples, worktree records that lead to
    another repository, and submodules' config and hooks. [] if nothing."""
    top, common = Path(top), Path(common_dir)
    risks = _config_risks(top, run_git(top, "config", "--list", "-z", "--show-scope",
                                       "--show-origin", "--includes"), scoped=True)

    for admin in _children(common / "worktrees"):
        if (admin / "config.worktree").is_file():
            risks += _file_risks(top, admin / "config.worktree")

    risks += _hook_risks(top, common / "hooks")
    risks += _worktree_risks(common)

    for module in _module_dirs(common / "modules"):
        risks += _file_risks(top, module / "config")
        risks += _hook_risks(top, module / "hooks")

    return risks


def _config_risks(top: Path, out: str, *, scoped: bool) -> list[Risk]:
    """``git config --list -z --show-origin`` (with ``--show-scope`` if ``scoped``): the
    entries outside the allowlist, from the repository's own scopes."""
    fields = out.split("\0")
    width = 3 if scoped else 2
    risks = []

    for start in range(0, len(fields) - width + 1, width):
        scope = fields[start] if scoped else "local"
        origin, entry = fields[start + width - 2], fields[start + width - 1]
        key, _, value = entry.partition("\n")

        if scope in _OWN_SCOPES and not allowed(key, value):
            shown = f"{key} = {value}" if value else key
            risks.append(Risk(f"{shown} ({_shown(top, Path(origin.removeprefix('file:')))})"))

    return risks


def _file_risks(top: Path, config: Path) -> list[Risk]:
    """The entries of the config file ``config`` (and what it includes) outside the
    allowlist. [] if it can't be read."""
    try:
        out = run_git(top, "config", "--file", str(config), "--list", "-z", "--show-origin",
                      "--includes")
    except GitError:
        return [Risk(f"a config file git can't read ({_shown(top, config)})")]

    return _config_risks(top, out, scoped=False)


def _hook_risks(top: Path, hooks: Path) -> list[Risk]:
    """Each program in the hooks folder ``hooks``: an executable file not ending .sample.
    Windows marks no file executable: there, one git would run by its name, a hook's name
    alone or with .exe."""
    return [Risk(f"hook {entry.name} ({_shown(top, entry)})") for entry in _children(hooks)
            if not entry.name.endswith(".sample") and entry.is_file()
            and _runs(entry)]


def _runs(hook: Path) -> bool:
    if sys.platform == "win32":
        return hook.suffix.lower() in ("", ".exe")

    return os.access(hook, os.X_OK)


def _shown(top: Path, path: Path) -> str:
    """``path`` as the prompt shows it: relative to the worktree ``top`` if inside it,
    as git shows ``.git/config`` (a relative ``path`` is already)."""
    try:
        return path.relative_to(top).as_posix()
    except ValueError:
        return path.as_posix() if not path.is_absolute() else str(path)


def _worktree_risks(common: Path) -> list[Risk]:
    """Each worktree record whose folder holds a repository of its own: the Worktrees
    panel would run ``git status`` there, with that folder's config (spec §4.4)."""
    risks = []
    common = canonical_path(common)

    try:
        worktrees = list_worktrees(common)
    except GitError:
        return []

    for worktree in worktrees:
        folder = Path(worktree.path)

        if folder.name.lower() == ".git":  # a record written with "\\", which git doesn't cut off
            folder = folder.parent

        dot_git = folder / ".git"

        if worktree.missing:
            continue

        # Ours: the main worktree's .git is the common dir; a linked one's .git file
        # names a git dir under <common>/worktrees.
        ours = (canonical_path(dot_git) == common if dot_git.is_dir()
                else _links_back(dot_git, common / "worktrees"))

        if not ours:
            risks.append(Risk(f"a worktree record leads to another repository ({folder})"))

    return risks


def _links_back(dot_git: Path, admin_root: Path) -> bool:
    """Whether the ``.git`` file ``dot_git`` names a git dir under ``admin_root``
    (``<common>/worktrees``), as a linked worktree of this repository does."""
    try:
        line = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return True  # nothing there to run: git sees no repository either

    if not line.startswith("gitdir:"):
        return True

    gitdir = canonical_path(dot_git.parent / line.removeprefix("gitdir:").strip())
    return gitdir.parent == admin_root


def _module_dirs(modules: Path) -> list[Path]:
    """The git dirs of submodules under ``modules`` (``<common>/modules``), nested
    ones too: each folder with a ``HEAD`` and a ``config``."""
    found = []

    for entry in _children(modules):
        if (entry / "HEAD").is_file() and (entry / "config").is_file():
            found.append(entry)
            found += _module_dirs(entry / "modules")
        else:  # a submodule named a/b: modules/a/b
            found += _module_dirs(entry)

    return found


def _children(folder: Path) -> list[Path]:
    """The entries of ``folder``, sorted; [] if it isn't one."""
    try:
        return sorted(Path(entry.path) for entry in os.scandir(folder))
    except OSError:
        return []
