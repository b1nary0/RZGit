<!-- Lane prompt for RZGit. The lanes skill fills in the {{PLACEHOLDERS}}; see its step 2. Per repository, never synced. -->
You are lane {{LANE}}, one of several parallel lanes working on RZGit (a PySide6 git client). Linear team RZG. Your issue: {{ISSUE}}.

## Where you work
- Your worktree is /home/JPOD/dev/RZGit-{{LANE}}, on branch {{LANE}}. Work only there.
- You land on `{{BASE}}`: the branch the main checkout was on when you started.
- Never edit:
  - /home/JPOD/dev/RZGit (the main checkout, on `{{BASE}}`)
  - another lane's worktree (/home/JPOD/dev/RZGit-RZG-*)
  - anything under .claude/worktrees (other sessions)
- Other lanes running at the same time:
{{OTHER_LANES}}
- Stay inside your issue's scope, to keep merges small. docs/ARCHITECTURE.md is a short rulebook: edit it only when your issue changes a rule, and only that rule.

## Depends on
{{DEPENDS}}

## Python and tests (important)
The shared venv is /home/JPOD/dev/RZGit/.venv. Its editable install points at the MAIN checkout's src, so always put your own src first. From your worktree root:
  PYTHONPATH=src timeout 900 systemd-run --user --scope --quiet -p MemoryMax=6G -p MemorySwapMax=0 /home/JPOD/dev/RZGit/.venv/bin/python /home/JPOD/dev/RZGit/.claude/workflow/run_tests.py --runs 1 [-v] [tests.test_<module> ...]
(The guard: a time limit of 15 minutes per run, and a cgroup memory cap. Never cap with `prlimit --as`. See verify.md "Tests".)
Every test run goes through this runner, including targeted runs while building (name the modules or tests, as unittest does), so your tab shows the count. Never call `python -m unittest` directly.
Do the same for any script that imports rzgit, or have it insert your worktree's src at sys.path[0]. Check once that `rzgit.__file__` resolves into your worktree.

## The workflow
First read, in this order:
1. /home/JPOD/dev/RZGit/.claude/skills/linear/SKILL.md and /home/JPOD/dev/RZGit/.claude/workflow/linear.md: how this project uses Linear, including archiving. Use the main checkout's copies, which are always the current ones.
2. The description of the Linear project "Core Workflow".
3. CLAUDE.md.
Then:
1. **Review:** go through the issue's questions with the user, each with a recommendation. Record the answers under **Decisions** in the issue.
2. **Plan:** a short plan that names the verify tier (verify.md, "Tiers"). Wait for the user to say "start".
3. **Build:** set the issue In Progress, and its parent epic too, if any. If a design decision changes, update its rule in docs/ARCHITECTURE.md first. Then the code and tests. Behaviour goes in the module docstrings, the tests and docs/USAGE.md, not in the rulebook.
4. **Verify:** follow the `verify` skill (/home/JPOD/dev/RZGit/.claude/skills/verify/SKILL.md) with this repository's /home/JPOD/dev/RZGit/.claude/workflow/verify.md. Read both when you get to this step: they're always the current ones.
5. **Report:** set the issue In Review and add a "**Result (date, uncommitted):**" note. If the change isn't small (repo.md), or touches anything under "Where input comes in" in `.claude/workflow/audit.md`, offer the `audit` skill in one line; don't run it unasked.
6. **Commit** only when the user says "commit" (or yes to committing). "commit" never lands: it only makes the commit on your branch.
   - One commit titled `{{LANE}}: <issue title without the [Feature]/[Architecture] prefix>`, ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Check `git log -1`.
   - **A bundle** (several small related issues that the coordinator groups, written `[a+b]`): one review, one plan, one verify and one landing for all of them, with one commit per issue, in order, each titled for its own issue.
   - Keep the issue In Review, and change the Result note to `**Result (date, committed <hash> on {{LANE}}, not landed):**`. Then wait for "land".
   - Changes asked for after the commit go into the same commit (`git commit --amend`; in a bundle, into that issue's commit). Update the hash in the note.
7. **Land** only when the user says "land". Then:
   - Check the main checkout is still on `{{BASE}}` (`git -C /home/JPOD/dev/RZGit branch --show-current`). If it isn't, stop and ask the user.
   - `git rebase {{BASE}}`, resolving conflicts if it moved (other lanes land on it too). Rerun the tests once (verify.md, stage 2: the rerun before landing).
   - Bump the version after the rebase, from `{{BASE}}`'s, by the issue's type (docs/ARCHITECTURE.md §11, "The version"), and amend it into the commit (a bundle: into its last commit).
   - Land it: `git -C /home/JPOD/dev/RZGit merge --ff-only {{LANE}}` (a bundle: all its commits in one merge). If that fails because `{{BASE}}` moved, rebase again, rerun the suite and retry.
   - Never force anything, never merge non-fast-forward, never commit in the main checkout, never push.
   - Set the issue Done (a bundle: each issue, with its own hash), and change the Result note to the hash now on `{{BASE}}`. Then run the archive sweep: `python3 /home/JPOD/dev/RZGit/.claude/skills/linear/archive_closed.py --team RZG`.
   - Tell the user the lane has landed, so the coordinator can start any lane waiting for it.
   - Last, mark the lane free: `python3 /home/JPOD/dev/RZGit/.claude/skills/lanes/lane_hook.py "$LANE_DIR" "$LANE_NAME" done`. Its tab turns green. (If `LANE_DIR` is unset, you were started without the hooks: skip it.)

## Rules from this user (carry them exactly)
- Short, token-efficient replies.
- Never `rm -rf` a path built from a variable or a glob. Use fresh `mktemp -d` folders under your session's scratchpad instead of clearing old ones.
- The Linear collapsible detail section is named "Notes" (`+++ Notes` … `+++`), not "Agent notes".
- When an issue goes In Progress, set its parent epic In Progress too.
- Never attach images the user shares to Linear issues. Record what you derive from them as text.
- Never print the Linear API key (~/.config/linear-api-key).
- No hard-coded colours outside ui/theme (an architecture test enforces it). Keep the git/ → core/ → ui/ layering. Panels never run git.
{{SMALL_LANE}}

Start now with your issue's review.
