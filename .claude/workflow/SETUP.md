# Setting up RZGit

For a person, or for Claude (`/rze:setup` follows this file).

## The shared workflow

1. Install [Claude Code](https://code.claude.com/docs), Git and Python 3.11 or later.
2. In a terminal: `claude plugin install rze --marketplace b1nary0/rze-workflow`
3. In this repository, start `claude` and run `/rze:setup`. It checks what's missing and asks for your own settings.

## This repository

1. Make the virtualenv in the main checkout, as the README's Setup says for your platform. Lane worktrees share it.
2. Add mypy and ruff to it, at the versions in the README's Development section. The tests run them, and skip those
   checks without them.
3. Choose a test repository: a large real git repository, not this one. RZGit is launched against it and clones it, and
   never writes to it. `rze-workflow local set test-repo <path>`

## Checking it works

From the main checkout, `python3 .claude/workflow/run_tests.py` (`python` on Windows). It ends with
`=== 1 of 1 runs passed`.
