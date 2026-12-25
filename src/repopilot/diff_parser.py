"""Unified-diff and GitHub patch parsing.

The parser is deliberately self-contained so the review pipeline can accept
diffs pasted by a user, returned by ``difflib``, or fetched from the GitHub
REST API without shelling out to git.
"""

from __future__ import annotations

import ast
import difflib
import re
from typing import Any

from .models import DiffHunk, DiffLine, FileDiff, PullRequestDiff, normalize_path

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def _clean_path(raw: str) -> str | None:
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            raw = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            raw = raw.strip('"')
        if not isinstance(raw, str):
            raw = str(raw)
    else:
        raw = raw.split("\t", 1)[0].strip()
    if raw == "/dev/null":
        return None
    raw = raw.replace("\\", "/")
    if raw.startswith(("a/", "b/")):
        raw = raw[2:]
    return raw or None


def _is_python(path: str | None) -> bool:
    return bool(path and path.lower().endswith(".py"))


def _new_file_state() -> dict[str, Any]:
    return {
        "old_path": None,
        "new_path": None,
        "status": "modified",
        "hunks": [],
        "meta_status": None,
    }


def _parse_git_header_paths(rest: str) -> tuple[str | None, str | None]:
    """Best-effort parsing of ``a/old b/new`` from a ``diff --git`` line."""

    rest = rest.strip()
    match = re.match(r'^("?a/.+?"?) ("?b/.+?"?)$', rest)
    if not match:
        return None, None
    # Prefer the last " b/" separator when paths contain spaces.
    old_raw, new_raw = match.group(1), match.group(2)
    return _clean_path(old_raw), _clean_path(new_raw)


def _finalize_file(state: dict[str, Any]) -> FileDiff:
    old_path = state["old_path"]
    new_path = state["new_path"]
    additions = sum(1 for h in state["hunks"] for line in h.lines if line.kind == "added")
    deletions = sum(1 for h in state["hunks"] for line in h.lines if line.kind == "deleted")
    status = state.get("meta_status") or state["status"]
    if old_path is None and new_path is not None:
        status = "added"
    elif new_path is None and old_path is not None:
        status = "deleted"
    elif old_path and new_path and old_path != new_path:
        status = "renamed"
    else:
        status = status if status in {"added", "modified", "deleted", "renamed"} else "modified"
    return FileDiff(
        old_path=old_path,
        new_path=new_path,
        status=status,
        is_python=_is_python(new_path or old_path),
        additions=additions,
        deletions=deletions,
        hunks=state["hunks"],
    )


def _parse_hunks_from_lines(lines: list[str], start: int) -> tuple[list[DiffHunk], int]:
    hunks: list[DiffHunk] = []
    i = start
    while i < len(lines):
        header = lines[i]
        if header.startswith("diff --git ") or (
            header.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")
        ):
            break
        match = _HUNK_RE.match(header)
        if not match:
            break
        old_start = int(match.group(1))
        old_count = int(match.group(2)) if match.group(2) is not None else 1
        new_start = int(match.group(3))
        new_count = int(match.group(4)) if match.group(4) is not None else 1
        section = match.group(5).strip()
        i += 1
        old_line, new_line = old_start, new_start
        old_seen = new_seen = 0
        hunk_lines: list[DiffLine] = []
        while i < len(lines) and (old_seen < old_count or new_seen < new_count):
            text = lines[i]
            if text.startswith("\\"):
                i += 1
                continue
            if text.startswith("+"):
                hunk_lines.append(DiffLine(kind="added", new_line=new_line, content=text[1:]))
                new_line += 1
                new_seen += 1
                i += 1
            elif text.startswith("-"):
                hunk_lines.append(DiffLine(kind="deleted", old_line=old_line, content=text[1:]))
                old_line += 1
                old_seen += 1
                i += 1
            elif text.startswith(" "):
                hunk_lines.append(
                    DiffLine(kind="context", old_line=old_line, new_line=new_line, content=text[1:])
                )
                old_line += 1
                new_line += 1
                old_seen += 1
                new_seen += 1
                i += 1
            elif text == "":
                # Some hand-edited diffs omit the leading space on blank context lines.
                hunk_lines.append(
                    DiffLine(kind="context", old_line=old_line, new_line=new_line, content="")
                )
                old_line += 1
                new_line += 1
                old_seen += 1
                new_seen += 1
                i += 1
            else:
                break
        while i < len(lines) and lines[i].startswith("\\"):
            i += 1
        hunks.append(
            DiffHunk(
                old_start=old_start,
                old_lines=old_count,
                new_start=new_start,
                new_lines=new_count,
                section=section,
                lines=hunk_lines,
            )
        )
    return hunks, i


def parse_unified_diff(text: str) -> PullRequestDiff:
    """Parse a multi-file unified diff into structured file diffs and hunks."""

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    files: list[FileDiff] = []
    current: dict[str, Any] | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            if current is not None:
                files.append(_finalize_file(current))
            current = _new_file_state()
            old_path, new_path = _parse_git_header_paths(line[len("diff --git ") :])
            current["old_path"], current["new_path"] = old_path, new_path
            i += 1
            # Consume extended git headers up to the first ---/+++/@@ marker.
            while i < len(lines) and not (
                lines[i].startswith("--- ")
                or lines[i].startswith("@@")
                or lines[i].startswith("diff --git ")
            ):
                meta = lines[i]
                if meta.startswith("new file mode"):
                    current["meta_status"] = "added"
                    current["old_path"] = None
                elif meta.startswith("deleted file mode"):
                    current["meta_status"] = "deleted"
                    current["new_path"] = None
                elif meta.startswith("rename from "):
                    current["old_path"] = _clean_path(meta[len("rename from ") :])
                    current["meta_status"] = "renamed"
                elif meta.startswith("rename to "):
                    current["new_path"] = _clean_path(meta[len("rename to ") :])
                    current["meta_status"] = "renamed"
                i += 1
            continue
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            if current is None:
                current = _new_file_state()
            old_path = _clean_path(line[4:])
            new_path = _clean_path(lines[i + 1][4:])
            current["old_path"], current["new_path"] = old_path, new_path
            if old_path is None and new_path is not None:
                current["status"] = "added"
            elif new_path is None and old_path is not None:
                current["status"] = "deleted"
            elif old_path and new_path and old_path != new_path:
                current["status"] = "renamed"
            else:
                current["status"] = "modified"
            i += 2
            continue
        if line.startswith("@@"):
            if current is None:
                current = _new_file_state()
            hunks, i = _parse_hunks_from_lines(lines, i)
            if not hunks:
                i += 1
            current["hunks"].extend(hunks)
            continue
        i += 1
    if current is not None:
        files.append(_finalize_file(current))
    # Drop empty placeholder entries (e.g. "diff --git" followed by nothing useful).
    files = [f for f in files if f.old_path or f.new_path]
    return PullRequestDiff(files=files)


def diff_from_patch(
    filename: str,
    status: str,
    patch: str | None,
    *,
    previous_filename: str | None = None,
    additions: int | None = None,
    deletions: int | None = None,
) -> FileDiff:
    """Build a FileDiff from a GitHub ``/pulls/{n}/files`` entry."""

    normalized_status = {
        "added": "added",
        "removed": "deleted",
        "deleted": "deleted",
        "renamed": "renamed",
        "modified": "modified",
        "changed": "modified",
        "copied": "added",
    }.get(status, "modified")
    new_path: str | None = normalize_path(filename)
    old_path: str | None = new_path
    if normalized_status == "added":
        old_path = None
    elif normalized_status == "deleted":
        old_path = new_path
        new_path = None
    elif normalized_status == "renamed":
        old_path = normalize_path(previous_filename or filename)

    hunks: list[DiffHunk] = []
    if patch:
        patch_lines = patch.replace("\r\n", "\n").split("\n")
        hunks, _ = _parse_hunks_from_lines(patch_lines, 0)
    computed_additions = sum(1 for h in hunks for line in h.lines if line.kind == "added")
    computed_deletions = sum(1 for h in hunks for line in h.lines if line.kind == "deleted")
    return FileDiff(
        old_path=old_path,
        new_path=new_path,
        status=normalized_status,  # type: ignore[arg-type]
        is_python=_is_python(new_path or old_path),
        additions=additions if additions is not None else computed_additions,
        deletions=deletions if deletions is not None else computed_deletions,
        hunks=hunks,
    )


def build_unified_diff(base_files: dict[str, str], head_files: dict[str, str], context: int = 3) -> str:
    """Create a unified diff from two file snapshots (used by demo/benchmark)."""

    chunks: list[str] = []
    for path in sorted(set(base_files) | set(head_files)):
        before = base_files.get(path)
        after = head_files.get(path)
        if before == after:
            continue
        before_lines = (before or "").splitlines(keepends=True)
        after_lines = (after or "").splitlines(keepends=True)
        diff = list(
            difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=f"a/{path}" if before is not None else "/dev/null",
                tofile=f"b/{path}" if after is not None else "/dev/null",
                n=context,
            )
        )
        if not diff:
            continue
        # splitlines(keepends=True) can leave a missing final newline marker absent;
        # unified_diff still emits correct hunk counts for text without it.
        chunks.append(f"diff --git a/{path} b/{path}\n")
        chunks.extend(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
    return "".join(chunks)
