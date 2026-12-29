# RZGit

A PySide6 git client for Linux and Windows. See `README.md` for setup, running and tests.

- **Architecture:** follow `docs/ARCHITECTURE.md` (layering, the Panel contract, layout,
  AppTheme, naming). Change that document first when a design decision changes. Behaviour goes
  in the module docstrings, the tests and `docs/USAGE.md`, not in that rulebook.
- **Naming:** a module is named after its main class, in snake_case, so the type is in the
  file name (`BranchesPanel` → `branches_panel.py`).
- **Work items:** Linear team `RZG`. Features are in project *Core Workflow*;
  architecture work is in *App Architecture*. The steps an issue goes through are in the
  `work-issue` skill.
  Issues name the spec sections they implement. Review each step with the user before
  starting it.
- **User guide:** `docs/USAGE.md` describes every feature for users. An issue that adds or
  changes a feature updates it, and reruns `docs/screenshots/make_screenshots.py` when the
  UI changes. `tests/test_usage_guide.py` checks its shortcut table against the app.
- **Tests:** `rz-workflow test` (`.claude/workflow/verify.md`), on Linux and on Windows.
- **Workflow:** this repository uses the shared `rz` plugin, with its own settings and rules in
  `.claude/workflow/`. If the plugin's skills (`/rz:setup`, `/rz:linear`) aren't available,
  tell the user, and offer the steps in `.claude/workflow/SETUP.md`.
