#!/usr/bin/env python3
"""Start RZGit from this worktree's own source, as `rz-workflow run` does. The same on Windows and Linux.

    rz-workflow run [REPOSITORY] [--my-settings] [--seconds N]

It uses the main checkout's virtualenv, as run_tests.py does. RZGit gets new settings that are deleted when it closes,
so a test launch never changes your theme, layout or recent repositories; --my-settings uses yours instead. The new ones
hold only the repositories you already trust. For any other, RZGit asks as usual, and the answer isn't kept.
Commit drafts go to Qt's test folder. It runs until the window is closed, or for --seconds, and then the exit code is
RZGit's own (3 if it wouldn't quit). Qt picks the display system unless QT_QPA_PLATFORM says otherwise.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worktree_python import INSIDE, own_source, second_process  # noqa: E402

SECONDS_TO_QUIT = 15
SETTINGS = "RZGIT_LAUNCH_SETTINGS"  # the second process's settings folder; empty for the user's own


def use_settings_in(folder):
    """New settings in this folder, with only the repositories you already trust: without them, RZGit asks again."""
    from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths
    from rzgit.core.app_settings import AppSettings
    QCoreApplication.setOrganizationName("RZGit")   # as app.py names them: they say where the settings are
    QCoreApplication.setApplicationName("RZGit")
    yours = AppSettings()
    trusted, safe = yours.trusted_repos, yours.safe_directories
    for form in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):    # RZGit's on Linux, and on Windows
        QSettings.setPath(form, QSettings.Scope.UserScope, folder)
    QStandardPaths.setTestModeEnabled(True)
    new = AppSettings()
    new.trusted_repos, new.safe_directories = trusted, safe


def quit_app():
    """Ask until it's gone: a quit from before the app's event loop starts is ignored, and so is one while a box waits
    for an answer. A box is never answered here: it may be asking whether to trust the repository."""
    from PySide6.QtCore import QCoreApplication, QMetaObject, Qt
    end = time.monotonic() + SECONDS_TO_QUIT
    while time.monotonic() < end:
        app = QCoreApplication.instance()
        if app is not None:
            QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)
        time.sleep(0.2)
    print("RZGit didn't quit: a box is probably waiting for an answer (whether to trust the repository, say). "
          "Run it without --seconds to see.", file=sys.stderr, flush=True)
    os._exit(3)


def main():
    arguments = sys.argv[1:]
    inside = arguments[:1] == [INSIDE]
    if inside:
        arguments = arguments[1:]
    parser = argparse.ArgumentParser(description="Start RZGit from this worktree's own source.")
    parser.add_argument("repository", nargs="?", help="the repository to open")
    parser.add_argument("--my-settings", action="store_true", help="use your own settings, and save to them")
    parser.add_argument("--seconds", type=float, help="quit by itself after this long")
    args = parser.parse_args(arguments)
    if not inside:
        command, env = second_process(__file__, arguments)
        # Deleted here, since RZGit saves its settings until the very end of its process
        with tempfile.TemporaryDirectory(prefix="rzgit-settings-", ignore_cleanup_errors=True) as folder:
            env[SETTINGS] = "" if args.my_settings else folder
            code = subprocess.run(command, env=env).returncode
        sys.exit(code)

    own_source()
    from rzgit.app import main as rzgit
    if os.environ.get(SETTINGS):
        use_settings_in(os.environ[SETTINGS])
    if args.seconds is not None:
        timer = threading.Timer(args.seconds, quit_app)
        timer.daemon = True
        timer.start()
    sys.exit(rzgit(["rzgit", *([args.repository] if args.repository else [])]))


if __name__ == "__main__":
    main()
