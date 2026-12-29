# RZGit Architecture

How the app is put together: **Panels** that each provide one feature, arranged by a
**Layout** described as data, all styled by one shared **AppTheme**.

This is the rulebook: the rules new code follows and the reasons for them. When a design
decision changes, the rule changes here first. Behaviour is not described here: it lives in
each module's docstring, in the tests, and for users in `docs/USAGE.md`. A docstring that
says "spec §n" names the rule its module follows. Each rule below names the test that
holds it; a rule with no test says so.

---

## 1. Goals and non-goals

**Goals**
- Each feature area is a self-contained **Panel** that can be built, tested and moved alone.
- Arranging panels is **data** (a layout tree), so it can be saved, restored, swapped and
  edited by the user without code changes.
- One **AppTheme** object is the only source of colours, fonts and metrics.
- Dependencies point one way (§2), so each layer can be tested without the ones above it.
- git never runs on the UI thread, and a repository's own files never run a program the
  user didn't agree to (§4.1).

**Non-goals for now**
- Loading themes from files. The theme model would make it easy.
- Platforms other than Linux and Windows. What differs between the two is behind
  `sys.platform == "win32"`, in the module that owns it (§11).
- Translations. No i18n is planned; §11 says where text may be written until it is.

## 2. Layering

```
 git/   pure Python. Runs the git CLI and parses its output. No Qt imports.
  ↑
 core/  application state. QtCore only (QObject, Signal). No widgets.
  ↑
 ui/    widgets. theme/ → app_icon → (display_text, bring_to_front) → widgets/ → save_dialog
        → trust_dialog → settings_window → detached_launcher
        → (vscode_launcher, vscode_extension_installer, vscode_definition, vscode,
           terminal_launcher)
        → app_actions → panels/ → layout/
        → (branch_dialogs, stash_dialogs, pull_dialogs, push_dialogs, new_worktree_dialog,
           worktree_dialogs, discard_dialogs, recent_repos_menu, window_status_bar)
        → commit_window → diff_window → main_window → app_windows
  ↑
 app.py composition root: makes the app-wide objects and AppWindows (§8.1).
```

Rules, all in `tests/test_architecture.py`, which reads imports with `ast`:
- `git/` never imports PySide6. `core/` never imports `PySide6.QtWidgets` or `PySide6.QtGui`.
  `ui/layout/layout_model.py` imports no Qt at all (it's plain data).
- Imports point down the diagram: `git/` never imports `core/` or `ui/`, and `core/` never
  imports `ui/`. Inside `ui/`, a module imports only from its own or a lower layer, in the
  order above (`app.py` may import anything). Names in parentheses are one layer, whose
  modules may import each other.
- Every module and package directly under `ui/` has a layer: one missing from the order is
  a violation, so a new one has to be placed. The test holds the order as `UI_LAYERS`, and
  checks that the diagram above lists the same.
- A panel never imports another panel, `layout/` or `main_window`, and never imports
  `git/repo.py` (it never runs git, §5.2). It may import `git/git_models.py` for types.

Each rule has a test that feeds the checker a small source breaking it, so every rule is
shown to fire. The same holds for every `ast` rule in this document.

**Where plain-Python logic goes** is decided by its subject, not by whether it imports Qt:
- What concerns the repository's data lives in `core/`: what a query means and what it
  matches (`find_query`, `HistoryFilter`), which rows a status gives (`rows_for`).
- How something is shown lives in `ui/`, Qt or not: the diff's rows (`diff_rows`), where a
  pattern matches in them (`find_match`), labels and highlights.
- A helper of one panel stays beside it in `panels/`; a widget two panels share goes to
  `widgets/` (`FindBar`).
- `commit_graph` and `ref_labels` (History's lanes and labels, in `core/`) move to
  `panels/` only when next changed.

Not tested beyond the layering, which keeps `core/` from importing `ui/`.

**Why:** the git layer can be tested with no Qt, state with no widgets, and panels with no
window. It also stops the usual drift where widgets start reaching into each other.

## 3. Package layout

```
src/rzgit/
  app.py          the composition root (§8.1)
  git/            the git CLI: running it (git_runner) in its environment (git_env),
                  reading and writing a repository (repo), parsing a diff (diff_parser),
                  the value types (git_models), what a repository's config runs
                  (repo_trust). Pure Python.
  core/           application state: RepoSession and its workers, Selection, the watchers,
                  the settings objects, and plain-Python logic about the repository's
                  data (patches, find queries, sort orders; §2 says what goes where).
                  QtCore only.
  ui/             the windows, their actions and dialogs, and:
    theme/        AppTheme, the stylesheet, the style roles, ThemeManager (§7)
    widgets/      widgets shared by panels and dialogs (headers, menus, message boxes,
                  the find bar)
    panels/       one module per panel, plus the widgets and plain-Python helpers only
                  panels use
    layout/       the layout model, presets and host, and the View menus (§6)
    assets/       package data: the VS Code extension, the icon, logo and splash images
tests/            one test_<module>.py per module; support.py builds temp repositories
docs/             this rulebook, USAGE.md and its screenshots, benchmark.py (§9)
packaging/        linux/: the desktop entry and its installer; windows/: the Start menu
                  shortcut's
```

Each module's docstring says what it holds; this tree stops at folders.

**Naming:** a module is named after the main class it holds, in snake_case, so its type is
in the file name (`BranchesPanel` → `branches_panel.py`). A module of several small related
types or functions is named for the group and its domain (`git_models.py`,
`theme_stylesheet.py`). Not tested.

**Packages:** an `__init__.py` holds only a docstring (the top package also
`__version__`): no registries or re-exports hidden in them. `test_architecture.py`
(`PackageTests`).

**When to add a module or folder:** when it is a separate concept that other code depends
on, or code that would otherwise be duplicated. Not for its own sake. Around 300 lines is a
cue to split.

## 4. State and data flow: RepoSession and Selection

### 4.1 RepoSession

`RepoSession` (`core/repo_session.py`) is the single owner of "the open repository". There
is one per main window (§8.1); what one window does never reaches another's session. Its
signals, methods and latest values are listed in the class; how each part and command
behaves is in the docstrings of `repo_session.py`, `session_job.py` (a job's work, with no
QObject), `refresh.py`, `request_target.py`, `session_viewer.py`, `git_commands.py`,
`network_worker.py`, `history_search.py`, `diff_request.py` and `diff_patch.py`.

**Principles**
- **Push, not pull.** Panels never ask for data and wait for a return value. They read the
  latest value once when they're built, then listen for signals. **Why:** git runs on
  worker threads; panels that react to signals don't care where or when it ran.
- **Granular signals, emitted only on change.** One signal per kind of data (a *part*:
  `Refresh.HEAD`, `BRANCHES`, `HISTORY`, `STATUS`, …), emitted only when the value changed
  (the values are frozen, so `==` is cheap). **Why:** after staging a file only
  `status_changed` fires, and History doesn't rebuild.
- **One `job_applied(parts)` per job.** After a job's stores, the session emits it once
  with the parts whose values changed, and not at all if none did. A listener that
  combines parts (History's labels, Branches, the status bar, the actions' states) renders
  on it; a listener of one part keeps that part's signal. **Why:** it renders once per
  job, not once per signal (RZG-149).
- **Values are immutable.** Tuples of frozen dataclasses. Every panel shares the session's
  copy, so none can change it behind the others' backs.
- **Asked-for targets.** Data for one thing the user chose (a file's diff, a commit's
  files, a commit's details) isn't a part: a panel asks its window's viewer
  (`ctx.viewer.request_diff`, `request_commit_files`, …), the session reads it in the
  background, and the viewer's `*_changed` signal carries the target with the result, so
  a result for a target since replaced is dropped. The targets belong to a
  `SessionViewer` (`core/session_viewer.py`), one per window: a main window and its
  commit windows view one session, each with targets of its own, and a job reads every
  viewer's. A target that can't be read sends the viewer's `error_occurred`, for the
  window that asked (RZG-170). A refresh reads the current target again; when git's output
  is the same as last time (by its digest), nothing is parsed, compared or sent, and the
  status works the same way. **Why:** most refreshes change neither (RZG-160). A panel
  that goes away clears its target (the Diff panel's `destroyed` → `clear_diff`), so
  nothing is read for a panel that isn't there. The diff, a
  commit's files and its details are each one `RequestTarget` (`core/request_target.py`):
  a new target is a new instance, not new session code.
- **Commands** change the repository. Each is a `GitCommand` queued on the session's
  worker, with the parts it changes: `reloads(command)`, from the one `RELOADS` table in
  `core/refresh.py`, which a test keeps complete. The job runs its commands in order,
  then reloads those parts, so every command is followed by a refresh of what it changed. A command
  reads the state it depends on itself, never trusting the window's. `command_finished`
  reports each command, by identity, with whether it ran without error. A failing
  command skips the ones after it in its job, but the parts are still reloaded.
- **Errors** go through `error_occurred`, and **notices** (a command that worked, but not
  quite as asked) through `notice_occurred`; the window shows both. Panels never show
  boxes for git failures. A refresh stops at the first part that fails, with one error.
- **Stale results are dropped** by generation counters, bumped by `open()`,
  and per asked-for target.
- **Reading history doesn't walk it again.** History loads in pages from HEAD; a ref
  change that leaves HEAD where it was runs no `git log`, and the count and `--merged`
  aren't read again while HEAD and the local tips stay put. A loaded commit is found by
  sha through `CommitIndex`, never by a walk.
  - **A HEAD move that only adds commits reads only those** (RZG-138): `O..H`, prepended
    to the loaded commits when every new commit's parents are O or new, which makes the
    listing exact in both orders. Any other move reloads. The count then grows by as
    many commits, with no walk (RZG-171), unless a recount is due.
  - **Pages stream from one `git log`** per session (`LogReader`, `git/log_reader.py`),
    parked between pages, never `--skip` per page. Only a running job touches it; it is
    closed on a move that reloads, an order change, another repository or shutdown.

**Threads.** git never runs on the UI thread. Six objects each own one
**`BackgroundWorker`** (`core/background_worker.py`, "Background workers"), and nothing
else makes a thread (`test_architecture.py`, `WorkerRuleTests`):

| Owner | Runs | Why it can't clash |
|---|---|---|
| `RepoSession` | every part, asked-for target and command, one job at a time, in order | one thread: commands on a repository clash on `index.lock`, and in-order jobs can't deliver results out of order |
| `NetworkWorker` ("Network commands") | fetch, pull's fetch, push, deleting a remote branch; cancellable | writes only remote-tracking refs, `FETCH_HEAD`, objects and upstream config, never the working tree or the index |
| `HistorySearch` ("History search") | History's filter over every commit | only reads |
| `RepoWatcher` (§4.3) | listing folders, `check-ignore` | only reads |
| `WorktreeReader` (§4.4) | listing worktrees and their state | only reads |
| `UpdateCheck` (one for the app, RZG-182) | fetching `main` into RZGit's own checkout and reading its version | touches only RZGit's own checkout, never a repository a window shows (unless one is RZGit's checkout, where it writes only what a Fetch of `main` writes) |

A job always ends, on the main thread, in its result or its failure; one that raises
anything, a bug included, is logged and reported, so no owner is ever left busy. Results
come back on the main thread. On quit each owner waits for its running git command (git
can't be interrupted, only a network command is killed). Python's garbage collector runs
on the main thread only (`core/gc_on_main_thread.py` says why).
`test_background_worker.py`, `test_gc_on_main_thread.py`.

**The git environment.** These hold for every git process:
- **One git runner** (`git/git_runner.py`): every process starts in `start()`; no other
  module calls `subprocess` or `os.system`/`exec`/`spawn`. Every stop from another thread
  goes through its `StopHandle` (RZG-174): a git started in a session of its own (a network
  command) gets SIGTERM for its whole process group, so it cleans up and its helpers end;
  any other git is killed alone. On Windows each git is in a job object of its own
  (`git/process_job.py`) and a stop kills all of it: no signal reaches a program without a
  console, so a stopped command may leave a lock file. No other module calls
  `os.kill`/`killpg`.
  `test_architecture.py` (`GitRunnerRuleTests`). stdin is closed unless a command passes
  input.
- **A program is found on the PATH** (`git/program_path.py`), never in the current folder,
  where Windows looks first: that may be a repository holding a `git.exe`.
  `test_program_path.py`.
- **No prompt can hang:** no editor, no terminal prompt (`GIT_TERMINAL_PROMPT=0`); a
  network command may use a desktop askpass (on Windows ssh must: it would prompt on a
  console no one sees). `test_network_worker.py`.
- **Reads write nothing** (`GIT_OPTIONAL_LOCKS=0`: `test_repo.py`), and paths go with
  `--literal-pathspecs`, diff reads included, so a tracked `*` means itself
  (`test_git_env.py`, `test_repo.py`).
- **A repository's own config runs nothing on reads:** command-scope overrides beat its
  local config for every key that would run a program on `status`, `log` or `diff`
  (`git_env.py`'s docstring lists them), and git older than 2.31, which can't take them, is
  refused. `test_git_env.py`.
- **Trusted repositories:** what the overrides can't name (filters, hooks on writes,
  network keys) is checked once, before a folder's first load, against an allowlist of
  harmless keys; anything else asks the user, and every route that opens a repository
  goes through the one `TrustGate` (`core/trust_gate.py`). `test_repo_trust.py`,
  `test_trust_gate.py`.
- **Records:** a read of several fields per commit declares them once as a
  `LogFormat` (`git/log_format.py`), so the `--format` argument and the parse can't
  disagree. Fields are NUL-separated (`-z`), so a message holding any other byte is just
  text. `test_log_format.py`.
- **Output decoding:** text that goes back to git (paths, ref names) is decoded with
  `surrogateescape`, so it round-trips exactly; text only shown is decoded with U+FFFD and
  has **caps** on its length (`NAME_LIMIT`, `MESSAGE_LIMIT`), so one crafted commit can't
  stall the UI. `test_output_decoding.py`.

### 4.2 Selection

`Selection` (`core/selection.py`) is how panels talk to each other without knowing each
other: History sets the selected commit, the file lists set the selected files, and
whatever shows them listens. This is the mediator pattern: panels share state, not
references.
- Setters emit only when the value changes, and a file list publishes once per user
  action, never a state in between.
- **Selection owns what stays selected** when the status, the history or the stash list
  changes. It is made before any panel, so it hears those signals first; the panels only
  render what it says. Stage and Unstage say where the files are about to go
  (`follow`), so the selection follows them. `test_selection.py`.

### 4.3 RepoWatcher

`RepoWatcher` (`core/repo_watcher.py`) keeps the session up to date with changes made
outside the app. It only ever calls `session.refresh(parts)`, so panels don't know it
exists.
- **A watcher of its own, not `QFileSystemWatcher`:** `core/folder_watcher.py` is the one
  interface, over inotify (`inotify_watcher.py`) and Windows' `ReadDirectoryChangesExW`
  (`windows_watcher.py`, one handle per tree, so no folder of the user's is locked). Qt's misses files changed in place and doesn't
  say which file changed, so ignored files couldn't be told apart.
- **Each change reloads only its parts,** and changes are merged (300 ms after the last,
  at most 2 s after the first), so a checkout or a build is one refresh.
- **The app's own commands aren't counted twice:** they reload what they change (§4.1), so
  the watcher drops the changes they make.
- **It degrades, never storms:** past its folder cap (100k; on Linux at most half the
  system's inotify watches), or where the system can't watch (a network folder), it polls the status instead of watching the working tree, and becoming the active window refreshes everything, which
  catches whatever was missed.

`test_repo_watcher.py`, `test_folder_watcher.py`, `test_inotify_watcher.py`,
`test_windows_watcher.py`.

### 4.4 WorktreeReader

`WorktreeReader` (`core/worktree_reader.py`) keeps the list of a window's worktrees and
their state for the Worktrees panel. One per main window, passed in `PanelContext`. It
works **only while a panel is attached**: detached, it reads and watches nothing. It
watches the worktrees' git dirs, not their files, so unstaged edits in another worktree
show at the next activation. The window's own worktree isn't read: its state comes from the
session. **Why:** the session has just read that status; a second scan doubles the costliest
git call (RZG-161). `test_worktree_reader.py`.

## 5. Panels

### 5.1 Panel and PanelContext

A panel is a `Panel` (`ui/panels/panel.py`), a `QWidget` with a `panel_id` (stable, saved in
layouts) and a `title`. Everything it needs comes through its `PanelContext`: the window's
session, selection, actions, theme, VS Code service and worktree reader, and the app's
shared objects (drafts, columns, sorts, preferences, the saver, recent repositories,
the find toggles). Panels never get `AppSettings`.

**Construction is a template method.** `Panel.__init__` stores `ctx`, calls the panel's
`_setup()` (which builds its widgets and renders the current state), applies the theme,
and connects `theme_changed` to `apply_theme`. Panels never override `__init__` and take no
other constructor arguments; `__init_subclass__` raises `TypeError` for one that does, or
lacks `panel_id` or `title`. `test_panel.py`.
- **Why a hook, not each panel's own `__init__`:** the base has work to do after the
  panel's widgets exist (the first `apply_theme`), and with a hook that order can't be got
  wrong. "Call `super().__init__` last" isn't possible: PySide6 refuses to parent widgets
  to a `QWidget` whose `__init__` hasn't run. The cost is a less familiar pattern and
  attributes made outside `__init__`, so they are declared in the class body.
- **Why subclass `QWidget`, not wrap one:** a widget is what the layout places, and Qt
  disconnects a panel's signals when it is destroyed.

**What a panel asks of the layout,** which it never sees: its header text
(`set_header`), its header menu (`set_header_actions`), "nothing to show now"
(`set_collapsed`: its space goes to its neighbours, but it stays in the layout),
"bring me to the front" (`request_activation`, only in answer to the user), and "size me
to these rows" (`fit_to(view, placeholder)`, with `fit_changed` when they change; §6.2). A
panel's surface (background) is set by the area it is in (§6.1), never by the panel.

### 5.2 The Panel contract

1. **One feature area.** A panel owns its widgets and behaviour completely.
2. **No references to other panels, the layout or the window.** It talks only through
   `ctx`. `test_architecture.py` (the import rules).
3. **Renders the current state on construction**, then updates from signals, and works
   with no repository open. Each `test_<name>_panel.py` builds it both ways.
4. **Never runs git itself.** It calls `ctx.session`. `test_architecture.py`.
5. **Doesn't draw its own title.** The layout's frame draws the header or tab label.
   Panel = content; layout = chrome. Not tested.
6. **No hard-coded colours or stylesheets.** It tags widgets with semantic roles (§7.2)
   and takes anything painted in code from `ctx.theme.current`, again in `apply_theme`.
   `test_architecture.py` (`ColourRuleTests`, `OwnerRuleTests`).
7. **One instance per `panel_id`.** A panel lives in exactly one place in the layout.
   `test_layout_model.py` (`normalize` drops duplicates).
8. **Public reads for what it shows.** Tests, `make_screenshots.py` and scripting read a
   panel through small public reads, listed under a `# ---- reads` comment: its list
   (`item_view`; `file_list`, whose `tree` holds the rows), its texts (`message`,
   `details_text`), its widgets where their look is checked, and its right-click menus
   (`menu_for(item)`, `selection_menu()`). The reads are part of this contract, so
   dead-code checks skip them even with no caller in `src/`. Panel tests and the
   screenshot script use them, never private members. A test may still spy on or drive
   a private method to check a mechanism (call counts, a timer's slot), since no read
   stands for that.

**Shared widgets** own what every panel would otherwise do its own way:
- `ColumnHeader` (`ui/widgets/column_header.py`): the column labels of every list with
  columns, their widths (always the full width, fitted until the user sizes one) and the
  show/hide menu, saved per panel in `ColumnPrefs`.
- `SortMenu` and `SortOptions` (`ui/widgets/sort_menu.py`, `core/sort_options.py`): a
  panel's Sort By and Group By menus, its pinned rows and the order, saved per panel in
  `SortPrefs`. `SortOptions.arrange` gives what a panel shows (the pinned rows and the
  groups, or the rows in order), and `GroupedTree.fill` (`ui/widgets/grouped_tree.py`)
  is the one render of it, for Branches, Stashes and the file lists. It is a view over a
  `GroupedModel` of plain-Python `GroupedItem` rows (`grouped_model.py`, RZG-173), so Qt
  reads only the rows on screen and a selection is a range per parent: no Qt item per
  row. The items keep `QTreeWidgetItem`'s calls, and the tree `QTreeWidget`'s.
- `PanelSegment`, `PanelSegments` ("Segments inside a panel",
  `ui/widgets/panel_segment.py`): a panel's own sections, which never cut anything off.
- **Context menus** are built per right-click and shown with `show_menu`
  (`ui/widgets/context_menu.py`), which frees the menu after its action has run.
  `test_architecture.py` (`MenuRuleTests`).

### 5.3 Registry

`ui/panels/panel_registry.py` lists every panel type in `PANEL_TYPES`, and `panel_type(id)`
looks one up. **Why explicit:** no import-time side effects or decorator magic, and one
place to see every panel. A duplicate id fails at import (`index_panel_types`), and a
`Panel` subclass missing from the list fails `test_architecture.py` (`RegistryTests`).
`test_panel_registry.py`.

### 5.4 Panels

Each panel's behaviour is in its module's docstring, and what users see in
`docs/USAGE.md`.

| Panel | id | Default area | Writes |
|---|---|---|---|
| ControlsPanel | `controls` | Controls | through `ctx.actions`: Open, Refresh, Fetch, Pull, Push, the branch button |
| BranchesPanel | `branches` | Sidebar | branch operations, through `actions.request_branch` |
| WorktreesPanel | `worktrees` | Sidebar | opens worktrees and asks for worktree operations, through `actions` |
| StashPanel | `stash` | Sidebar | `selection.commit` (a stash); stash operations, through `actions.request_stash` |
| FilesPanel | `files` | Sidebar | `selection.select()`; stages and discards |
| StagedPanel | `staged` | Sidebar | `selection.select()`; unstages |
| CommitPanel | `commit` | Sidebar | commits the staged changes |
| CommitFilesPanel | `commit_files` | Sidebar | `selection.select()` |
| HistoryPanel | `history` | Main pane | `selection.commit`; branch, tag and stash operations, through `actions` |
| DiffPanel | `diff` | Main pane | stages, unstages and discards hunks and lines |
| CommitDetailsPanel | `commit_details` | Main pane | `selection.commit` (a parent link) |

Two rules span panels:
- **A panel builds what isn't shown yet the first time it is.** A collapsed panel (Staged
  Files, Commit, Commit Files, Commit Details, Worktrees) makes its widgets the first time
  it has something to show, which keeps it out of startup.
- **A refresh never clears what another panel shows.** A list rebuilds with its signals
  blocked and selects the same item again; only Selection decides what stays selected
  (§4.2).

## 6. Layout

### 6.1 Model

`ui/layout/layout_model.py` is plain immutable data, with no Qt: a `LayoutState` holds three
**areas** (Controls, the Sidebar and the Main pane), each a free tree of splits
(`SplitNode`), tab groups (`TabsNode`) and panels (`PanelNode`), plus the arrangement of the
areas, the hidden panels' anchors (§6.6) and the sizes. Every edit returns a new state.
**Why data:** a layout can be saved, validated, compared with a preset and tested without
Qt, and undo and presets come almost free.
- Every state holds all three areas; an area whose panels all left it is empty, not gone.
  Controls holds only the Controls panel and is never a drop target.
- A panel's surface follows its area (§7.2), so a panel moved to the Main pane looks like
  it belongs there.
- **An old layout never crashes the app, it only loses what's gone:** `from_dict` raises
  `LayoutError` on a structural error, which the loader treats as no layout, and
  `normalize` drops unknown and duplicate panels and empty containers, and flattens a split
  into a parent of the same orientation (so a split never holds one). A format version
  this app doesn't write is a `LayoutError` too. `test_layout_model.py`.

**Presets** (`layout_presets.py`) are named states that show every panel; the first is the
default layout. A panel's default area is the one it has there.

### 6.2 LayoutHost

`LayoutHost` (`layout/layout_host.py`) turns a `LayoutState` into widgets and reads it back
(`state()`). It **reuses panel instances** by id when it applies a state, so lists, scroll
positions and selections survive a layout change; frames and containers are rebuilt. It
makes missing panels through the registry and deletes the rest. In a split each panel gets
a `PanelFrame` (its header and ⋯ menu); in a tab group the tab label is its header. Panels
are moved by drag and drop, and a collapsed panel lends its space to its neighbour and gets
it back. `test_layout_host.py`.
- **The Sidebar fits its rows** (RZG-90): each vertical split there sizes its panes to
  what their panels' rows need (`Panel.fit_height`: at least the header and one row, or
  the placeholder; at most the split's height), and other panes to their `sizeHint`. The
  pane holding the first `fills` panel (Branches, Commit Details), else the first pane,
  takes what is left, so it
  needs only its header and a row: when the others fit beside that, each gets its rows;
  when not, all shrink in proportion. A tab group asks for its current tab. Refits wait
  for a moment's changes to settle (a zero-time timer), with no animation. A split the
  user drags is `by_hand` (`SplitNode`, saved with the layout) and keeps its sizes until
  a new state is applied: Reset Layout or a preset. **Why the Sidebar only:** the Main
  pane's panels are meant to be large.

### 6.3 Persistence

`AppSettings` (`core/app_settings.py`) is the only code that touches `QSettings`
(`test_architecture.py`, `OwnerRuleTests`). It has typed accessors and takes a file path for
tests. One is shared by every window; panels don't get it, only the small object for their
part (`ColumnPrefs`, `SortPrefs`, `CommitDrafts`, `Preferences`, `FileSaver`).
- **What goes where:** `AppSettings` holds options, settings and general app state (the
  layout, theme and view toggles, column and sort choices, the last and recent
  repositories, window geometry, trusted repositories). State a feature keeps as its own
  result, such as the commit drafts, is in files of its own, owned by that feature.
- **One path per folder:** every stored folder goes through `canonical_path`, so every
  caller agrees.
- **Only the user reads it:** it holds repository paths and tool commands, so its folder
  is `0700` and the file `0600`, made before `QSettings` first writes it (`QSettings`
  keeps a file's mode when it saves). On Windows it is a file in the user's `%APPDATA%`,
  which is closed to other users already, not the registry. `test_app_settings.py`.
- **Each change is written at once,** not on close, except the window's layout and
  geometry, which each window saves as it closes.
- **Built-in layouts follow the code; custom ones stay:** a saved layout that was a preset
  is replaced by that preset when the preset changed in code, keeping the hidden panels; a
  custom one is kept, with panels new in this version placed at their default place.
  `test_layout_presets.py`.

### 6.4 Customisation levels

Layouts are customised at four levels: the code's default; sizes and tabs remembered
between runs; switching between presets (View → Layout); and editing (hiding and showing
panels, moving them by drag and drop, saving named layouts). All four are data in the
model (§6.1).

### 6.5 Why not QDockWidget

Docks bring floating windows, dock title bars and a fixed "dock areas around a central
widget" shape, which fights the flat look and limits nesting. They save state as an opaque
byte blob, which can't be validated or migrated. A tree of splitters and tabs gives full
control over the look and is plain data we can test. The cost is ours to carry: the layout
code (model, host, presets, menus) is about 1,700 lines.

### 6.6 Hiding and showing panels

**View → Panels** hides and shows each registered panel. A hidden panel is deleted, and a
new one made when it is shown (it renders the current state, §5.2). Hiding records an
**anchor**: the neighbours it sat beside and its share of their space; showing puts it back
there. **Why anchors, not "the default place":** a panel hidden from a rearranged layout
comes back where the user had it; the default place is only the fallback. A panel marked
`always_shown` (Controls) is never left out of a layout, and the last panel that can be
hidden can't be. `test_layout_model.py`, `test_panels_menu.py`.

## 7. AppTheme

### 7.1 Theme model

`ui/theme/app_theme.py` holds `AppTheme`: typed, frozen groups of tokens (colours, status
colours, graph colours, fonts, metrics), and the themes (light, dark, and a colour-blind
variant of each).
- **Colours live only in `ui/theme/`.** No other module writes a colour (a `#rrggbb`
  string or a Qt named colour). `test_architecture.py` (`ColourRuleTests`).
- **Typed fields, not a dict:** a typo fails at import, and a theme can't be half-changed.
- **A colour is always a token;** a size becomes a token only when it's used in more than
  one place or a theme would plausibly change it.
- **The thresholds** (each token's minimum contrast and colour distance, under simulated
  colour vision for the colour-blind variants) are `tests/test_app_theme.py`'s, not this
  document's.

### 7.2 Semantic roles

`style_roles.py` defines `Surface` (one per layout area) and `Role` (what a widget is: a
section header, a placeholder, a hint, …). Widgets get them as dynamic properties through
`set_surface()` and `set_role()`, and the stylesheet targets those. The theme decides what
"sidebar" looks like; widgets only say what they are. A value is added when a widget first
needs it, and the stylesheet must use every one (`test_app_theme.py`). A widget that
paints itself, and per-row data in a list, take their colours from the theme's tokens
instead.

### 7.3 ThemeManager

`ThemeManager` (`theme_manager.py`) holds the current theme and is the only caller of
`QApplication.setStyle`, `setPalette`, `setFont`, `setStyleSheet` and
`QStyleHints.setColorScheme` (`test_architecture.py`, `OwnerRuleTests`, for
`setStyleSheet`). It declares the theme's settings (mode, colour-blind colours, monospace
font) and follows them; the View menu's theme entries set them too. It emits
`theme_changed` only for a new theme; panels refresh what they paint in `apply_theme`. **One stylesheet for the whole app:** per-widget sheets are slow
to apply and scatter the rules. `test_theme_manager.py`.

## 8. AppActions and MainWindow

- **Each action is defined once,** in `AppActions` (`ui/app_actions.py`): text, icon,
  shortcut and enabled state. The menus, the Controls panel and context menus show the
  same objects. Not tested.
- **Panels ask, controllers act.** A panel that needs a box or a window doesn't make one:
  it calls `actions.request_*`, which emits a `*_requested` signal, and the window's
  controller for that area (`BranchDialogs`, `StashDialogs`, `PullDialogs`, `PushDialogs`,
  `WorktreeDialogs`, made by `MainWindow`) asks the user, then calls the session.
  **Every request has a receiver** in each kind of window that can make it: a main window
  answers all of them, and a commit window's panels make none. `test_app_windows.py`,
  `test_commit_window.py` (both read the `*_requested` signals from the meta-object).
- **Questions about the repository are the session's.** The current branch, whether Pull
  or Push can run and the commit Amend replaces are read-only `RepoSession` properties
  (`current_branch`, `can_pull`, `can_push`, `amend_target`); actions, controllers and
  panels ask them rather than working them out again. `test_repo_session.py`
  (`SessionQuestionsTests`).
- **`AppActions` gets what it needs at construction.** No setter fills it in later; the
  question before amending a pushed commit (`confirm_pushed_amend`) is a required
  argument, so a window can't leave it out. State a panel reports as the user works
  (`set_commit_ready`) is not wiring. `test_app_actions.py`.
- **Every box goes through `Prompts`** (`ui/widgets/message_box.py`): `ask`, `confirm`,
  `tell`, `error` and `ask_line`. The app makes one and passes it down (`AppWindows`,
  `PanelContext.prompts`), so a test hands in `fake_prompts()` and reads what was asked
  instead of patching a box. Nothing outside `message_box.py` builds a `MessageBox` or
  names `QMessageBox` or `QInputDialog`. `test_plain_text_rule.py`.
- **Repository text is plain text.** Qt reads a string as HTML when it looks like a tag,
  and a ref name, file name or message can be anything. `Prompts`' boxes are plain,
  every computed tooltip goes through `plain_tip`, and a label showing repository text
  is plain. `test_plain_text_rule.py`.
- **Confirm what loses work or rewrites history** with `Prompts.confirm`: a warning whose
  Cancel is the default button. `test_prompts.py`.
- **MainWindow** holds the menus, the status bar and the window's controllers, around a
  `LayoutHost`. The behaviour of each menu and box is in its module's docstring and in
  `docs/USAGE.md`.

### 8.1 Windows

The app can have several main windows, each on its own repository or worktree; a worktree
is shown in at most one. Objects are composed at three levels:

1. **`app.py`** makes the app-wide objects, one of each: `AppSettings`, `ThemeManager`,
   `CommitDrafts`, `ColumnPrefs`, `SortPrefs`, `Preferences`, `RecentRepos`,
   `SavedLayouts`, `FileSaver` with its `SaveDialog`, the find bars' `FindOptions`, the
   boxes' `Prompts`, and `AppWindows`.
2. **`AppWindows`** (`ui/app_windows.py`), besides the app's one `TrustGate` and
   `SettingsWindow`, makes each main window's state: its
   `RepoSession` and its `SessionViewer`, `RepoWatcher`, `WorktreeReader`, `Selection`,
   `AppActions`, `VSCode` service, and the `PanelContext` that carries them with the
   shared objects. Staging,
   committing and switching in one window never touch another.
3. **Each window** makes its own UI from its context: menus, controllers, its
   `LayoutHost`, and child windows. **A child window derives its context from its
   parent's**, replacing only what is its own (a commit window has its own viewer,
   pinned selection and actions, on its main window's session, RZG-170), so every
   per-window service in the context reaches it. A child's objects are deleted before
   its parent's session, so they connect to the session only through bound methods of
   QObjects: Qt drops the connections of a receiver that is gone, never a lambda's.

**Diff windows** (RZG-183) are child windows too: one file's diff alone, a Diff panel
in a window of its own, opened by the Diff panel's Open in New Window (from a main
window or a commit window, always owned by the main window). A diff window has its own
viewer, actions and a selection pinned to its file (`Selection(pinned_file=…)`): the
file moves between unstaged and staged with its changes and stays when it has none, so
the window never follows the main window's selection. One per file and side, raised if
open; it closes with its main window or when that window changes repository.

A window's objects are its children, so closing it deletes them with it; the app ends
when the last window closes. `test_app_windows.py`, `test_commit_window.py`,
`test_diff_window.py`.

### 8.2 Settings

Every app-wide setting the user may change, with a menu entry of its own or not (the
theme), is **declared by the module that uses it**, at import: `declare(Setting(key, default, label, page=…))`
(`core/preferences.py`). The Settings window shows every declared setting, grouped by page,
so a module adds a setting without touching the window. This registry, and the page
buttons declared the same way, are the deliberate exceptions to §11's rule against
module-level state. Values go through the app's one `Preferences`, checked against the
setting's type and range as they're read, and every window follows a change at once. A
menu entry for a setting sets it through `Preferences` and shows its value from there, so
no window saves one itself.
`test_preferences.py`, `test_settings_window.py`.

### 8.3 Saving files

One way to save anything the app makes. `FileSaver` (`core/file_saver.py`, no widgets)
writes atomically (a temp file beside the target, then `os.replace`) and remembers the last
folder of each kind of save. `SaveDialog` (`ui/save_dialog.py`) asks where, starting in that
folder or home, **never the repository**, and asks again before writing through a symlink.
Every save goes through `SaveDialog.ask_and_save`. `test_file_saver.py`,
`test_save_dialog.py`.

## 9. Performance stance

Measure first; optimise what's measured. `docs/benchmark.py` runs offscreen, by hand:
- **`session`** times opening a repository, the first load, a History page and a status
  refresh on a real repository. Run it before and after a performance change.
- **`run`** takes the performance plan's measurements on synthetic repositories (`repos`
  builds them), and prints each value against its thresholds.

`test_benchmark.py` runs every measurement at a tiny size. Timings belong in the issue and
the commit message, not here.

The design keeps the known hot spots cheap:

| Hot spot | Kept cheap by |
|---|---|
| git on the UI thread | five background workers (§4.1); panels never run git (§5.2) |
| Network commands blocking loads | their own worker, cancellable, writing nothing the session's worker writes |
| Rebuilding on every refresh | granular signals, emitted only on change (§4.1) |
| Large histories | a Qt model that makes nothing per row, pages from HEAD, graph rows built in idle slices, `CommitIndex` lookups (§4.1) |
| Layout changes recreating panels | panel reuse in `LayoutHost.apply` (§6.2) |
| Huge diffs | reading stops at `DIFF_MAX_BYTES` and git is killed (`run_limited`); a line over `MAX_LINE_CHARS` shows only its start (`diff_rows.py`) |
| Restyling | one app-wide stylesheet (§7.3) |
| Refresh storms from the watcher | merged changes, ignored files filtered, polling past a folder cap (§4.3) |

## 10. Testing

- **stdlib `unittest`**, one `tests/test_<module>.py` per module, or `test_<feature>.py`
  for a behaviour that spans modules (`test_output_decoding.py`). Test class names are
  unique across the suite. No `if __name__ == "__main__"` guards: run a file with
  `python -m unittest tests.test_<name>`. The only dev dependencies are mypy and ruff,
  pinned in `pyproject.toml`'s `dev` extra; without them `test_static_checks.py` skips its
  two checks.
- **`tests/support.py` holds every helper used by more than one test file;** a test file
  keeps no copy of one. Qt is imported only inside the helpers that need it, so git-only
  tests never load it.
  - Repositories: `make_repo()`, `commit_file()`, `clone_repo()`, `add_hook()`, `git()`
    (with `dated()` for a fixed date), and the `Clones` mixin for push and pull.
  - Qt: `qt_app()` returns one shared offscreen `QApplication`; `SignalRecorder` records
    emissions in order (`values()`, `args()`); `make_panel_context(test)` gives a context
    with no repository open.
  - Waiting: `wait_idle(session)` for the git worker, `wait_network(session)` for the
    network worker, `wait_until(predicate)` for anything else, and `pump(ms)`. A loop that
    waits is written with these, never by hand.
- **A test that opens a repository in a session shuts the session down** (`shutdown()`, in
  `tearDown` or with `addCleanup`), and waits before it ends, so no late result or thread
  reaches the next test.
- **`tests/support.py` is the tests' composition root.** It builds the app's objects as
  app.py and `AppWindows` do: `memory_settings()` (a real `AppSettings` on an INI file in a
  fresh scratch folder), `scratch_folder()`, `make_panel_context(test)`,
  `make_app_windows()`, and `make_main_window()` with `FakeWindows`. **No class in `src/`
  has a mode only tests use:** the app's objects a class is given are required, never
  `X | None = None`, so a composition that forgets one fails at once instead of running
  a mode the app never runs. `test_architecture.py` (`RequiredCollaboratorTests`, with
  its exceptions and their reasons).
- **Rules are tests.** Each rule in this document that can be read from the source is an
  `ast` check in `test_architecture.py` (or the file it names), with a test showing it
  fires. Every `§n.m` cited in `src/`, `tests/` and `docs/` must be a heading here
  (`CitationTests`).

### 10.1 The user guide

`docs/USAGE.md` is the guide for people using RZGit; this document is for people working on
it.
- Every menu entry, button and shortcut it names is spelled as the app shows it. Features
  not on main are left out.
- An issue that adds or changes a feature updates it, and reruns
  `docs/screenshots/make_screenshots.py` when the UI changes.
- Its shortcut table is checked against every `QAction` and `QShortcut` of a main window,
  both ways. `test_usage_guide.py`.

## 11. Conventions

Each convention says whether a test holds it.

- **The name:** the app is **RZGit**, its package, command and desktop file `rzgit`.
- **Platforms:** Linux and Windows. A difference is a `sys.platform == "win32"` branch in the
  module that owns it, or a module of its own behind one interface (`folder_watcher`); no
  other module asks which platform it is on. mypy checks the code for both, and a test of one
  platform's own behaviour is skipped, with its reason, on the other.
- **The version** is written in one place, `rzgit.__version__`; `pyproject.toml` reads it
  (a dynamic version) and the status bar shows it. Before 1.0 it is `0.MINOR.PATCH`, bumped
  in each issue's commit by the issue's type:
  - a `[Feature]` bumps MINOR and sets PATCH to 0;
  - a `[Bug]`, `[Improvement]` or `[Architecture]` bumps PATCH;
  - a commit that changes only `.claude/`, `CLAUDE.md`, `README.md` or `docs/` doesn't bump,
    with or without an issue. One commit has one bump: a bundle bumps per issue, in order.

  It is bumped from the base's version after rebasing, so lanes landing one after another
  don't count twice. No git tags yet. `test_version.py`.

  The status bar says whether the running version is the newest (RZG-182): `UpdateCheck`
  (`core/update_check.py`, made by `app.py` only, so screenshots and tests have none)
  fetches `main` of RZGit's own checkout, the git work tree `rzgit` runs from, never
  prompting, and compares `__version__` on `origin/main` with the running one as numbers.
  It checks at start, an hour after each check, when the badge is clicked, and when a
  fetch, pull or push succeeds in any window (RZG-185: the SSH agent may only now hold
  the key). A running version that is the same or newer gets a check; an older one, an
  arrow; no answer yet, or a failed check, a grey "?" whose tooltip says why. An installed
  copy (not a git checkout) can never answer, so it shows nothing.
- **Type hints everywhere,** with `from __future__ import annotations`, and a hint says
  what the code does:
  - `None` ruled out by an invariant is narrowed where the value is used:
    `assert x is not None  # why`. A Qt event used as its subclass is narrowed with
    `isinstance`. Our own objects are checked with `isinstance`, never read with
    `getattr(…, default)`.
  - One name holds one type in a function; a value of another type gets its own name.
  - Our dataclasses are built with keywords for every bool and for any call with more
    than four arguments.
  - **Tested by mypy:** strict for `rzgit.git` and `rzgit.core`, with the errors left
    counted per module in `tests/mypy_baseline.txt`, which only shrinks. A
    `# type: ignore` names its code. `test_static_checks.py`.
- **ruff** passes on `src/` and `tests/` with the rules in `pyproject.toml`.
  `test_static_checks.py`.
- **Values and state:** value types are `@dataclass(frozen=True)`; state with signals is
  a `QObject`. Not tested.
- **Signals say an event happened.** The families:
  - `<thing>_changed` for state, carrying the new value. It may carry nothing when the
    receiver re-reads several values.
  - `<thing>_occurred` for errors and notices.
  - `<thing>_requested` for asks to the window (§8), and `<thing>_clicked` for widget
    events.
  - `finished`, `done`, `started`, `saved`, `closed`, `idle` and the like for workers,
    windows and other lifecycles.

  In a public class a signal's last word is a past tense, or `idle`; a private relay may
  name its signals as it likes. `test_architecture.py` (`SignalNameTests`).
- **No module-level mutable state.** Constants are UPPER_CASE and immutable (tuples,
  frozensets, `MappingProxyType`). The few exceptions are listed, each with its reason,
  in `test_architecture.py`'s `MODULE_STATE`: the two `declare()` registries (§8.2) and
  the `safe.directory` list every git process reads. State shared while the app runs is
  an app-wide object passed through the context instead (§8.1). `test_architecture.py` (`ModuleStateTests`).
- **Private members are `_prefixed`.** Not tested.
- **Plain names:** a name says what it holds. A pair is unpacked into two names, a bool
  reads as one (`as_tree`, `with_keys`), and a method doesn't take the name of a function
  it calls. Plain words over special ones: "clear", "remove" or "reset", not "forget";
  "save", not "commit", which in a git client means a git commit. `apply_theme` is the
  Panel contract's hook (§5.2); a widget that isn't a panel takes a theme with `set_theme`.
  Not tested.
- **User-visible text** lives in the panel, action or dialog that shows it. A command's
  error or notice may be written where it's raised (`git/`, `core/`), where the failure is
  understood, until i18n is planned. The small pieces that several places show have one
  home each, so their wording can't drift: a panel's count through `Panel.set_count`, "n
  things" through `count_phrase`, a branch's ↑n and ↓n through `ahead_text` and
  `behind_text`, the head through `head_label`, dates through
  `format_date` and `full_date` (all in `ui/display_text.py`), a short SHA through
  `short_sha` (`git/git_models.py`), and raising a window through `bring_to_front`. Not
  tested.
- **Blank lines around control structures:** a blank line marks where one step of a
  function ends and the next begins.
  - An `if`, `for`, `while`, `with`, `try` or `match`, taken whole with its other parts,
    has a blank line above it and below it, except as the first or last statement of a
    block. A docstring is part of the header.
  - A comment directly above a structure belongs to it: the blank line goes above the
    comment.
  - A run of guards (an `if` with no `else` whose body is one `return`, `raise`,
    `continue` or `break`) is one group.
  - No blank line goes between a structure's parts.
  - `test_blank_lines.py` checks `src/`, `tests/` and `docs/screenshots/`;
    `python -m tests.blank_lines --fix PATH…` fixes what it reports.
