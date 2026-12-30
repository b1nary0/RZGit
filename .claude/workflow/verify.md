# Verify: RZGit

Read by the `verify` skill, which holds the general rules and the order of the stages. Commands run from the worktree root. `rz-workflow` runs the commands named in `config.json`, the same on Windows and Linux. The virtualenv is the main checkout's, and its editable install points there too: the test runner puts your own `src` first, and anything else that imports rzgit needs `PYTHONPATH=src`.

**Tiers** (the user's choice, 2026-12-12). Pick one at the Plan step, say which in the plan and why, and name it in the Result note. If unsure, pick full.
- **Full:** a change to threads, workers, the watchers, timing, the git runner or anything that starts processes, or a security path (config overrides, trust, `safe.directory`, file modes, sockets). Every stage below, with 3 test runs.
- **Light:** everything else: docs, type hints, renames, dead code, test-only changes, and refactors that keep behaviour. 1 test run, plus the mutation checks. A bundle is light only if every issue in it is.
- **Either tier:** the render compare (3) and the real launch (4) run only when the change touches `src/rzgit/ui/`. Otherwise they're `none` (no UI change). The rerun after rebasing is always 1 run.

## 1. Build

none (`config.json`, `commands.build`).

## 2. Tests

The runner, which runs the suite N times and shows the count on a lane's tab:

```
rz-workflow test --runs N
```

Add `-v` to name each test. N is:
- **3** for the full tier;
- **1** for the light tier;
- **1** for the rerun after rebasing, before landing.

**Split runs:** the runner splits each run over 8 processes, one test class at a time: under a minute on Linux, and about 3 minutes instead of 15 or more on Windows, where starting git is slow (RZG-201). Which classes run side by side differs each time.
- A test that fails only sometimes: run it alone, then with `--parts 1`, which runs everything in one process and in order.
- A test must not depend on another class having run first, or on having the machine to itself.
- Exit code 137 names the test that had run longest, which may not be the one using the memory. `--parts 1` finds it.

**The guard:** `rz-workflow test` puts the limits in `config.json` around every run, whole suite or named tests, so a runaway or hung run ends and doesn't stall the lanes. Its last line names the test.
- **Exit code 124:** no test finished for 5 minutes, so it hung. There's no limit on the total time.
- **Exit code 137:** the run went over 6 GB. Look for the leak.
- **Exit code 3:** it crashed. Python's trace of the crash is above the last line.
- **Never cap with `prlimit --as` / `RLIMIT_AS`.** Each thread reserves address space, so the cap stops Qt from starting threads. A `QThreadPool` job then never runs, and `waitForDone()` hangs (RZG-123's suite, 2026-11-30).

The runner stops if `rzgit` doesn't resolve into your worktree.

**Static checks** (RZG-115): `tests.test_static_checks` runs mypy (against `tests/mypy_baseline.txt`) and ruff (over `src/` and `tests/`) with the settings in `pyproject.toml`, so the suite runs them.
- They must run, not skip. Check that `-m mypy --version` and `-m ruff --version` work with the main checkout's virtualenv; if not, install the `dev` extra's pins (README, Setup).
- A change that fixes mypy errors lowers its module's count in the baseline in the same commit; the test asks for it.
- To run only them while working: `rz-workflow test tests.test_static_checks` (a few seconds).

## 3. Compare with base

Only when the change touches `src/rzgit/ui/`; otherwise `none` (no UI change).

An offscreen render of the window, compared with the base:
- a temporary worktree of the base (the skill's rule), and the same render from both;
- a fresh `mktemp -d` settings folder for each run (`XDG_CONFIG_HOME`);
- report the pixels that differ, and look at any difference.

## 4. Real launch

Only when the change touches `src/rzgit/ui/`; otherwise `none` (no UI change).

A real launch against the test repository, with startup timing: `rz-workflow run "$TEST_REPO"`. It runs until the window is closed (or add `--seconds N`), with new settings that keep only the repositories you already trust, so yours don't change. On Linux it has to be Wayland: put `QT_QPA_PLATFORM=wayland` before the command.
- the test repository: `TEST_REPO=$(rz-workflow local get test-repo)`. If that fails, stop and ask the user, then set it with `rz-workflow local set test-repo <path>`;
- anything that writes to a repository uses a scratch clone of it: `git clone --no-hardlinks "$TEST_REPO" <fresh folder>/test-repo`.

## 5. Mutation checks

Break each key piece of the change and confirm a test fails. Run each check through the runner, naming only the tests it concerns, so the lane's tab shows the count:

```
PYTHONDONTWRITEBYTECODE=1 rz-workflow test tests.test_<module>
```

Expect it to fail (exit code 1). Run every test run made while a file is mutated with `PYTHONDONTWRITEBYTECODE=1`: a same-size restore within the same second otherwise leaves a stale `.pyc` that still holds the mutation (RZG-66). If one is suspected, delete that one file by its literal path.

## 6. Other platforms

Windows: a change to a module with a `sys.platform` branch, or to processes, watchers, paths or packaging, needs the suite run on both. A lane runs only the platform it's on: name the other in the Result note. Tests of one platform skip on the other. macOS is RZG-81, outside lanes.

## 7. Report

The Result note, before the Notes: the tier, what was done, any changes from the Decisions, and the test runs (passed out of run), mutation-check results, render difference, and launch timings.
