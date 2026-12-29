<!-- What RZGit adds to the shared lane prompt (the `lanes` skill). To see the result:
rz-workflow lane start RZG-1 --dir . --dry-run -->

## About

RZGit is a PySide6 git client for Linux and Windows.

## Setting up the worktree

Nothing to build. The shared virtualenv is in the main checkout, and its editable install points at the main checkout's `src`, so your own `src` has to come first:

- **Tests:** always through the runner, including targeted runs while building, so your tab shows the count: `rz-workflow test --runs 1 [-v] [tests.test_<module> ...]` from your worktree. It uses the shared virtualenv and your own `src`. `rz-workflow test` also ends a run that hangs or uses too much memory (verify.md, "Tests"), so never call `run_tests.py` or `python -m unittest` directly.
- **Launching it:** `rz-workflow run [repository]`, which uses your own `src` and leaves the user's settings alone.
- **Any other script that imports rzgit:** run it with the virtualenv's Python and `PYTHONPATH=src`, or have it insert your worktree's `src` at `sys.path[0]`. Check once that `rzgit.__file__` resolves into your worktree.

## Review and plan

- The plan names the verify tier (verify.md, "Tiers").

## Commit

- **A bundle** (several small related issues grouped by the coordinator, written `[a+b]`): one review, one plan, one verify and one landing for all of them, with one commit per issue, in order, each titled for its own issue. A later change is amended into that issue's commit.

## Before the fast-forward

- A bundle: the version bump goes into its last commit.

## After landing

- A bundle: set each issue Done, with its own hash.

## Rules

- docs/ARCHITECTURE.md is a short rulebook: edit it only when your issue changes a rule, and only that rule.
- No hard-coded colours outside ui/theme (an architecture test enforces it). Keep the git/ → core/ → ui/ layering. Panels never run git.
- The test repository comes from `rz-workflow local get test-repo`; if it isn't set, ask the user. Anything that writes to a repository uses a scratch clone of it, never the test repository itself. Timings are noisy while other lanes run.
