"""``git diff`` output for one file, parsed into a ``FileDiff`` (spec §4.1).

Hunks are read by their line counts, so a removed line that starts with "--"
can't be taken for a header; a path in a header may be C-quoted (``_unquote``).
"""

from __future__ import annotations

import dataclasses
import re

from rzgit.git.git_models import DiffLine, FileDiff, Hunk, LineKind

_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_diff(
    raw: bytes, path: str, *, max_bytes: int | None = None, max_lines: int | None = None
) -> FileDiff:
    """Parse ``git diff`` output for one file (several file sections are merged).

    Hunks are read by their line counts, so a removed line that starts with
    "--" can't be taken for a header. Text is UTF-8; bytes that aren't are
    replaced.
    """
    line_count = raw.count(b"\n")

    if (max_bytes is not None and len(raw) > max_bytes) or (
        max_lines is not None and line_count > max_lines
    ):
        return FileDiff(path, too_large=True, line_count=line_count)

    hunks: list[Hunk] = []
    old_path: str | None = None
    new_mode: str | None = None
    deleted_mode: str | None = None
    binary = False
    lines: list[DiffLine] = []
    header = ""
    old_start = new_start = old_no = new_no = old_left = new_left = 0

    def end_hunk() -> None:
        if header:
            hunks.append(Hunk(header, old_start, new_start, tuple(lines)))

    for line in raw.decode("utf-8", "replace").split("\n"):
        if old_left > 0 or new_left > 0:  # inside a hunk
            kind = line[:1]

            if kind == "+":
                lines.append(DiffLine(LineKind.ADDED, None, new_no, line[1:]))
                new_no, new_left = new_no + 1, new_left - 1
                continue

            if kind == "-":
                lines.append(DiffLine(LineKind.REMOVED, old_no, None, line[1:]))
                old_no, old_left = old_no + 1, old_left - 1
                continue

            if kind == " " or line == "":  # some tools strip the space of a blank line
                lines.append(DiffLine(LineKind.CONTEXT, old_no, new_no, line[1:]))
                old_no, new_no = old_no + 1, new_no + 1
                old_left, new_left = old_left - 1, new_left - 1
                continue

        if line.startswith("\\"):  # "\ No newline at end of file"
            if lines:
                last = lines[-1]
                lines[-1] = dataclasses.replace(last, no_newline=True)

            continue

        if m := _HUNK_HEADER.match(line):
            end_hunk()
            lines = []
            header = line
            old_start, new_start = int(m[1]), int(m[3])
            old_left = int(m[2]) if m[2] is not None else 1
            new_left = int(m[4]) if m[4] is not None else 1
            old_no, new_no = old_start, new_start
            continue

        if line.startswith("diff "):  # another file section: close this one's hunk
            end_hunk()
            header, lines = "", []
        elif line.startswith(("rename from ", "copy from ")):
            old_path = _unquote(line.split(" ", 2)[2])
        elif line.startswith("new file mode "):
            new_mode = line[len("new file mode "):]
        elif line.startswith("deleted file mode "):
            deleted_mode = line[len("deleted file mode "):]
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            binary = True

    end_hunk()
    return FileDiff(path, tuple(hunks), old_path, binary, line_count=line_count,
                    new_mode=new_mode, deleted_mode=deleted_mode)


def _unquote(name: str) -> str:
    """A path as git prints it in headers: C-quoted if it has unusual characters."""
    if not (len(name) >= 2 and name[0] == name[-1] == '"'):
        return name

    raw = name[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
    return raw.encode("latin-1", "replace").decode("utf-8", "replace")
