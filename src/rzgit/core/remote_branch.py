"""The remote-tracking branches, and what checking one out does (spec §5.4, RZG-67).
Plain Python, no Qt.

- ``remote_branches``: each configured remote's branches, from the session's refs,
  in the remotes' order, then by name. ``<remote>/HEAD`` is left out, and so are the
  refs of a remote that's no longer configured. A remote's name may hold "/", so a
  ref is matched to the longest remote name it starts with.
- ``RemoteBranch.checkout``: what choosing it does, given the local branches. A
  local branch of its name is never moved: it is switched to if it tracks this
  remote branch, else the remote branch can't be checked out.
- ``RemoteBranch.is_default``: whether it's its remote's default branch, the one
  ``<remote>/HEAD`` points at (RZG-181: it can't be deleted from RZGit). A clone with
  no ``<remote>/HEAD`` has none.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from rzgit.git.git_models import Branch, Ref

REMOTES = "refs/remotes/"


class Checkout(StrEnum):
    """What checking out a remote branch does."""

    NEW = "new"  # make a local branch of its name, tracking it, and switch to it
    LOCAL = "local"  # the local branch of its name tracks it: switch to that one
    CURRENT = "current"  # ... and that one is the current branch: nothing to do
    TAKEN = "taken"  # a local branch of its name tracks something else


@dataclass(frozen=True, slots=True)
class RemoteBranch:
    remote: str  # "origin"
    name: str  # "feature/x": the branch's name on the remote, and its local branch's

    @property
    def short(self) -> str:
        """``origin/feature/x``, as git shows it and a local branch's upstream names it."""
        return f"{self.remote}/{self.name}"

    @property
    def ref(self) -> str:
        """Its full refname, which only a remote-tracking branch can be (RZG-124)."""
        return REMOTES + self.short

    @classmethod
    def of(cls, short: str, remotes: Iterable[str]) -> RemoteBranch | None:
        """The remote branch ``short`` (``origin/x``) names, or None if no
        configured remote has it."""
        remote = max((r for r in remotes if short.startswith(r + "/")), key=len, default=None)

        if remote is None or short == remote + "/HEAD" or len(short) == len(remote) + 1:
            return None

        return cls(remote, short[len(remote) + 1:])

    def checkout(self, branches: Iterable[Branch]) -> Checkout:
        """What choosing it does, given the local ``branches``."""
        local = next((b for b in branches if b.name == self.name), None)

        if local is None:
            return Checkout.NEW
        if local.upstream != self.short:
            return Checkout.TAKEN

        return Checkout.CURRENT if local.is_current else Checkout.LOCAL

    def is_default(self, refs: Iterable[Ref]) -> bool:
        """Whether ``<remote>/HEAD`` in ``refs`` points at it."""
        head = f"{REMOTES}{self.remote}/HEAD"
        return any(ref.name == head and ref.target == self.ref for ref in refs)


def remote_branches(refs: Iterable[Ref], remotes: Iterable[str]) -> tuple[RemoteBranch, ...]:
    """The remote branches of ``refs``, by remote in ``remotes``' order, then by name."""
    remotes = tuple(remotes)
    found = [b for ref in refs if ref.name.startswith(REMOTES)
             if (b := RemoteBranch.of(ref.name[len(REMOTES):], remotes)) is not None]
    return tuple(sorted(found, key=lambda b: (remotes.index(b.remote), b.name)))
