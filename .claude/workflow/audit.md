# Audit: RZGit

Read by the `audit` skill (`.claude/skills/audit/SKILL.md`), which holds the method. Per repository, never synced. It points at the rules instead of copying them.

**Security comes first here.** RZGit opens repositories that other people made, and git runs programs that a repository's own files can name. Do the Security pass on every audit, and in full when the change touches anything under "Where input comes in".

## Principles

Where they're written:

1. `docs/ARCHITECTURE.md`: the rulebook. Always §2 (layering), §4.1 (the session, threads, the git environment) and §11 (conventions), plus the section for the code being audited.
2. `CLAUDE.md`, in full.
3. The docstring of each module being audited. "spec §n" in one names the rule it follows.
4. The issue's Decisions in Linear, and its epic's, for a change made under an issue.

`ARCHITECTURE.md` names the test that holds each rule. **Look hardest at the rules marked "not tested":** a tested rule fails the suite by itself.

If two of these disagree, that's a contradiction to report, not a ranking to apply. A design decision that changes is written in `ARCHITECTURE.md` first.

## Layers

`docs/ARCHITECTURE.md` §2: git/ → core/ → ui/, and the order inside ui/. `tests/test_architecture.py` checks imports. An audit asks what it can't: is the code in the layer its subject belongs to?

## Security

**What's protected:** the user's account (no program runs that they didn't agree to), their work (nothing is lost without a clear question), and their credentials.

**Who could attack:**
- **Whoever made a repository** the user opens: its `.git/config`, includes, hooks, attributes, submodules, worktree records, symlinks, file names, ref names, commit messages, authors and contents
- **A remote:** its output, its refs, and how much it sends or how long it takes
- **Another user of the same machine:** folders in `/tmp`, sockets, files left readable, repositories they own

The user's own git config, environment and settings are trusted.

### Where input comes in, and the rule that holds it

| Input | Rule | Where | Tests |
|---|---|---|---|
| A repository's config, on reads | command-scope overrides beat every key that would run a program on `status`, `log` or `diff` | `git/git_env.py` | `test_git_env` |
| Config, hooks and filters, on writes and network commands | an allowlist of harmless keys; anything else asks the user first | `git/repo_trust.py`, `core/trust_gate.py` | `test_repo_trust`, `test_trust_gate` |
| A repository another user owns | asked for separately, then passed as `safe.directory` | `core/trust_gate.py` | `test_trust_gate` |
| Programs to start | found on the PATH only, never in the current folder; a Windows batch file gets each argument quoted, or doesn't start | `git/program_path.py`, `ui/detached_launcher.py` | `test_program_path`, `test_detached_launcher` |
| Paths and ref names, as arguments | after `--` or `--end-of-options`; paths with `--literal-pathspecs` | `git/repo.py`, `core/network_worker.py` | `test_repo`, `test_branch_names` |
| Text from a repository, on screen | always plain text, never HTML; boxes go through `Prompts` | `ui/widgets/plain_text.py`, `message_box.py` | `test_plain_text_rule` |
| Long or endless output | capped in length, and read as a stream | `git/`, `core/network_worker.py` | `test_output_decoding`, `test_network_worker` |
| The VS Code socket | the user's own `0700` folder, not a link; on Windows a pipe with a random name, written in the user's own `%LOCALAPPDATA%`; replies are capped | `core/vscode_socket.py`, `assets/vscode/extension.js` | `test_vscode_socket`, `test_vscode_extension` |
| The settings files | private to the user (`0600`, in a `0700` folder; on Windows in `%APPDATA%`); bad values are dropped | `core/app_settings.py` | `test_app_settings` |

### Questions for each change

- **Starting programs:** does it start one other than through `git_runner.start()`, `DetachedLauncher`, `vscode_extension_installer` or `vscode_definition`? Could a repository choose the program, an argument, the folder it runs in or its environment?
- **A new git command:** would it run a hook, a filter, a pager, an editor, `gpg`, `ssh` or a helper? Do the overrides cover it? Is it a read that writes?
- **A key added to the allowlist:** can its value ever name a program, a URL or a file that leads to one, in any git version since 2.31? Check git's own documentation, not memory.
- **Opening a repository:** does every route still go through the one `TrustGate`, before anything in the repository is read by git? Submodules and linked worktrees too?
- **A new argument:** could a name starting with `-`, or holding a newline, a NUL or `..`, mean something else?
- **Files:** does it follow a symlink out of the repository? Could another process swap the file between the check and the use? Are new files private when what's in them is?
- **Text on screen:** a new label, tooltip, menu entry or list row: is it plain? Could a name with control or right-to-left characters pass for another in a question the user must answer?
- **Losing work:** discard, clean, reset, `--force`, delete. Does it ask, name exactly what will go, and check the state again just before? Do untracked files go to the trash?
- **Credentials:** could a URL with a password in it, or a helper's output, reach a log, an error box, a tooltip or a saved file?
- **The network:** does it connect only when the user asked for it? The one exception is the update check, which uses only RZGit's own checkout.
- **Dependencies:** a new or updated package: is it pinned as the others are, and does it parse input from a repository?

**Levels.** A repository that can run a program without the user agreeing, or a lost change with no question asked, is always **Must fix**. So is removing or weakening one of the rules above without a Decision that says so.

**Trying an attack:** only in a scratch repository made for it, under a fresh `mktemp -d` folder, with a harmless program such as one that creates a marker file. Never in the test repository, and never with a real remote or real credentials.

**Reporting:** say in the report's first line if a finding can be used against a version already on `main`. Then the fix comes before the details go anywhere public.

## Formatting

- `docs/ARCHITECTURE.md` §11: type hints, names, signals, module state, blank lines around control structures.
- `tests.test_static_checks` runs mypy and ruff with the settings in `pyproject.toml`, and `tests/test_blank_lines.py` checks blank lines. Don't repeat what they already catch. Check that they ran and weren't skipped.
- A colour outside `ui/theme/` is a finding (§7.1).

## Hot paths

`docs/ARCHITECTURE.md` §9 lists the known hot spots and what keeps each one cheap. A change that weakens one needs numbers from `docs/benchmark.py`. Nothing slow runs on the UI thread, and git never does.

Also often run: a refresh after each change the watcher sees, a row being painted in History and the diff, and each key typed in a filter.

## Known exceptions

- `tests/test_architecture.py` lists the allowed ones, each with its reason (`MODULE_STATE` and the others). They aren't findings, but a reason that's no longer true is.
- `tests/mypy_baseline.txt` holds the known mypy errors. It only shrinks.
- **Trust is asked once,** before a repository's first load (§4.1), so later changes to its config aren't asked about again. That's by design. A way for someone else to make such a change would be a finding.
- RZGit runs on Linux and Windows. On Windows a stopped git is killed, so it may leave a lock file (§4.1).
- Search Linear (the `linear` skill), closed issues included, before reporting something as new. RZG-109 to RZG-168 came from an earlier full review.
