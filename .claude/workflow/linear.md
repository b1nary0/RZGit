# Linear conventions: RZGit (team RZG)

The shared rules (archiving, the API key, views, editing quirks) are in the `linear` skill.

**Workspace and teams**
- The workspace is `rze`. This repository's team is **RZG**. Other teams in the workspace aren't worked from here.
- RZG's projects:
  - **Core Workflow**: the everyday features. Its description holds the agreed per-issue workflow (its "Notes" section) and is the source of truth for it.
  - **App Architecture**: architecture work.
  - **UI**: look and feel.
  - **Code Integrity**: enforcing code conventions and correctness checks: lint rules, static checks, and tests that guard the rules in CLAUDE.md and `docs/ARCHITECTURE.md`.
  - **Performance**: redundant work, memory and responsiveness, measured against ARCHITECTURE §9's targets (design case: 100k commits loaded).
  - **Claude Workflow**: how Claude sessions work on RZGit: the shared `rz` plugin and `.claude/workflow`.

## Writing an issue

- **Check for a duplicate first** (`list_issues` with a `query`).
- **Title:** `[Feature]`, `[Bug]`, `[Architecture]` or `[Epic]`, then a plain description: `[Feature] Stash panel: list, inspect, apply, pop and drop stashes`.
- **Labels:** `Claude`, plus `Feature`, `Bug` or `Improvement`. Put the issue in the right project.
- **Body**, for people to read: short sentences, and the same word for the same thing throughout.
  1. What changes and why: a short paragraph.
  2. `**Spec:**` the `docs/ARCHITECTURE.md` sections (§) it follows (or changes, if it changes a rule).
  3. `**Done when**`: checkable bullets.
  4. `**Questions to review**`: numbered, each ending with `*Recommended:* …`.
  5. Related issues.
  6. Detail for agents (plans, file lists, logs) goes last, in a collapsible section named **Notes**: `+++ Notes` … `+++`. Never "Agent notes".
- **A placeholder** ("we'll discuss it later") says so, and lists what is to be discussed instead of "Done when".
- **Images** the user shares are never attached to issues. Record what you derive from them as text.

## Priorities

- **A priority pass whenever issues are created or work moves on** (an issue starts, lands, or a wave of the work graph begins). Set a priority on each new issue and re-check its neighbours:
  - Urgent: issues In Progress
  - High: the next wave of the work graph, and bugs that lose data or break input
  - Medium: planned features and fixes with no hard order
  - Low: held, speculative or cleanup (a held graph node, RZG-81)
  - An epic takes its highest child's priority. Done and Canceled issues keep what they had.

## Working an issue

Follow the Core Workflow description; in short:

1. **Review:** go through the questions with the user, with recommendations. Record the answers under `**Decisions** (date)` in the issue. A change made while building is noted in the Result.
2. **Plan:** a short plan. Wait for "start".
3. **Build:** set the issue **In Progress**, and its **parent epic In Progress** too. If a design decision changes, update its rule in `docs/ARCHITECTURE.md` first. Then the code and tests. Behaviour goes in the module docstrings, the tests and `docs/USAGE.md`, not in the rulebook.
4. **Verify:** the `verify` skill, with `.claude/workflow/verify.md`.
5. **Report:** set it **In Review**. Add `**Result (date, uncommitted):**` before the Notes: what was done, any changes from the decisions, and the test, mutation-check and timing results. If the change isn't small (repo.md), or touches anything under "Where input comes in" in `.claude/workflow/audit.md`, offer the `audit` skill in one line; don't run it unasked.
6. **Commit** only on the user's word ("commit"). Work in its own worktree (a lane, the small-items lane, a coordinator
   small issue) commits on its own branch and doesn't land:
   - one commit `RZG-N: <title without the prefix>`, ending with the Co-Authored-By line
   - the issue stays **In Review**, and "uncommitted" becomes `committed <hash> on <branch>, not landed`
   - changes asked for before landing are amended into the same commit
   - a session committing straight onto the base has nothing to land: it bumps the version first and goes on to step
     7's Linear steps at once
7. **Land** only when told ("land"); "commit" never lands:
   - rebase onto the base, rerun the checks, then bump the version by the issue's type (ARCHITECTURE §11, "The
     version"), from the base's version, amended into the commit
   - fast-forward the base (`merge --ff-only`)
   - set the issue **Done**, and change the Result note to the hash on the base
   - then **archive** (the linear skill)
   - push only when the user asks

For parallel work, see the `lanes` skill.

**Epics**
- An epic (`[Epic]`) has its parts as child issues (`parentId`).
- When a child goes In Progress, the epic does too. When its last child closes, ask the user before closing the epic.
- Closing the epic archives it with all its children.
