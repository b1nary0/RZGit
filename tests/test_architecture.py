"""The import rules of spec §2, checked on the source with ``ast`` (no imports run)."""

from __future__ import annotations

import ast
import re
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
    "theme", "app_icon", "widgets", "save_dialog", "trust_dialog", "settings_window",
    ("vscode_launcher", "vscode_extension_installer", "vscode_definition", "vscode"),
    "app_actions", "panels", "layout",
    ("branch_dialogs", "stash_dialogs", "pull_dialogs", "push_dialogs", "worktree_dialogs",
     "recent_repos_menu"),
    "commit_window", "main_window", "app_windows",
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
        result[module] = module_imports(path.read_text(), module, is_package)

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


class RuleTests(unittest.TestCase):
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
            and (colours := hard_coded_colours(path.read_text()))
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
            if path != SHOW_MENU and (calls := menus_shown(path.read_text()))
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
            if path != BACKGROUND_WORKER and (made := threads_made(path.read_text()))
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


class GitRunnerRuleTests(unittest.TestCase):
    def test_only_the_git_runner_starts_processes(self):
        offenders = {
            str(path.relative_to(SRC)): started
            for path in sorted(SRC.rglob("*.py"))
            if path != GIT_RUNNER and (started := processes_started(path.read_text()))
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


if __name__ == "__main__":
    unittest.main()
