"""How run_tests.py and launch.py start again in the shared virtualenv, with this worktree's own source.

It imports nothing from the rz plugin: `rz-workflow run` doesn't put the plugin's test_progress.py on PYTHONPATH.
"""
import os
import subprocess
import sys
from pathlib import Path

INSIDE = "--inside"  # the first argument of the second process


def second_process(file, arguments):
    """(command, environment) that run the file again in the shared virtualenv, with this worktree's src first."""
    git = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True).stdout.strip()
    if not git or not Path("src", "rzgit").is_dir():
        sys.exit("run this from the root of the main checkout or a worktree")

    python = Path(git).parent / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        sys.exit(f"{python} isn't there: make the virtualenv first (.claude/workflow/SETUP.md)")

    # What's on PYTHONPATH already has test_progress.py
    path = os.pathsep.join(filter(None, (str(Path("src").resolve()), os.environ.get("PYTHONPATH"))))
    # A crash inside Qt would otherwise end the run without a word
    env = {**os.environ, "PYTHONPATH": path, "PYTHONFAULTHANDLER": "1"}
    return [str(python), str(Path(file).resolve()), INSIDE, *arguments], env


def own_source():
    """Stop unless rzgit is this worktree's."""
    import rzgit
    if not Path(rzgit.__file__).resolve().is_relative_to(Path.cwd().resolve()):
        sys.exit(f"rzgit comes from {rzgit.__file__}, not from this worktree")
