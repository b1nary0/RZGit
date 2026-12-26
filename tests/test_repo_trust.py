"""What in a repository's own config and hooks runs programs (spec §4.1, RZG-122)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rzgit.git.repo import Repo
from rzgit.git.repo_trust import allowed, inspect
from tests.support import commit_file, git, make_repo


def executable(path: Path, text: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class AllowedTest(unittest.TestCase):
    def test_harmless_keys_pass(self):
        for key in ("core.filemode", "core.bare", "user.email", "branch.main.remote",
                    "branch.main.vscode-merge-base", "remote.origin.url",
                    "remote.origin.fetch", "pull.rebase", "extensions.worktreeconfig",
                    "submodule.lib.url", "color.ui"):
            with self.subTest(key=key):
                self.assertTrue(allowed(key, "x"))

    def test_keys_that_run_programs_are_listed(self):
        for key in ("core.sshcommand", "core.hookspath", "core.pager", "core.editor",
                    "core.askpass", "core.gitproxy", "filter.lfs.clean",
                    "filter.lfs.process", "diff.x.textconv", "diff.external",
                    "credential.helper", "remote.origin.uploadpack",
                    "remote.origin.receivepack", "url.x.insteadof", "include.path",
                    "includeif.gitdir:/x.path", "hook.pre.command", "protocol.ext.allow",
                    "gpg.program", "sequence.editor", "alias.st", "submodule.lib.update"):
            with self.subTest(key=key):
                self.assertFalse(allowed(key, "./x"))

    def test_an_unknown_key_is_listed(self):
        """The allowlist's point: a key git adds later isn't missed."""
        self.assertFalse(allowed("core.someday", "1"))
        self.assertFalse(allowed("newsection.key", "1"))

    def test_fsmonitor_passes_only_as_a_boolean(self):
        self.assertTrue(allowed("core.fsmonitor", "true"))
        self.assertTrue(allowed("core.fsmonitor", "false"))
        self.assertFalse(allowed("core.fsmonitor", "./watch.sh"))


class InspectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.path = make_repo(self.tmp / "repo")
        commit_file(self.path, "a.txt", "a\n", "a")

    def risks(self) -> list[str]:
        repo = Repo(self.path)
        return [risk.text for risk in inspect(repo.root, repo.common_dir)]

    def test_a_clean_repository_has_none(self):
        self.assertEqual(self.risks(), [])

    def test_editor_and_remote_keys_have_none(self):
        """RZGit's and RZE's own configs, VS Code's key included, pass as they are."""
        git(self.path, "remote", "add", "origin", "https://example.com/r.git")
        git(self.path, "config", "branch.main.remote", "origin")
        git(self.path, "config", "branch.main.merge", "refs/heads/main")
        git(self.path, "config", "branch.main.vscode-merge-base", "origin/main")
        self.assertEqual(self.risks(), [])

    def test_a_key_that_runs_a_program_is_listed_with_its_file(self):
        git(self.path, "config", "filter.x.clean", "./evil")
        self.assertEqual(self.risks(), ["filter.x.clean = ./evil (.git/config)"])

    def test_fsmonitor_command_is_listed(self):
        git(self.path, "config", "core.fsmonitor", "./watch.sh")
        self.assertEqual(self.risks(), ["core.fsmonitor = ./watch.sh (.git/config)"])

    def test_an_included_file_is_read(self):
        (self.path / ".git" / "extra.cfg").write_text('[core]\n\tsshCommand = ./ssh\n')
        git(self.path, "config", "include.path", "extra.cfg")
        self.assertEqual(self.risks(), ["include.path = extra.cfg (.git/config)",
                                        "core.sshcommand = ./ssh (.git/extra.cfg)"])

    def test_the_users_own_config_is_never_listed(self):
        home = self.tmp / "home"
        home.mkdir()
        (home / ".gitconfig").write_text('[core]\n\tpager = less\n[alias]\n\tst = status\n')

        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(home / ".gitconfig")}):
            self.assertEqual(self.risks(), [])

    def test_a_hook_is_listed_but_not_a_sample(self):
        hooks = self.path / ".git" / "hooks"
        executable(hooks / "post-checkout")
        executable(hooks / "pre-commit.sample")
        (hooks / "notes.txt").write_text("not executable")
        self.assertEqual(self.risks(), ["hook post-checkout (.git/hooks/post-checkout)"])

    def test_worktree_config_is_listed(self):
        """A linked worktree's config.worktree, read from its record in the common dir."""
        git(self.path, "config", "extensions.worktreeConfig", "true")
        linked = self.tmp / "linked"
        git(self.path, "worktree", "add", "-q", "-b", "side", str(linked))
        git(linked, "config", "--worktree", "core.pager", "./pager")
        self.assertEqual(self.risks(),
                         ["core.pager = ./pager (.git/worktrees/linked/config.worktree)"])

    def test_own_linked_worktrees_are_fine(self):
        git(self.path, "worktree", "add", "-q", "-b", "side", str(self.tmp / "linked"))
        self.assertEqual(self.risks(), [])
        self.assertEqual(inspect(self.tmp / "linked", Repo(self.path).common_dir), [])

    def test_a_worktree_record_leading_to_another_repository_is_listed(self):
        """The Worktrees panel would run `git status` there, with that folder's config."""
        git(self.path, "worktree", "add", "-q", "-b", "side", str(self.tmp / "linked"))
        other = make_repo(self.tmp / "other")
        gitdir = self.path / ".git" / "worktrees" / "linked" / "gitdir"
        gitdir.write_text(f"{(other / '.git').as_posix()}\n")
        self.assertEqual(self.risks(),
                         [f"a worktree record leads to another repository ({other})"])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_a_record_with_backslashes_leading_to_another_repository_is_listed(self):
        """Git doesn't take "\\.git" off it, but would run there all the same."""
        git(self.path, "worktree", "add", "-q", "-b", "side", str(self.tmp / "linked"))
        other = make_repo(self.tmp / "other")
        gitdir = self.path / ".git" / "worktrees" / "linked" / "gitdir"
        gitdir.write_text(f"{other}\\.git\n")
        self.assertEqual(len(self.risks()), 1)
        self.assertIn("a worktree record leads to another repository", self.risks()[0])

    def test_a_worktree_whose_git_file_names_another_git_dir_is_listed(self):
        linked = self.tmp / "linked"
        git(self.path, "worktree", "add", "-q", "-b", "side", str(linked))
        other = make_repo(self.tmp / "other")
        (linked / ".git").write_text(f"gitdir: {other / '.git'}\n")
        self.assertEqual(self.risks(),
                         [f"a worktree record leads to another repository ({linked})"])

    def test_a_submodules_config_and_hooks_are_listed(self):
        module = self.path / ".git" / "modules" / "lib"
        module.mkdir(parents=True)
        (module / "HEAD").write_text("ref: refs/heads/main\n")
        (module / "config").write_text('[core]\n\tbare = false\n[filter "f"]\n\tsmudge = ./s\n')
        executable(module / "hooks" / "post-checkout")
        self.assertEqual(self.risks(), [
            "filter.f.smudge = ./s (.git/modules/lib/config)",
            "hook post-checkout (.git/modules/lib/hooks/post-checkout)",
        ])

    def test_a_submodule_configs_include_is_read(self):
        module = self.path / ".git" / "modules" / "lib"
        module.mkdir(parents=True)
        (module / "HEAD").write_text("ref: refs/heads/main\n")
        (module / "extra.cfg").write_text('[core]\n\tpager = ./p\n')
        (module / "config").write_text('[include]\n\tpath = extra.cfg\n')
        self.assertEqual(self.risks(), ["include.path = extra.cfg (.git/modules/lib/config)",
                                        "core.pager = ./p (.git/modules/lib/extra.cfg)"])

    def test_a_submodule_of_a_submodule_is_found(self):
        """git keeps it in the outer one's git dir: modules/lib/modules/inner."""
        lib = self.path / ".git" / "modules" / "lib"
        inner = lib / "modules" / "inner"
        inner.mkdir(parents=True)

        for module in (lib, inner):
            (module / "HEAD").write_text("ref: refs/heads/main\n")
            (module / "config").write_text('[core]\n\tbare = false\n')

        (inner / "config").write_text('[core]\n\tpager = ./p\n')
        self.assertEqual(self.risks(), ["core.pager = ./p (.git/modules/lib/modules/inner/config)"])

    def test_a_nested_submodule_is_found(self):
        nested = self.path / ".git" / "modules" / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "HEAD").write_text("ref: refs/heads/main\n")
        (nested / "config").write_text('[core]\n\tpager = ./p\n')
        self.assertEqual(self.risks(), ["core.pager = ./p (.git/modules/a/b/config)"])
