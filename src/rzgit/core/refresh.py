"""The parts of a repository's data, and what each command reloads (spec §4.1,
RZG-137).

``RELOADS`` is the one table of what each ``CommandKind`` changes: its job loads
those parts after running it. ``reloads(command)`` reads it, with its one exception
in one place: New Branch that also switches reloads what Switch does.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Flag, auto
from types import MappingProxyType

from rzgit.core.git_commands import CommandKind, GitCommand
from rzgit.git.git_models import Outgoing, Remotes


class Refresh(Flag):
    """Which parts of the repository's data to reload."""

    HEAD = auto()
    BRANCHES = auto()
    REFS = auto()  # branches and tags with their commits (History's labels); with BRANCHES or HISTORY
    HISTORY = auto()
    STATUS = auto()
    COUNT = auto()  # commits reachable from HEAD; never in the same job as HISTORY
    STASHES = auto()
    REMOTES = auto()  # the remotes' names and remote.pushDefault (spec §4.1)
    WORKSPACE_FILES = auto()  # tracked *.code-workspace files (spec §4.1, RZG-96)
    OUTGOING = auto()  # the current branch's commits a push would send; with BRANCHES (RZG-178)
    # (after REFS in PARTS: it reads whether any remote-tracking branch is there)
    ALL = (HEAD | BRANCHES | REFS | HISTORY | STATUS | STASHES | COUNT | REMOTES | WORKSPACE_FILES
           | OUTGOING)
    LAST_COMMIT = auto()  # HEAD's message, for amending: only when asked for, not in ALL


# Reset by open(): emitted for the new repo even if equal.
RESET = Refresh.ALL | Refresh.LAST_COMMIT

# The order parts load and emit in (spec §4.1), and their value with no repo.
PARTS = (Refresh.HEAD, Refresh.BRANCHES, Refresh.REFS, Refresh.OUTGOING, Refresh.HISTORY,
         Refresh.STATUS, Refresh.STASHES, Refresh.COUNT, Refresh.REMOTES, Refresh.WORKSPACE_FILES,
         Refresh.LAST_COMMIT)
EMPTY: Mapping[Refresh, object] = MappingProxyType({
    Refresh.HEAD: (None, None),  # (branch, sha): two values, two signals (spec §4.1)
    Refresh.BRANCHES: (),
    Refresh.OUTGOING: Outgoing(),
    Refresh.REFS: (),
    Refresh.HISTORY: (),
    Refresh.STATUS: (),
    Refresh.STASHES: (),
    Refresh.COUNT: None,
    Refresh.REMOTES: Remotes(),
    Refresh.WORKSPACE_FILES: (),
    Refresh.LAST_COMMIT: None,
})

# What a new commit changes: Commit and Amend (RZG-156).
_NEW_COMMIT = Refresh.HEAD | Refresh.BRANCHES | Refresh.HISTORY | Refresh.STATUS | Refresh.COUNT

RELOADS: Mapping[CommandKind, Refresh] = MappingProxyType({
    CommandKind.STAGE: Refresh.STATUS,
    CommandKind.UNSTAGE: Refresh.STATUS,
    CommandKind.STAGE_ALL: Refresh.STATUS,
    CommandKind.UNSTAGE_ALL: Refresh.STATUS,
    CommandKind.DISCARD: Refresh.STATUS,
    CommandKind.STAGE_LINES: Refresh.STATUS,
    CommandKind.UNSTAGE_LINES: Refresh.STATUS,
    CommandKind.DISCARD_LINES: Refresh.STATUS,
    CommandKind.COMMIT: _NEW_COMMIT,
    CommandKind.AMEND: _NEW_COMMIT,
    CommandKind.SWITCH: Refresh.ALL,
    CommandKind.CHECK_SWITCH: Refresh(0),  # a dry run: nothing changed (RZG-180)
    CommandKind.CREATE_BRANCH: Refresh.BRANCHES,  # with ``switch``: what Switch does
    CommandKind.RENAME_BRANCH: Refresh.HEAD | Refresh.BRANCHES,
    CommandKind.DELETE_BRANCH: Refresh.BRANCHES,
    CommandKind.MERGE: Refresh.ALL,
    CommandKind.REBASE: Refresh.ALL,
    CommandKind.DELETE_TAG: Refresh.REFS,
    CommandKind.PULL: Refresh.ALL,
    CommandKind.STASH_PUSH: Refresh.STATUS | Refresh.STASHES,
    CommandKind.STASH_APPLY: Refresh.STATUS | Refresh.STASHES,
    CommandKind.STASH_DROP: Refresh.STASHES,
    CommandKind.WORKTREE_ADD: Refresh.BRANCHES,
    CommandKind.WORKTREE_REMOVE: Refresh.BRANCHES,
    CommandKind.WORKTREE_PRUNE: Refresh.BRANCHES,
})


def reloads(command: GitCommand) -> Refresh:
    """The parts ``command``'s job loads after running it: what it changes."""
    if command.kind is CommandKind.CREATE_BRANCH and command.switch:
        return RELOADS[CommandKind.SWITCH]

    return RELOADS[command.kind]
