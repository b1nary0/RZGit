"""The rules of spec §2, §3, §5, §6, §7 and §11 that can be read from the source,
checked with ``ast`` (no imports run). Each checker is a function, and each has a
test that feeds it a small source breaking its rule, so every rule is shown to fire."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

PACKAGE = "rzgit"
SRC = Path(__file__).resolve().parent.parent / "src" / PACKAGE
DOC = SRC.parent.parent / "docs" / "ARCHITECTURE.md"

# Lower layers first; a module may import only its own layer or lower ones. A tuple is one
# layer: its modules may import each other. Every module and package directly under ui/
# must be here (spec §2), and §2's diagram must list the same order.
TOP_LAYERS = ("git", "core", "ui", "app")
UI_LAYERS: tuple[str | tuple[str, ...], ...] = (
    "theme", "app_icon", ("display_text", "bring_to_front"), "widgets", "save_dialog",
    "trust_dialog", "settings_window",
    "detached_launcher",
    ("vscode_launcher", "vscode_extension_installer", "vscode_definition", "vscode",
     "terminal_launcher"),
    "app_actions", "panels", "layout",
    ("branch_dialogs", "stash_dialogs", "pull_dialogs", "push_dialogs", "new_worktree_dialog",
     "worktree_dialogs", "discard_dialogs", "recent_repos_menu", "window_status_bar"),
    "commit_window", "diff_window", "main_window", "app_windows",
)
UNLISTED = -2  # a ui module with no layer: a violation


# ---- collecting imports ------------------------------------------------------


def module_imports(source: str, module: str, is_package: bool = False) -> set[str]:
    """Absolute names ``module`` imports. ``from a import b`` gives ``a`` and ``a.b``
    (``b`` may be a submodule). Relative imports are resolved."""
    names: set[str] = set()

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""

            if node.level:
                parts = module.split(".")
                parent = parts[: len(parts) - node.level + (1 if is_package else 0)]
                base = ".".join(filter(None, [*parent, base]))

            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)

    return names


def package_imports(root: Path = SRC) -> dict[str, set[str]]:
    result = {}

    for path in sorted(root.rglob("*.py")):
        parts = [PACKAGE, *path.relative_to(root).with_suffix("").parts]
        is_package = parts[-1] == "__init__"

        if is_package:
            parts.pop()

        module = ".".join(parts)
        result[module] = module_imports(path.read_text(encoding="utf-8"), module, is_package)

    return result


# ---- rules -------------------------------------------------------------------


def _within(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _ui_layers(layers=UI_LAYERS) -> dict[str, int]:
    """Each ui module's layer index; a group's modules share one."""
    return {name: i for i, layer in enumerate(layers)
            for name in ((layer,) if isinstance(layer, str) else layer)}


def _layer_name(index: int) -> str:
    layer = UI_LAYERS[index]
    return layer if isinstance(layer, str) else "(" + ", ".join(layer) + ")"


def _layer(name: str) -> tuple[int, int] | None:
    """(top layer, ui layer) of one of our modules; None for anything else. The ui
    layer is -1 outside ui/ (and for ui/ itself), UNLISTED for a ui module with none."""
    parts = name.split(".")

    if parts[0] != PACKAGE or len(parts) < 2 or parts[1] not in TOP_LAYERS:
        return None

    top = TOP_LAYERS.index(parts[1])

    if parts[1] == "ui" and len(parts) > 2:
        return top, _ui_layers().get(parts[2], UNLISTED)

    return top, -1


def _is_panel_module(name: str) -> bool:
    return _within(name, f"{PACKAGE}.ui.panels") and name.endswith("_panel")


def violations(modules: dict[str, set[str]]) -> list[str]:
    found = []

    for module, imports in sorted(modules.items()):
        def bad(rule: str, imported: str, module: str = module) -> None:
            found.append(f"{module} imports {imported}: {rule}")

        here = _layer(module)

        if here is not None and here[1] == UNLISTED:
            found.append(f"{module}: ui module has no layer in UI_LAYERS (spec §2)")

        for name in sorted(imports):
            if _within(module, f"{PACKAGE}.git") and _within(name, "PySide6"):
                bad("git/ imports no Qt", name)

            if _within(module, f"{PACKAGE}.core") and (
                _within(name, "PySide6.QtWidgets") or _within(name, "PySide6.QtGui")
            ):
                bad("core/ imports no widgets or GUI", name)

            if module == f"{PACKAGE}.ui.layout.layout_model" and _within(name, "PySide6"):
                bad("layout_model imports no Qt", name)

            if _within(module, f"{PACKAGE}.ui.panels") and _within(name, f"{PACKAGE}.git.repo"):
                bad("panels never run git (contract rule 4)", name)

            if _is_panel_module(module) and _is_panel_module(name) and name != module:
                bad("a panel never imports another panel", name)

            there = _layer(name)

            if here is None or there is None:
                continue

            if there[1] == UNLISTED:
                bad("ui module has no layer in UI_LAYERS (spec §2)", name)
            elif there[0] > here[0]:
                bad(f"{TOP_LAYERS[there[0]]}/ is above {TOP_LAYERS[here[0]]}/", name)
            elif here[0] == there[0] and here[1] >= 0 and there[1] > here[1]:
                bad(f"ui {_layer_name(there[1])} is above ui {_layer_name(here[1])}", name)

    return found


def doc_ui_layers(doc: str) -> tuple[str | tuple[str, ...], ...]:
    """The ui order §2's diagram gives: from "ui/    widgets." to the next "↑" line,
    ``a → b/ → (c, d)``; a trailing "/" (a package) is dropped."""
    lines = doc.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith("ui/    widgets."))
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "↑")
    text = " ".join(lines[start:end]).split("widgets.", 1)[1]
    layers: list[str | tuple[str, ...]] = []

    for item in (part.strip() for part in text.split("→")):
        if item.startswith("("):
            layers.append(tuple(n.strip() for n in item.strip("()").split(",") if n.strip()))
        else:
            layers.append(item.rstrip("/"))

    return tuple(layers)


def ui_top_names(root: Path = SRC / "ui") -> set[str]:
    """The modules and packages directly under ui/."""
    return {p.stem for p in root.glob("*.py") if p.stem != "__init__"} | {
        p.name for p in root.iterdir() if p.is_dir() and (p / "__init__.py").exists()}


# ---- tests -------------------------------------------------------------------


def _check(module: str, source: str) -> list[str]:
    return violations({module: module_imports(source, module)})


class ArchitectureTests(unittest.TestCase):
    def test_every_ui_module_has_one_layer(self):
        names = [n for layer in UI_LAYERS for n in ((layer,) if isinstance(layer, str) else layer)]
        self.assertEqual(len(names), len(set(names)), "a ui module in two layers")
        self.assertEqual(set(names), ui_top_names())

    def test_the_spec_diagram_lists_the_same_ui_order(self):
        self.assertEqual(doc_ui_layers(DOC.read_text(encoding="utf-8")), UI_LAYERS)

    def test_codebase_follows_the_rules(self):
        modules = package_imports()
        self.assertIn(f"{PACKAGE}.ui.main_window", modules)  # found the sources
        self.assertEqual(violations(modules), [])


class ArchitectureRuleTests(unittest.TestCase):
    """Each rule fires on a source that breaks it."""

    def assertBreaks(self, module, source, rule):
        found = _check(module, source)
        self.assertTrue(any(rule in v for v in found), f"{rule!r} not in {found}")

    def test_clean_sources_pass(self):
        self.assertEqual(_check("rzgit.ui.panels.files_panel", (
            "from PySide6.QtWidgets import QTreeWidget\n"
            "from rzgit.git.git_models import FileStatus\n"
            "from rzgit.ui.panels.panel import Panel\n"
            "from rzgit.ui.app_actions import AppActions\n"
        )), [])
        self.assertEqual(_check("rzgit.app", "from rzgit.ui.main_window import MainWindow"), [])

    def test_git_imports_no_qt(self):
        self.assertBreaks("rzgit.git.repo", "import PySide6.QtCore", "git/ imports no Qt")

    def test_core_imports_no_widgets_or_gui(self):
        self.assertBreaks("rzgit.core.selection", "from PySide6.QtGui import QColor",
                          "core/ imports no widgets")
        self.assertBreaks("rzgit.core.selection", "from PySide6 import QtWidgets",
                          "core/ imports no widgets")
        self.assertEqual(_check("rzgit.core.selection", "from PySide6.QtCore import QObject"), [])

    def test_layout_model_imports_no_qt(self):
        self.assertBreaks("rzgit.ui.layout.layout_model", "from PySide6.QtCore import Qt",
                          "layout_model imports no Qt")

    def test_panels_never_import_repo(self):
        self.assertBreaks("rzgit.ui.panels.history_panel", "from rzgit.git.repo import Repo",
                          "panels never run git")
        self.assertBreaks("rzgit.ui.panels.panel", "from rzgit.git import repo",
                          "panels never run git")

    def test_panel_imports_no_other_panel(self):
        self.assertBreaks("rzgit.ui.panels.history_panel",
                          "from rzgit.ui.panels.files_panel import FilesPanel",
                          "a panel never imports another panel")

    def test_lower_top_layer_imports_no_higher_one(self):
        self.assertBreaks("rzgit.git.repo", "from rzgit.core.repo_session import Refresh",
                          "core/ is above git/")
        self.assertBreaks("rzgit.core.selection", "from rzgit.ui.panels.panel import Panel",
                          "ui/ is above core/")

    def test_ui_layer_order(self):
        self.assertBreaks("rzgit.ui.panels.panel", "from rzgit.ui.layout.panel_frame import PanelFrame",
                          "ui layout is above ui panels")
        self.assertBreaks("rzgit.ui.theme.app_theme", "from rzgit.ui.widgets import section_header",
                          "ui widgets is above ui theme")
        self.assertBreaks("rzgit.ui.app_actions", "from rzgit.ui.panels.panel import Panel",
                          "ui panels is above ui app_actions")
        self.assertBreaks("rzgit.ui.layout.panel_frame", "from rzgit.ui.main_window import MainWindow",
                          "ui main_window is above ui layout")
        self.assertBreaks("rzgit.ui.main_window", "from rzgit.ui.app_windows import AppWindows",
                          "ui app_windows is above ui main_window")
        # The layers that used to go unchecked (RZG-129).
        self.assertBreaks("rzgit.ui.panels.diff_panel",
                          "from rzgit.ui.commit_window import CommitWindow",
                          "ui commit_window is above ui panels")
        self.assertBreaks("rzgit.ui.panels.history_panel",
                          "from rzgit.ui.worktree_dialogs import WorktreeDialogs",
                          "ui (branch_dialogs, stash_dialogs")
        self.assertBreaks("rzgit.ui.vscode_launcher", "from rzgit.ui.app_actions import AppActions",
                          "ui app_actions is above ui (vscode_launcher")
        self.assertBreaks("rzgit.ui.theme.app_theme",
                          "from rzgit.ui.settings_window import SettingsWindow",
                          "ui settings_window is above ui theme")

    def test_a_group_s_modules_may_import_each_other(self):
        self.assertEqual(_check("rzgit.ui.vscode_definition",
                                "from rzgit.ui.vscode_launcher import VSCodeLauncher"), [])
        self.assertEqual(_check("rzgit.ui.vscode_launcher",
                                "from rzgit.ui.vscode_definition import VSCodeDefinition"), [])

    def test_a_ui_module_with_no_layer_is_a_violation(self):
        self.assertBreaks("rzgit.ui.new_dialogs", "from rzgit.ui.app_actions import AppActions",
                          "ui module has no layer")
        self.assertBreaks("rzgit.ui.panels.panel", "from rzgit.ui.new_dialogs import NewDialogs",
                          "ui module has no layer")
        self.assertBreaks("rzgit.ui.new_dialogs", "", "ui module has no layer")  # imports nothing

    def test_the_spec_diagram_is_read_with_its_groups(self):
        doc = ("```\n ui/    widgets. theme/ → app_icon\n        → (a, b,\n           c) → main\n"
               "  ↑\n```\n")
        self.assertEqual(doc_ui_layers(doc), ("theme", "app_icon", ("a", "b", "c"), "main"))

    def test_relative_imports_are_resolved(self):
        self.assertEqual(
            module_imports("from ..layout import panel_frame", "rzgit.ui.panels.panel"),
            {"rzgit.ui.layout", "rzgit.ui.layout.panel_frame"},
        )
        self.assertBreaks("rzgit.ui.panels.panel", "from ..layout.panel_frame import PanelFrame",
                          "ui layout is above ui panels")


# ---- colours live in the theme (spec §7) -------------------------------------

_HEX_COLOUR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_QT_COLOURS = {"white", "black", "red", "green", "blue", "cyan", "magenta", "yellow",
               "gray", "darkGray", "lightGray", "darkRed", "darkGreen", "darkBlue",
               "darkCyan", "darkMagenta", "darkYellow", "GlobalColor"}


def hard_coded_colours(source: str) -> list[str]:
    """Colours written into ``source``: "#rrggbb" strings and Qt's named colours."""
    found = []

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _HEX_COLOUR.match(node.value):
                found.append(node.value)
        elif (isinstance(node, ast.Attribute) and node.attr in _QT_COLOURS
              and isinstance(node.value, ast.Name) and node.value.id == "Qt"):
            found.append(f"Qt.{node.attr}")

    return found


class ColourRuleTests(unittest.TestCase):
    def test_no_colours_outside_the_theme(self):
        theme = SRC / "ui" / "theme"
        offenders = {
            str(path.relative_to(SRC)): colours
            for path in sorted(SRC.rglob("*.py"))
            if theme not in path.parents
            and (colours := hard_coded_colours(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        self.assertEqual(hard_coded_colours('c = QColor("#ff0000")'), ["#ff0000"])
        self.assertEqual(hard_coded_colours("c = Qt.white"), ["Qt.white"])
        self.assertEqual(hard_coded_colours('c = Qt.GlobalColor.red'), ["Qt.GlobalColor"])
        self.assertEqual(hard_coded_colours('s = "#1 item"; t = "#abc1"'), [])


# ---- context menus (spec §5.2, RZG-134) ------------------------------------------

SHOW_MENU = SRC / "ui" / "widgets" / "context_menu.py"


def menus_shown(source: str) -> list[str]:
    """Calls in ``source`` that show a menu themselves instead of through
    ``show_menu``: ``.exec(...)`` or ``.popup(...)`` given a position (a dialog's
    ``exec()`` takes none, and a ``QDrag``'s takes a ``Qt.DropAction``), or on
    anything named like a menu."""
    found = []

    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("exec", "popup")):
            continue

        receiver = ast.unparse(node.func.value)
        first = ast.unparse(node.args[0]) if node.args else ""

        if "menu" in receiver.lower() or (first and not first.startswith("Qt.DropAction")):
            found.append(f"{node.lineno}: {receiver}.{node.func.attr}({first})")

    return found


class MenuRuleTests(unittest.TestCase):
    def test_every_menu_is_shown_through_show_menu(self):
        offenders = {
            str(path.relative_to(SRC)): calls
            for path in sorted(SRC.rglob("*.py"))
            if path != SHOW_MENU and (calls := menus_shown(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        self.assertEqual(menus_shown("self.menu_for(x).exec(view.mapToGlobal(pos))"),
                         ["1: self.menu_for(x).exec(view.mapToGlobal(pos))"])
        self.assertEqual(menus_shown("self.columns_menu().popup(p)"),
                         ["1: self.columns_menu().popup(p)"])
        self.assertEqual(menus_shown("m = QMenu(self)\nm.exec(QCursor.pos())"),
                         ["2: m.exec(QCursor.pos())"])
        self.assertEqual(menus_shown("self._menu.exec()"), ["1: self._menu.exec()"])
        self.assertEqual(menus_shown("dialog.exec()\nbox.exec()\napp.exec()\n"
                                     "drag.exec(Qt.DropAction.MoveAction)"), [])


# ---- public reads (spec §5.2 rule 8, RZG-145) -------------------------------------

SCREENSHOTS = SRC.parent.parent / "docs" / "screenshots" / "make_screenshots.py"


def private_reads(source: str) -> list[str]:
    """Where ``source`` reads another object's private member, ``x._name`` (not
    ``self``'s own, and not a dunder). Line: code."""
    return [f"{node.lineno}: {ast.unparse(node)}" for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Attribute) and node.attr.startswith("_")
            and not node.attr.startswith("__")
            and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"))]


class PublicReadsRuleTests(unittest.TestCase):
    def test_the_screenshot_script_uses_only_public_reads(self):
        self.assertEqual(private_reads(SCREENSHOTS.read_text(encoding="utf-8")), [])

    def test_the_rule_fires(self):
        self.assertEqual(private_reads("tree = files._list._tree"),
                         ["1: files._list._tree", "1: files._list"])
        self.assertEqual(private_reads("self._x = obj.__class__; files.file_list.tree"), [])


BACKGROUND_WORKER = SRC / "core" / "background_worker.py"
_THREAD_MAKERS = {"QThreadPool", "QRunnable", "Thread", "ThreadPoolExecutor"}


def threads_made(source: str) -> list[str]:
    """Where ``source`` names a way to start a thread of its own (spec §4.1,
    "Background workers": only BackgroundWorker does, RZG-127). Line: code."""
    found = []

    for node in ast.walk(ast.parse(source)):
        name = (node.id if isinstance(node, ast.Name)
                else node.attr if isinstance(node, ast.Attribute) else None)

        if name in _THREAD_MAKERS:
            found.append(f"{node.lineno}: {ast.get_source_segment(source, node)}")
        elif isinstance(node, ast.ImportFrom):
            found += [f"{node.lineno}: import {a.name}" for a in node.names
                      if a.name in _THREAD_MAKERS]

    return sorted(set(found), key=lambda line: int(line.split(":")[0]))


class WorkerRuleTests(unittest.TestCase):
    def test_only_background_worker_makes_threads(self):
        offenders = {
            str(path.relative_to(SRC)): made
            for path in sorted(SRC.rglob("*.py"))
            if path != BACKGROUND_WORKER and (made := threads_made(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        self.assertEqual(threads_made("from PySide6.QtCore import QObject, QThreadPool\n"
                                      "pool = QThreadPool(self)"),
                         ["1: import QThreadPool", "2: QThreadPool"])
        self.assertEqual(threads_made("threading.Thread(target=f).start()"),
                         ["1: threading.Thread"])
        self.assertEqual(threads_made("QThread.currentThread()\nthreading.Event()"), [])


GIT_RUNNER = SRC / "git" / "git_runner.py"
_OS_STARTERS = ("system", "popen", "exec", "spawn", "posix_spawn", "fork")


def processes_started(source: str) -> list[str]:
    """Where ``source`` starts a process with Python's own tools (spec §4.1, "One
    git runner": only the git runner does, RZG-135): a call into ``subprocess``, or
    ``os.system``/``popen``/``exec*``/``spawn*``. ``subprocess.Popen[bytes]`` as a
    type isn't a call. Line: code."""
    found = []

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            found.append(f"{node.lineno}: from subprocess import …")  # a call we can't see
            continue

        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)):
            continue

        module, name = node.func.value.id, node.func.attr

        if module == "subprocess" or (module == "os" and name.startswith(_OS_STARTERS)):
            found.append(f"{node.lineno}: {ast.get_source_segment(source, node.func)}")

    return found


def processes_signalled(source: str) -> list[str]:
    """Where ``source`` signals a process itself, ``os.kill``/``os.killpg`` (RZG-174:
    only the git runner's ``StopHandle`` does). Line: code."""
    return [f"{node.lineno}: {ast.get_source_segment(source, node.func)}"
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
            and node.func.attr in ("kill", "killpg")]


class GitRunnerRuleTests(unittest.TestCase):
    def test_only_the_git_runner_stops_processes(self):
        offenders = {
            str(path.relative_to(SRC)): signalled
            for path in sorted(SRC.rglob("*.py"))
            if path != GIT_RUNNER and (signalled := processes_signalled(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_stop_rule_fires(self):
        self.assertEqual(processes_signalled("os.killpg(p.pid, 15)\nos.kill(pid, 9)\n"
                                             "stop.kill()\nos.getpid()"),
                         ["1: os.killpg", "2: os.kill"])

    def test_only_the_git_runner_starts_processes(self):
        offenders = {
            str(path.relative_to(SRC)): started
            for path in sorted(SRC.rglob("*.py"))
            if path != GIT_RUNNER and (started := processes_started(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        self.assertEqual(processes_started('subprocess.run(["git", "status"])\n'
                                           'proc = subprocess.Popen(args)'),
                         ["1: subprocess.run", "2: subprocess.Popen"])
        self.assertEqual(processes_started("os.system('git gc')\nos.execvp('git', a)"),
                         ["1: os.system", "2: os.execvp"])
        self.assertEqual(processes_started("p: subprocess.Popen[bytes]\nos.killpg(p.pid, 15)\n"
                                           "x = subprocess.DEVNULL"), [])
        self.assertEqual(processes_started("from subprocess import run"),
                         ["1: from subprocess import …"])


# ---- §11: signal names ------------------------------------------------------

_PAST_TENSE = {"done", "found", "read"}  # irregular past tenses, beside every "…ed"


def badly_named_signals(source: str) -> list[str]:
    """The signals of ``source``'s public classes whose name doesn't say an event
    happened (spec §11): its last word is a past tense (``…_changed``,
    ``…_requested``, ``…_clicked``, ``finished``, ``matches_found``, …) or it is
    ``idle``. A private class (a worker's relay) names its signals as it likes.
    Line: name."""
    found = []

    for cls in ast.walk(ast.parse(source)):
        if not isinstance(cls, ast.ClassDef) or cls.name.startswith("_"):
            continue

        for node in cls.body:
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name) and node.value.func.id == "Signal"):
                continue

            for target in node.targets:
                name = target.id if isinstance(target, ast.Name) else ""
                last = name.rsplit("_", 1)[-1]

                if not (last.endswith("ed") or last in _PAST_TENSE or name == "idle"):
                    found.append(f"{node.lineno}: {cls.name}.{name}")

    return found


class StartupImportTests(unittest.TestCase):
    """Modules only the rare VS Code actions use load when they're used, not at every
    start (RZG-166: 35 ms of imports): packing the extension, and the definition
    socket. (zipfile itself PySide6 imports.)"""

    LATER = ("xml.sax.saxutils", "PySide6.QtNetwork", "urllib.request", "http.client", "ssl")

    def test_starting_the_app_doesn_t_import_them(self):
        code = ("import sys, rzgit.app\n"
                f"print(' '.join(m for m in {self.LATER!r} if m in sys.modules))")
        env = {**os.environ, "PYTHONPATH": str(SRC.parent), "QT_QPA_PLATFORM": "offscreen"}
        found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                               env=env, check=True).stdout.split()
        self.assertEqual(found, [])


class SignalNameTests(unittest.TestCase):
    def test_every_signal_names_an_event(self):
        offenders = {
            str(path.relative_to(SRC)): bad
            for path in sorted(SRC.rglob("*.py"))
            if (bad := badly_named_signals(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        source = ("class Search(QObject):\n"
                  "    matches = Signal(object)\n"
                  "    progress = Signal(str)\n"
                  "    matches_found = Signal(object)\n"
                  "    changed = Signal()\n"
                  "    open_requested = Signal(str)\n"
                  "    done = Signal()\n"
                  "    idle = Signal()\n"
                  "class _Relay(QObject):\n"
                  "    item = Signal(object)\n")
        self.assertEqual(badly_named_signals(source),
                         ["2: Search.matches", "3: Search.progress"])


# ---- §11: module-level state ------------------------------------------------

# The module-level state the app has, each for its reason (spec §11).
MODULE_STATE = {
    "core/preferences.py:_DECLARED": "the settings registry, filled by declare() at import",
    "ui/settings_window.py:_BUTTONS": "the page button registry, filled at import",
    "git/git_env.py:_safe_directories": "the trusted folders of other users (safe.directory), "
                                     "which TrustGate hands over for every git process",
    "core/commit_index.py:_sha": "a function (attrgetter), not state",
}
_MUTABLE_CALLS = {"list", "dict", "set", "defaultdict", "OrderedDict", "deque", "Counter",
                  "bytearray"}
_MUTABLE_VALUES = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)


def module_state(source: str) -> list[str]:
    """The module-level names of ``source`` that may hold state (spec §11): one
    bound to a mutable container (a list, dict or set, written or called), or a
    lowercase name, which says it varies. Constants are UPPER_CASE and immutable
    (tuples, frozensets, ``MappingProxyType``); type aliases are PascalCase;
    ``log`` and dunders are allowed. Line: name."""
    found = []

    for node in ast.parse(source).body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue

        value = node.value
        mutable = isinstance(value, _MUTABLE_VALUES) or (
            isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
            and value.func.id in _MUTABLE_CALLS)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]

        for target in targets:
            if not isinstance(target, ast.Name):
                continue

            name = target.id
            lowercase = (name.lstrip("_")[:1].islower() and name != "log"
                         and not name.startswith("__"))

            if mutable or lowercase:
                found.append(f"{node.lineno}: {name}")

    return found


class ModuleStateTests(unittest.TestCase):
    def test_module_state_is_only_the_allowed(self):
        found = {
            f"{path.relative_to(SRC).as_posix()}:{line.split(': ')[1]}"
            for path in sorted(SRC.rglob("*.py"))
            for line in module_state(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(found, set(MODULE_STATE))

    def test_the_rule_fires(self):
        source = ("TABLE = {'a': 1}\n"
                  "ROWS: list[int] = []\n"
                  "cache = None\n"
                  "seen = set()\n"
                  "FROZEN = MappingProxyType({'a': 1})\n"
                  "NAMES = ('a', 'b')\n"
                  "Value = int | str\n"
                  "log = logging.getLogger(__name__)\n"
                  "__version__ = '1'\n")
        self.assertEqual(module_state(source), ["1: TABLE", "2: ROWS", "3: cache", "4: seen"])


# ---- §10: no mode only tests use ---------------------------------------------

# The app's objects a class is given (spec §8.1). None for one of them was a mode
# only tests used (an in-memory store, a window alone); tests build them in
# tests/support.py instead.
COLLABORATORS = frozenset({
    "AppSettings", "Preferences", "RecentRepos", "SaveDialog", "FileSaver", "SavedLayouts",
    "ColumnPrefs", "SortPrefs", "CommitDrafts", "FindOptions", "WorktreeReader",
    "WindowDirectory", "ThemeManager",
})
OPTIONAL_COLLABORATORS = {
    "core/trust_gate.py:TrustGate.__init__:settings": "a security path (spec §4.1), "
                                                     "kept out of RZG-144",
}


def optional_collaborators(source: str) -> list[str]:
    """Parameters and dataclass fields annotated ``<collaborator> | None`` with a
    None default, as ``Class.function:name`` (``Class:name`` for a field)."""
    found = []

    def optional(annotation: ast.expr | None, default: ast.expr | None) -> bool:
        if annotation is None or not (isinstance(default, ast.Constant)
                                      and default.value is None):
            return False

        text = ast.unparse(annotation).replace("'", "").replace('"', "")
        parts = {part.strip() for part in text.split("|")}
        return "None" in parts and bool(parts & COLLABORATORS)

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, child.name)

                for field in child.body:
                    if (isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
                            and optional(field.annotation, field.value)):
                        found.append(f"{child.name}:{field.target.id}")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = child.args
                positional = args.posonlyargs + args.args
                defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
                pairs = list(zip(positional, defaults)) + list(zip(args.kwonlyargs,
                                                                   args.kw_defaults))
                name = f"{owner}.{child.name}" if owner else child.name

                for arg, default in pairs:
                    if optional(arg.annotation, default):
                        found.append(f"{name}:{arg.arg}")

    visit(ast.parse(source), "")
    return found


class RequiredCollaboratorTests(unittest.TestCase):
    def test_the_app_s_objects_are_required(self):
        found = {
            f"{path.relative_to(SRC).as_posix()}:{item}"
            for path in sorted(SRC.rglob("*.py"))
            for item in optional_collaborators(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(found, set(OPTIONAL_COLLABORATORS))

    def test_the_rule_fires(self):
        source = ("class A:\n"
                  "    prefs: Preferences | None = None\n"
                  "    recent: RecentRepos\n"
                  "    def __init__(self, s: AppSettings | None = None, *,\n"
                  "                 w: 'WindowDirectory | None' = None, n: int | None = None,\n"
                  "                 r: RecentRepos | None):\n"
                  "        pass\n"
                  "def f(saver: SaveDialog | None = None): pass\n")
        self.assertEqual(optional_collaborators(source),
                         ["A.__init__:s", "A.__init__:w", "A:prefs", "f:saver"])


# ---- names only one module may use ------------------------------------------


def names_used(source: str, names: set[str]) -> list[str]:
    """Where ``source``'s code (not its text) names one of ``names``: a name, an
    attribute or an import. Line: name."""
    found = []

    for node in ast.walk(ast.parse(source)):
        name = (node.id if isinstance(node, ast.Name)
                else node.attr if isinstance(node, ast.Attribute) else None)

        if name in names:
            found.append(f"{node.lineno}: {name}")
        elif isinstance(node, ast.ImportFrom):
            found += [f"{node.lineno}: {a.name}" for a in node.names if a.name in names]

    return sorted(found, key=lambda line: int(line.split(":")[0]))


def _users(names: set[str]) -> set[str]:
    return {path.relative_to(SRC).as_posix() for path in sorted(SRC.rglob("*.py"))
            if names_used(path.read_text(encoding="utf-8"), names)}


class OwnerRuleTests(unittest.TestCase):
    def test_only_the_theme_manager_sets_a_stylesheet(self):
        # spec §7.3: one stylesheet for the whole app, applied by ThemeManager
        self.assertEqual(_users({"setStyleSheet"}), {"ui/theme/theme_manager.py"})

    def test_only_app_settings_uses_qsettings(self):
        # spec §6.3: AppSettings is the only code that touches QSettings
        self.assertEqual(_users({"QSettings"}), {"core/app_settings.py"})

    def test_the_rule_fires(self):
        source = ('"""QSettings, in text."""\n'
                  "from PySide6.QtCore import QSettings\n"
                  "s = QSettings()\n"
                  "w.setStyleSheet('')\n")
        self.assertEqual(names_used(source, {"QSettings", "setStyleSheet"}),
                         ["2: QSettings", "3: QSettings", "4: setStyleSheet"])


# ---- §3: packages -----------------------------------------------------------


def package_init_problems(source: str, top: bool = False) -> list[str]:
    """What an ``__init__.py`` holds besides a docstring (spec §3: no registries or
    re-exports hidden in packages); the top package may set ``__version__``."""
    found = []

    for index, node in enumerate(ast.parse(source).body):
        docstring = (index == 0 and isinstance(node, ast.Expr)
                     and isinstance(node.value, ast.Constant)
                     and isinstance(node.value.value, str))
        version = (top and isinstance(node, ast.Assign) and len(node.targets) == 1
                   and isinstance(node.targets[0], ast.Name)
                   and node.targets[0].id == "__version__")

        if not (docstring or version):
            found.append(f"{node.lineno}: {ast.unparse(node)[:40]}")

    return found


class PackageTests(unittest.TestCase):
    def test_package_files_hold_only_a_docstring(self):
        offenders = {
            str(path.relative_to(SRC)): bad
            for path in sorted(SRC.rglob("__init__.py"))
            if (bad := package_init_problems(path.read_text(encoding="utf-8"), top=path.parent == SRC))
        }
        self.assertEqual(offenders, {})

    def test_the_rule_fires(self):
        self.assertEqual(package_init_problems('"""Doc."""\nfrom .a import B\n__version__ = "1"'),
                         ["2: from .a import B", "3: __version__ = '1'"])
        self.assertEqual(package_init_problems('"""Doc."""\n__version__ = "1"', top=True), [])


# ---- §5.3: the registry -----------------------------------------------------

PANELS = SRC / "ui" / "panels"


def panel_classes(source: str) -> set[str]:
    """The classes ``source`` defines with ``Panel`` as a base."""
    return {node.name for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef)
            and any(isinstance(base, ast.Name) and base.id == "Panel" for base in node.bases)}


def registered_panels(source: str) -> set[str]:
    """The names in ``source``'s ``PANEL_TYPES`` tuple."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign):
            target = node.targets[0]
        else:
            continue

        if isinstance(target, ast.Name) and target.id == "PANEL_TYPES":
            assert isinstance(node.value, ast.Tuple)
            return {e.id for e in node.value.elts if isinstance(e, ast.Name)}

    return set()


class RegistryTests(unittest.TestCase):
    def test_every_panel_is_registered(self):
        defined = set().union(*(panel_classes(p.read_text(encoding="utf-8")) for p in PANELS.glob("*.py")))
        registered = registered_panels((PANELS / "panel_registry.py").read_text(encoding="utf-8"))
        self.assertEqual(defined, registered)
        self.assertGreater(len(defined), 10)  # the walk found them

    def test_the_rule_fires(self):
        self.assertEqual(panel_classes("class A(Panel): pass\nclass B(QWidget): pass"), {"A"})
        self.assertEqual(registered_panels("PANEL_TYPES: tuple = (A, B)"), {"A", "B"})


# ---- citations --------------------------------------------------------------

ROOT = SRC.parent.parent
_CITATION = re.compile(r"§(\d+(?:\.\d+)?)")
_HEADING = re.compile(r"^#{2,3} (\d+(?:\.\d+)?)[. ]", re.M)


def missing_sections(text: str, doc: str) -> list[str]:
    """The ``§n`` and ``§n.m`` cited in ``text`` that ``doc`` has no heading for."""
    return sorted(set(_CITATION.findall(text)) - set(_HEADING.findall(doc)))


class CitationTests(unittest.TestCase):
    def test_every_cited_section_exists(self):
        doc = DOC.read_text(encoding="utf-8")
        offenders = {
            str(path.relative_to(ROOT)): missing
            for root in (SRC, ROOT / "tests", ROOT / "docs")
            for path in sorted(root.rglob("*"))
            if path.suffix in (".py", ".md") and path != DOC
            and (missing := missing_sections(path.read_text(encoding="utf-8"), doc))
        }
        self.assertEqual(offenders, {})
        self.assertIn("4.1", _HEADING.findall(doc))  # the headings are read

    def test_the_rule_fires(self):
        doc = "## 4. State\n\n### 4.1 RepoSession\n\n## 11. Conventions\n"
        # written as \u00a7, so this file itself cites nothing missing
        self.assertEqual(missing_sections("spec \u00a74.1, \u00a74, \u00a711 and \u00a74.9, \u00a712", doc),
                         ["12", "4.9"])
