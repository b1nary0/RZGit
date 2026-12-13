"""TrustGate: a repository opens only if the user trusts it (spec §4.1, RZG-122).

One for the app, shared by every window's session. A repository is inspected once,
before its first load: with nothing in its own config or hooks that runs a program,
it is trusted silently; otherwise the user is asked (the UI's ``ask``). Trusted
repositories are kept by canonical common dir, so every worktree of one is trusted.
git's refusal of a folder another user owns goes through the same question.
No widgets: ``ui/trust_dialog.py`` asks.

Every route that opens a repository goes through it: ``RepoSession.open`` with its
``trust_gate`` (set by AppWindows for each window's session), and
``AppWindows.open`` and ``MainWindow.open_repo``, which read the folder first to find
a window. So the command line, the last repository, Open, Recent and the Worktrees
panel all ask. A session without a gate (tests, a commit window, whose repository
is open already) opens as before. Restricted mode (open, but run nothing) isn't
offered.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rzgit.core.app_settings import AppSettings
from rzgit.git.git_env import allow_directories, allowing_directory, ownership_refusal
from rzgit.git.repo import (
    GitError,
    Repo,
    canonical_path,
)
from rzgit.git.repo_trust import Risk, inspect


@dataclass(frozen=True)
class TrustRequest:
    """What the user is asked about: the repository's folder, what in it runs a
    program, and whether another user owns it."""

    folder: Path
    risks: tuple[Risk, ...]
    other_owner: bool = False

    @property
    def name(self) -> str:
        return self.folder.name


# The UI's question: True to trust and open.
Ask = Callable[[TrustRequest], bool]


class TrustGate:
    def __init__(self, settings: AppSettings | None = None):
        """``settings``: where trust is kept; in memory if not given (tests)."""
        self._settings = settings
        self._trusted = set(settings.trusted_repos) if settings is not None else set()
        self._safe = list(settings.safe_directories) if settings is not None else []
        allow_directories(self._safe)

    def trusted(self, repo: Repo) -> bool:
        return str(canonical_path(repo.common_dir)) in self._trusted

    def repo(self, path: str | Path, ask: Ask | None) -> Repo | None:
        """The repository at ``path``, if the user trusts it: trusted already, nothing
        in it runs a program (then trusted from now on), or ``ask`` says yes. None
        if the user said no, or there is no ``ask`` to say yes. Raises ``GitError``
        as ``Repo(path)`` does (not a repository, git too old, …)."""
        try:
            repo = Repo(path)
        except GitError as exc:
            folder = ownership_refusal(exc)

            if folder is None:
                raise

            return self._other_owner(path, folder, ask)

        return repo if self.check(repo, ask) else None

    def check(self, repo: Repo, ask: Ask | None) -> bool:
        """Whether ``repo`` may open: trusted, or made so (silently, or by ``ask``)."""
        if self.trusted(repo):
            return True

        risks = tuple(inspect(repo.root, repo.common_dir))

        if risks and not _asked(ask, TrustRequest(repo.root, risks)):
            return False

        self._trust(repo)
        return True

    def _other_owner(self, path: str | Path, folder: Path, ask: Ask | None) -> Repo | None:
        """git refused ``folder`` (another user owns it): ask, with what it holds."""
        with allowing_directory(folder):
            repo = Repo(path)
            risks = tuple(inspect(repo.root, repo.common_dir))

        if not _asked(ask, TrustRequest(folder, risks, other_owner=True)):
            return None

        self._safe.append(str(folder))
        allow_directories([folder])
        self._trust(repo)

        if self._settings is not None:
            self._settings.safe_directories = list(self._safe)

        return repo

    def _trust(self, repo: Repo) -> None:
        self._trusted.add(str(canonical_path(repo.common_dir)))

        if self._settings is not None:
            self._settings.trusted_repos = sorted(self._trusted)


def _asked(ask: Ask | None, request: TrustRequest) -> bool:
    """``ask``'s answer; no without one (a session with no window can't ask)."""
    return ask is not None and ask(request)
