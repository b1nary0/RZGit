<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="src/rzgit/ui/assets/splash/splash-transparent_dark@2x.png">
    <img src="src/rzgit/ui/assets/splash/splash-transparent_light@2x.png" alt="RZGit" width="640">
  </picture>
</p>

<p align="center">
  <a href="docs/screenshots/readme-light.png"><img src="docs/screenshots/readme-light.png" alt="RZGit in the Light theme" width="49%"></a>
  <a href="docs/screenshots/readme-dark.png"><img src="docs/screenshots/readme-dark.png" alt="RZGit in the Dark theme" width="49%"></a>
</p>

# RZGit

**[How to use RZGit](docs/USAGE.md)**: every feature, with pictures and a table of the
keyboard shortcuts.

A Qt (PySide6) git client for Linux and Windows. It drives the `git` command-line tool,
so your existing config, credential helpers, SSH keys and hooks just work.

## Setup

RZGit needs git 2.31 or later.

### Linux

PySide6 comes from the system (`dnf install python3-pyside6`). The virtualenv
shares it via `--system-site-packages` and installs this project in editable
mode:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e . --config-settings editable_mode=compat
```

(`editable_mode=compat` keeps Pylance able to resolve the `src/` imports.) It also
installs Pygments, at the version `pyproject.toml` pins, which colours code in the Diff
panel.

### Windows

With [Git for Windows](https://git-scm.com/download/win) and Python 3.11 or later, in
PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\pip install -e . --config-settings editable_mode=compat
```

Below, write `.venv\Scripts\` for `.venv/bin/`.

### Development

For development, also install mypy and ruff, which the tests run (the `dev` extra's
pins):

```sh
.venv/bin/pip install mypy==2.4.1 ruff==0.17.6
```

To work on it with Claude Code, follow [the workflow's setup](.claude/workflow/SETUP.md).

## Running

```sh
.venv/bin/rzgit [path/to/repo]
```

With no path, it reopens the last repository you used.

### Start menu (Windows)

To add RZGit to the Start menu, with its icon:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\install-shortcut.ps1
```

It installs for your user only and starts this checkout's `.venv\Scripts\rzgitw.exe`, which
is `rzgit` without a console window. Run it again after moving the checkout or updating the
icons. To remove it, add `-Uninstall`.

### App launcher entry (Linux)

To list RZGit in your desktop's launcher and menus, with its icon:

```sh
packaging/linux/install-desktop.sh
```

It installs for your user only, under `~/.local/share`, and the entry starts this
checkout's `.venv/bin/rzgit`. Run it again after moving the checkout or updating the
icons: each run is a clean reinstall. With xdg-utils installed it uses them, so any
desktop is told about the entry at once. To remove it:

```sh
packaging/linux/install-desktop.sh --uninstall
```

## Tests

```sh
.venv/bin/python -m unittest discover -v -s tests -t .
```

## VS Code

Open `RZGit.code-workspace` and install the recommended extensions.

- **F5** launches the app on this repo under the debugger. The Run and Debug
  panel also has a "choose repo…" config and a "current test file" config.
- **Ctrl+Shift+B** runs the app; the default test task runs the suite.
- The Testing panel discovers the unittest suite automatically.

## Layout

- `src/rzgit/git/` — git backend (wraps the `git` CLI)
- `src/rzgit/ui/` — Qt widgets
- `tests/` — backend tests against throwaway repos
- `.vscode/` — shared editor settings, launch configs and tasks
