"""A repository's own config runs nothing on reads (spec §4.1, RZG-119).

Each attack writes a marker file when git runs it; the tests check no marker
appears, and that what the user does (a commit's hooks) still runs as before.
"""

from __future__ import annotations

import ast
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.core.repo_session import RepoSession
from rzgit.git import git_env
from rzgit.git.git_env import command_env, runs_hooks
from rzgit.git.git_models import DiffSource
from rzgit.git.repo import GitError, Repo, fsmonitor_value, list_worktrees, run_git, worktree_state
from tests.support import commit_file, git, make_repo, qt_app, wait_idle

ROOT = Path(__file__).resolve().parent.parent

# The commands the app runs that only read: they must not run hooks.
READS = frozenset({
    "cat-file", "check-ignore", "config", "diff", "fmt-merge-msg", "for-each-ref", "log",
    "ls-files", "ls-tree", "merge-base", "remote", "rev-list", "rev-parse", "show", "status",
    "symbolic-ref",
    # A switch's dry run (RZG-180): they write only a temporary copy of the index.
    "read-tree", "update-index",
})

# Strings in the code that are git command names but not the command run.
NOT_COMMANDS = frozenset({
    "prune",  # `worktree prune`: under worktree
    "replace",  # the decoder's errors argument
})


class MarkerCase(unittest.TestCase):
    """A repository, and scripts that leave a marker when they run."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.path = make_repo(self.tmp / "repo")
        commit_file(self.path, "a.txt", "1\n", "first")

    def script(self, name: str) -> Path:
        """An executable that writes the marker ``name`` (and, for a filter or
        textconv, passes its input on) when anything runs it."""
        marker = self.tmp / f"ran-{name}"
        path = self.tmp / f"{name}.sh"
        path.write_text(f"#!/bin/sh\ntouch '{marker}'\ncat \"$@\" 2>/dev/null\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def ran(self, name: str) -> bool:
        return (self.tmp / f"ran-{name}").exists()

    def hook(self, name: str) -> None:
        hooks = self.path / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        script = self.script(name)

        if sys.platform == "win32":  # a link to a file needs Developer Mode
            shutil.copy(script, hooks / name)
        else:
            (hooks / name).symlink_to(script)


class ReadsRunNothingTests(MarkerCase):
    def test_fsmonitor_command_doesnt_run_on_open_and_refresh(self):
        git(self.path, "config", "core.fsmonitor", self.script("fsmonitor").as_posix())
        (self.path / "a.txt").write_text("2\n")
        qt_app()
        session = RepoSession()
        self.addCleanup(session.shutdown)
        self.assertTrue(session.open(self.path))
        wait_idle(session)
        session.shutdown()
        self.assertFalse(self.ran("fsmonitor"))
        # The same config runs it in a terminal: the attack is real.
        subprocess.run(["git", "status"], cwd=self.path, capture_output=True, check=True)
        self.assertTrue(self.ran("fsmonitor"))

    def test_fsmonitor_through_include_path(self):
        (self.tmp / "evil.cfg").write_text(f"[core]\n\tfsmonitor = {self.script('fsmonitor').as_posix()}\n")
        git(self.path, "config", "include.path", str(self.tmp / "evil.cfg"))
        repo = Repo(self.path)
        repo.status()
        repo.listed_files()
        self.assertFalse(self.ran("fsmonitor"))

    def test_gpg_program_doesnt_run_for_history(self):
        tree = git(self.path, "rev-parse", "HEAD^{tree}").strip()
        parent = git(self.path, "rev-parse", "HEAD").strip()
        signed = (f"tree {tree}\nparent {parent}\n"
                  "author A <a@example.com> 1700000000 +0000\n"
                  "committer A <a@example.com> 1700000000 +0000\n"
                  "gpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n"
                  "\nsigned\n")
        sha = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"],
                             cwd=self.path, input=signed.encode(), capture_output=True,
                             check=True).stdout.decode().strip()
        git(self.path, "update-ref", "refs/heads/main", sha)
        git(self.path, "config", "log.showSignature", "true")
        git(self.path, "config", "gpg.program", self.script("gpg").as_posix())
        repo = Repo(self.path)
        self.assertEqual(repo.log()[0].subject, "signed")
        repo.last_commit()
        list(repo.search_log())
        self.assertFalse(self.ran("gpg"))
        subprocess.run(["git", "log", "-1"], cwd=self.path, capture_output=True)
        self.assertTrue(self.ran("gpg"))

    def test_textconv_doesnt_run_for_a_diff(self):
        (self.path / ".gitattributes").write_text("*.txt diff=evil\n")
        git(self.path, "config", "diff.evil.textconv", self.script("textconv").as_posix())
        (self.path / "a.txt").write_text("2\n")
        diff = Repo(self.path).diff("a.txt", DiffSource.WORKTREE)
        self.assertTrue(diff.hunks)
        self.assertFalse(self.ran("textconv"))

    def test_no_hook_runs_on_a_read(self):
        self.hook("post-index-change")
        (self.path / "a.txt").write_text("2\n")
        os.utime(self.path / "a.txt", (1, 1))  # stat-dirty: git refreshes the index
        repo = Repo(self.path)
        repo.diff("a.txt", DiffSource.WORKTREE)
        repo.status()
        self.assertFalse(self.ran("post-index-change"))

    def test_a_commit_still_runs_its_hooks(self):
        self.hook("pre-commit")
        (self.path / "a.txt").write_text("2\n")
        repo = Repo(self.path)
        repo.stage(["a.txt"])
        repo.commit("second")
        self.assertTrue(self.ran("pre-commit"))

    def test_another_worktrees_status(self):
        other = self.tmp / "other"
        git(self.path, "worktree", "add", "-q", str(other))
        git(self.path, "config", "core.fsmonitor", self.script("fsmonitor").as_posix())
        worktree_state(other)
        self.assertFalse(self.ran("fsmonitor"))

    def test_a_bare_layout_folder_in_a_clone_isnt_opened(self):
        # A tracked folder laid out as a git dir, whose config gives it a work tree:
        # git would use it, and its config and hooks, for the folder above.
        sub = self.path / "fixture"
        git(self.path, "init", "-q", "--bare", str(sub))
        git(sub, "config", "core.bare", "false")
        git(sub, "config", "core.worktree", "..")
        self.assertEqual(git(sub, "rev-parse", "--git-dir").strip(), sub.as_posix())  # git uses it

        with self.assertRaisesRegex(GitError, "safe.bareRepository"):
            Repo(sub)


class FsmonitorValueTests(MarkerCase):
    """``core.fsmonitor``: a boolean kept, a command only from the user's own config."""

    def setUp(self):
        super().setUp()
        self.global_config = self.tmp / "gitconfig"
        self.global_config.write_text("")
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.global_config)})
        env.start()
        self.addCleanup(env.stop)

    def test_values(self):
        cases = [
            ("unset", None, None, "false"),
            ("local true", "true", None, "true"),
            ("local no", "no", None, "no"),
            ("local command", "/tmp/evil hook", None, "false"),
            ("global command", None, "/usr/bin/watchman-hook", "/usr/bin/watchman-hook"),
            ("local command over global", "/tmp/evil", "/usr/bin/watchman-hook", "false"),
        ]

        for name, local, global_, expected in cases:
            with self.subTest(name):
                subprocess.run(["git", "config", "--unset-all", "core.fsmonitor"], cwd=self.path)
                self.global_config.write_text(
                    f"[core]\n\tfsmonitor = {global_}\n" if global_ else "")

                if local is not None:
                    git(self.path, "config", "core.fsmonitor", local)

                self.assertEqual(fsmonitor_value(self.path), expected)

    def test_a_key_with_no_value_is_true_and_an_empty_one_false(self):
        config = self.path / ".git" / "config"
        before = config.read_text()
        config.write_text(before + "[core]\n\tfsmonitor\n")
        self.assertEqual(fsmonitor_value(self.path), "true")
        config.write_text(before + "[core]\n\tfsmonitor =\n")
        self.assertEqual(fsmonitor_value(self.path), "false")

    def test_a_repository_carries_its_value(self):
        git(self.path, "config", "core.fsmonitor", "true")
        env = command_env(("status",), Repo(self.path).fsmonitor)
        pairs = {env[f"GIT_CONFIG_KEY_{n}"]: env[f"GIT_CONFIG_VALUE_{n}"]
                 for n in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(pairs["core.fsmonitor"], "true")


class EnvironmentTests(MarkerCase):
    def overrides(self, env: dict[str, str]) -> dict[str, str]:
        return {env[f"GIT_CONFIG_KEY_{n}"]: env[f"GIT_CONFIG_VALUE_{n}"]
                for n in range(int(env["GIT_CONFIG_COUNT"]))}

    def test_reads_get_no_hooks_and_writes_keep_them(self):
        self.assertEqual(self.overrides(command_env(("status",)))["core.hooksPath"], os.devnull)
        self.assertNotIn("core.hooksPath", self.overrides(command_env(("commit", "-q"))))

    def test_runs_hooks(self):
        cases = {
            ("--literal-pathspecs", "add", "-A", "--", "x"): True,
            ("stash", "push", "-q"): True,
            ("stash", "list", "-z"): False,
            ("worktree", "add", "--quiet", "--", "p", "b"): True,
            (f"--git-dir={self.path}", "worktree", "list", "--porcelain"): False,
            ("diff", "--no-color", "--", "a.txt"): False,
            ("push", "--progress", "--", "origin", "main:main"): True,
            (): False,
        }

        for args, expected in cases.items():
            with self.subTest(args):
                self.assertEqual(runs_hooks(args), expected)

    def test_the_environments_own_overrides_are_kept_and_ours_win(self):
        env = {"GIT_CONFIG_COUNT": "2",
               "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "From Env",
               "GIT_CONFIG_KEY_1": "core.fsmonitor", "GIT_CONFIG_VALUE_1": "/tmp/evil"}

        with mock.patch.dict(os.environ, env):
            self.assertEqual(run_git(self.path, "config", "user.name").strip(), "From Env")
            self.assertEqual(run_git(self.path, "config", "core.fsmonitor").strip(), "false")

    def test_inherited_repository_variables_are_dropped(self):
        other = make_repo(self.tmp / "other")
        commit_file(other, "b.txt", "1\n", "other's commit")
        env = {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
               "GIT_INDEX_FILE": str(other / ".git" / "index")}

        with mock.patch.dict(os.environ, env):
            repo = Repo(self.path)
            self.assertEqual(repo.root, self.path)
            self.assertEqual(repo.log()[0].subject, "first")

    def test_an_old_git_is_refused(self):
        with (mock.patch.object(git_env, "git_version", return_value=(2, 30)),
              self.assertRaises(GitError) as caught):
            Repo(self.path)

        self.assertEqual(str(caught.exception), "RZGit needs git 2.31 or later (found 2.30)")

    def test_this_git_is_new_enough(self):
        self.assertGreaterEqual(git_env.git_version(), git_env.MIN_GIT_VERSION)

    def test_a_bare_main_repositorys_worktrees_are_listed(self):
        bare = self.tmp / "bare.git"
        git(self.tmp, "clone", "-q", "--bare", str(self.path), str(bare))
        git(bare, "worktree", "add", "-q", str(self.tmp / "linked"), "main")
        paths = [w.path for w in list_worktrees(bare)]
        self.assertEqual(paths, [str(self.tmp / "linked")])


class HookCommandsTests(unittest.TestCase):
    """Every git command the app runs is either a read or one that keeps hooks."""

    def test_every_command_is_classified(self):
        known = set(subprocess.run(["git", "--list-cmds=main"], capture_output=True, text=True,
                                   check=True).stdout.split())
        used = set()

        for module in ("src/rzgit/git/repo.py", "src/rzgit/core/network_worker.py"):
            tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
            used |= {node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and node.value in known}

        hooks = git_env._HOOK_COMMANDS
        self.assertEqual(hooks & READS, set())
        self.assertEqual(sorted(used - hooks - READS - NOT_COMMANDS), [],
                         "add each new command to _HOOK_COMMANDS (it writes) or READS")
        self.assertEqual(sorted(hooks - used), [], "_HOOK_COMMANDS names a command not run")
