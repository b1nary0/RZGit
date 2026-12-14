from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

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
from rzgit.ui.app_icon import app_icon
from rzgit.ui.app_windows import AppWindows
from rzgit.ui.layout.saved_layouts import SavedLayouts
from rzgit.core.find_query import FindOptions
from rzgit.ui.save_dialog import SaveDialog
from rzgit.ui.theme.theme_manager import ThemeManager, ThemeMode
from rzgit.ui.widgets.message_box import Prompts


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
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
    theme = ThemeManager(app, mode=ThemeMode(settings.theme_mode),
                         colour_blind=settings.colour_blind, prefs=prefs)
    drafts = CommitDrafts(drafts_folder())  # shared by every window (spec §8.1)
    prompts = Prompts()  # every box (spec §8)
    windows = AppWindows(app, settings, theme, drafts, ColumnPrefs(settings),
                         SortPrefs(settings), prefs=prefs, recent=RecentRepos(settings),
                         saver=SaveDialog(FileSaver(settings), prompts),  # every save (§8.3)
                         layouts=SavedLayouts(settings),  # every window's (spec §6.3)
                         find=FindOptions(),  # every find bar's toggles (spec §5.4)
                         prompts=prompts)

    window = windows.new_window()
    window.show()

    # Open a repo from the command line (its errors shown), else the last one used.
    args = [a for a in argv[1:] if not a.startswith("-")]

    if args:
        window.session.open(args[0])
    else:
        window.open_last_repo()

    code = app.exec()
    windows.shutdown()  # wait for a git command still running
    return code
