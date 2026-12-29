# RZGit: how work is split

Read with `config.json`, which holds the values commands use. What every lane is told is in `lane.md`.

## Landing

A lane lands on the branch the main checkout is on when the lane starts (its base). Here that's always `main`.

## Small issues

Small means a few files, no new module, no change to the architecture, and about one short sitting (for example:
always open on the History tab). Its lighter verification is in `verify.md`.

Offer the `audit` skill even for a small issue if it touches anything under "Where input comes in" in `audit.md`.

## Bundles

Several small related issues can share one lane, written `[a+b]`. Start it as the first issue's lane, and name the
others, in order, with `--notes`.

## Overlap hints for planning

Issues that edit these overlap and must rebase carefully:
- the same panel, `repo_session.py`, the theme (`ui/theme`), `main_window.py`, the layout model
- `docs/ARCHITECTURE.md` (a short rulebook): a lane edits it only when its issue changes a rule, and only that rule
