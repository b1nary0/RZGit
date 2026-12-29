# Linear conventions: RZGit (team RZG)

The shared rules (writing an issue, its state at each step, archiving, the API key, views) are in the `linear` skill.

**Workspace and teams**
- The workspace is `rze`. This repository's team is **RZG**. Other teams in the workspace aren't worked from here.
- RZG's projects:
  - **Core Workflow**: the everyday features.
  - **App Architecture**: architecture work.
  - **UI**: look and feel.
  - **Code Integrity**: enforcing code conventions and correctness checks: lint rules, static checks, and tests that guard the rules in CLAUDE.md and `docs/ARCHITECTURE.md`.
  - **Performance**: redundant work, memory and responsiveness, measured against ARCHITECTURE §9's targets (design case: 100k commits loaded).
  - **Docs**: the user guide (`docs/USAGE.md`), its screenshots and the README.
- How Claude sessions work on RZGit (the shared `rz` plugin and `.claude/workflow`) is tracked in team RZE's project **Claude Workflow**.

## Writing an issue

- **Title:** `[Feature]`, `[Bug]`, `[Improvement]`, `[Architecture]` or `[Epic]`, then a plain description: `[Feature] Stash panel: list, inspect, apply, pop and drop stashes`.
- **Labels:** `Claude`, plus `Feature`, `Bug` or `Improvement`. Put the issue in the right project.
- **Body**, in this order:
  1. What changes and why: a short paragraph.
  2. `**Spec:**` the `docs/ARCHITECTURE.md` sections (§) it follows (or changes, if it changes a rule).
  3. `**Done when**`: checkable bullets.
  4. `**Questions to review**`: numbered, each ending with `*Recommended:* …`.
  5. Related issues.
  6. The Notes.

## Priorities

- **The tiers** (the `linear` skill says when to make a pass; here also when a wave of the work graph begins):
  - Urgent: issues In Progress
  - High: the next wave of the work graph, and bugs that lose data or break input
  - Medium: planned features and fixes with no hard order
  - Low: held, speculative or cleanup (a held graph node, RZG-81)

## Epics

- An epic (`[Epic]`) has its parts as child issues (`parentId`).
- The `linear` skill's rules for parents apply to it.
