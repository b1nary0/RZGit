# Verify: RZGit

Read by the `verify` skill (`.claude/skills/verify/SKILL.md`), which holds the general rules and the order of the stages. Per repository, never synced. Commands run from the worktree root; the shared venv's editable install points at the main checkout, so put your own `src` first (`PYTHONPATH=src`).

**Tiers** (the user's choice, 2026-12-12). Pick one at the Plan step, say which in the plan and why, and name it in the Result note. If unsure, pick full.
- **Full:** a change to threads, workers, the watchers, timing, the git runner or anything that starts processes, or a security path (config overrides, trust, `safe.directory`, file modes, sockets). Every stage below, with 3 test runs.
- **Light:** everything else: docs, type hints, renames, dead code, test-only changes, and refactors that keep behaviour. 1 test run, plus the mutation checks. A bundle is light only if every issue in it is.
- **Either tier:** the render compare (3) and the real launch (4) run only when the change touches `src/rzgit/ui/`. Otherwise they're `none` (no UI change). The rerun after rebasing is always 1 run.

## 1. Build

none: Python, nothing to compile. The tests import every module.

## 2. Tests

The runner, which runs the suite N times and shows the count on a lane's tab:

```
PYTHONPATH=src timeout $((N * 900)) systemd-run --user --scope --quiet -p MemoryMax=6G -p MemorySwapMax=0 /home/JPOD/dev/RZGit/.venv/bin/python /home/JPOD/dev/RZGit/.claude/workflow/run_tests.py --runs N
```

Add `-v` to name each test. N is:
- **3** for the full tier;
- **1** for the light tier;
- **1** for the rerun after rebasing, before landing.

**The guard:** every test run, whole suite or named tests, runs under `timeout` and a memory cap, so a runaway or hung run fails and doesn't stall the lanes.
- **The time limit:** 15 minutes per run (`$((N * 900))` seconds). Exit code 124 means it hung; find the test with `-v`.
- **The memory cap:** a cgroup (`systemd-run --scope`, `MemoryMax=6G`, no swap). Exit code 137 means the run went over; look for the leak.
- **Never cap with `prlimit --as` / `RLIMIT_AS`.** Each thread reserves address space, so the cap stops Qt from starting threads. A `QThreadPool` job then never runs, and `waitForDone()` hangs (RZG-123's suite, 2026-11-30).

Check once that `rzgit.__file__` resolves into your worktree.

**Static checks** (RZG-115): `tests.test_static_checks` runs mypy (against `tests/mypy_baseline.txt`) and ruff (over `src/` and `tests/`) with the settings in `pyproject.toml`, so the suite runs them.
- They must run, not skip. Check that `/home/JPOD/dev/RZGit/.venv/bin/python -m mypy --version` and `-m ruff --version` work; if not, install the `dev` extra's pins (README, Setup).
- A change that fixes mypy errors lowers its module's count in the baseline in the same commit; the test asks for it.
- To run only them while working: `run_tests.py tests.test_static_checks` (a few seconds).

## 3. Compare with base

Only when the change touches `src/rzgit/ui/`; otherwise `none` (no UI change).

An offscreen render of the window, compared with the base:
- a temporary worktree of the base (the skill's rule), and the same render from both;
- a fresh `mktemp -d` settings folder for each run (`XDG_CONFIG_HOME`);
- report the pixels that differ, and look at any difference.

## 4. Real launch

Only when the change touches `src/rzgit/ui/`; otherwise `none` (no UI change).

A real Wayland launch (`QT_QPA_PLATFORM=wayland`) against the test repository, with startup timing:
- the test repository: `TEST_REPO=$(python3 /home/JPOD/dev/RZGit/.claude/skills/local-settings/local_settings.py get test-repo)`. If that fails, stop and ask the user, then set it with `/local-settings set test-repo <path>`;
- anything that writes to a repository uses a scratch clone of it: `git clone --no-hardlinks "$TEST_REPO" <fresh folder>/test-repo`.

## 5. Mutation checks

Break each key piece of the change and confirm a test fails. Run each check through the runner, naming only the tests it concerns, so the lane's tab shows the count:

```
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src timeout 900 systemd-run --user --scope --quiet -p MemoryMax=6G -p MemorySwapMax=0 /home/JPOD/dev/RZGit/.venv/bin/python /home/JPOD/dev/RZGit/.claude/workflow/run_tests.py tests.test_<module>
```

Expect it to fail (exit code 1). Run every test run made while a file is mutated with `PYTHONDONTWRITEBYTECODE=1`: a same-size restore within the same second otherwise leaves a stale `.pyc` that still holds the mutation (RZG-66). If one is suspected, delete that one file by its literal path.

## 6. Other platforms

Windows: a change to a module with a `sys.platform` branch, or to processes, watchers, paths or packaging, needs the suite run there too (`.venv\Scripts\python -m unittest discover -s tests -t .`). A lane can't: say so in the Result note. Tests of one platform skip on the other. macOS is RZG-81, outside lanes.

## 7. Report

The Result note, before the Notes: the tier, what was done, any changes from the Decisions, and the test runs (passed out of run), mutation-check results, render difference, and launch timings.
