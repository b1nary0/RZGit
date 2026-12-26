from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

import rzgit
from rzgit import __version__
from rzgit.core.app_settings import AppSettings
from rzgit.core.column_prefs import ColumnPrefs
from rzgit.core.commit_drafts import CommitDrafts, drafts_folder
from rzgit.core.file_saver import FileSaver
from rzgit.core.gc_on_main_thread import GcOnMainThread
from rzgit.core.preferences import Preferences
from rzgit.core.quit_on_signal import QuitOnSignal
from rzgit.core.recent_repos import RecentRepos
from rzgit.core.sort_prefs import SortPrefs
from rzgit.core.update_check import UpdateCheck
from rzgit.ui.app_icon import app_icon
from rzgit.ui.app_windows import AppWindows
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.core.find_query import FindOptions
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.theme.theme_manager import ThemeManager
from rzgit.ui.widgets.message_box import Prompts


def _name_the_process() -> None:
    """On Windows, the taskbar groups the windows as RZGit's, under its icon, not Python's.
    The Start menu shortcut has the same name (packaging/windows)."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RZGit.RZGit")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    _name_the_process()
    app = QApplication(argv)
    GcOnMainThread.install(app)  # never collect on the git worker (spec §4.1)
    QuitOnSignal.install(app)  # SIGTERM, SIGHUP: as Quit, so the drafts are written
    app.setApplicationName("RZGit")
    app.setOrganizationName("RZGit")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("rzgit")
    app.setWindowIcon(app_icon())  # every window and dialog
    settings = AppSettings()
    prefs = Preferences(settings)  # the Settings window's settings (spec §8.2)
    # The saved theme, before any widget exists: the window never shows another first.
    theme = ThemeManager(app, prefs)
    drafts = CommitDrafts(drafts_folder())  # shared by every window (spec §8.1)
    prompts = Prompts()  # every box (spec §8)
    # Whether this RZGit is the newest version (§11, RZG-182): here only, so screenshots
    # and tests have none.
    updates = UpdateCheck(__version__, Path(rzgit.__file__))
    windows = AppWindows(app, settings, theme, drafts, ColumnPrefs(settings),
                         SortPrefs(settings), prefs=prefs, recent=RecentRepos(settings),
                         saver=SaveDialog(FileSaver(settings), prompts),  # every save (§8.3)
                         layouts=SavedLayouts(settings),  # every window's (spec §6.3)
                         find=FindOptions(),  # every find bar's toggles (spec §5.4)
                         prompts=prompts, updates=updates)

    window = windows.new_window()
    window.show()
    updates.start()

    # Open a repo from the command line (its errors shown), else the last one used.
    args = [a for a in argv[1:] if not a.startswith("-")]

    if args:
        window.session.open(args[0])
    else:
        window.open_last_repo()

    code = app.exec()
    updates.shutdown()
    windows.shutdown()  # wait for a git command still running
    return code
