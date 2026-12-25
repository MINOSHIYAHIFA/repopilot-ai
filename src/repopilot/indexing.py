"""Python AST chunking for repository indexing."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable, Mapping

from .models import CodeChunk, stable_id

MAX_CHUNK_CHARS = 12_000

_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    ".tox",
    ".nox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".eggs",
    "site-packages",
}


def is_python_path(path: str) -> bool:
    return path.lower().endswith(".py")


def iter_python_files(
    files: Mapping[str, str],
    *,
    max_files: int = 1500,
    max_file_bytes: int = 512_000,
) -> dict[str, str]:
    """Filter a file snapshot down to indexable Python source files."""

    selected: dict[str, str] = {}
    for raw_path in sorted(files):
        path = raw_path.replace("\\", "/").lstrip("/")
        if not is_python_path(path):
            continue
        parts = Path(path).parts
        if any(part in _SKIP_DIRS or part.endswith(".egg-info") for part in parts[:-1]):
            continue
        content = files[raw_path]
        if not isinstance(content, str):
            continue
        if len(content.encode("utf-8", errors="ignore")) > max_file_bytes:
            continue
        if "\x00" in content:
            continue
        selected[path] = content
        if len(selected) >= max_files:
            break
    return selected


def _segment(lines: list[str], start_line: int, end_line: int) -> str:
    start = max(start_line - 1, 0)
    end = min(end_line, len(lines))
    source = "\n".join(lines[start:end])
    if len(source) > MAX_CHUNK_CHARS:
        source = source[:MAX_CHUNK_CHARS] + "\n# ... chunk truncated ..."
    return source


def _decorator_start(node: ast.AST, default: int) -> int:
    decorators = getattr(node, "decorator_list", []) or []
    starts = [getattr(d, "lineno", default) for d in decorators]
    return min([default, *starts])


def _node_span(node: ast.AST, lines: list[str]) -> tuple[int, int]:
    start = _decorator_start(node, getattr(node, "lineno", 1))
    end = getattr(node, "end_lineno", None) or getattr(node, "lineno", 1)
    return start, min(end, max(len(lines), 1))


def _make_chunk(
    *,
    file_path: str,
    name: str,
    qualname: str,
    chunk_type: str,
    start_line: int,
    end_line: int,
    source: str,
    docstring: str = "",
) -> CodeChunk:
    return CodeChunk(
        id=stable_id(file_path, qualname, start_line, end_line, len(source)),
        file_path=file_path,
        name=name,
        qualname=qualname,
        chunk_type=chunk_type,  # type: ignore[arg-type]
        start_line=start_line,
        end_line=end_line,
        source=source,
        docstring=docstring,
    )


def _function_chunk(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    file_path: str,
    lines: list[str],
    qualname: str,
    chunk_type: str,
) -> CodeChunk:
    start, end = _node_span(node, lines)
    return _make_chunk(
        file_path=file_path,
        name=node.name,
        qualname=qualname,
        chunk_type=chunk_type,
        start_line=start,
        end_line=end,
        source=_segment(lines, start, end),
        docstring=ast.get_docstring(node, clean=True) or "",
    )


def _class_chunk(
    node: ast.ClassDef,
    *,
    file_path: str,
    lines: list[str],
    qualname: str,
) -> CodeChunk:
    start, end = _node_span(node, lines)
    return _make_chunk(
        file_path=file_path,
        name=node.name,
        qualname=qualname,
        chunk_type="class",
        start_line=start,
        end_line=end,
        source=_segment(lines, start, end),
        docstring=ast.get_docstring(node, clean=True) or "",
    )


def _walk_class(
    node: ast.ClassDef,
    *,
    file_path: str,
    lines: list[str],
    prefix: str,
    chunks: list[CodeChunk],
) -> None:
    qualname = f"{prefix}.{node.name}" if prefix else node.name
    chunks.append(_class_chunk(node, file_path=file_path, lines=lines, qualname=qualname))
    for child in node.body:
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            chunks.append(
                _function_chunk(
                    child,
                    file_path=file_path,
                    lines=lines,
                    qualname=f"{qualname}.{child.name}",
                    chunk_type="method",
                )
            )
        elif isinstance(child, ast.ClassDef):
            _walk_class(child, file_path=file_path, lines=lines, prefix=qualname, chunks=chunks)


def _module_chunk(file_path: str, tree: ast.Module, lines: list[str]) -> CodeChunk | None:
    statements = [
        node
        for node in tree.body
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    if not statements:
        return None
    pieces: list[str] = []
    for node in statements:
        start, end = _node_span(node, lines)
        pieces.append(_segment(lines, start, end))
    source = "\n".join(pieces)
    if len(source) > MAX_CHUNK_CHARS:
        source = source[:MAX_CHUNK_CHARS] + "\n# ... chunk truncated ..."
    start = _decorator_start(statements[0], getattr(statements[0], "lineno", 1))
    end = getattr(statements[-1], "end_lineno", None) or getattr(statements[-1], "lineno", start)
    stem = Path(file_path).stem
    return _make_chunk(
        file_path=file_path,
        name=stem,
        qualname="<module>",
        chunk_type="module",
        start_line=start,
        end_line=min(end, max(len(lines), 1)),
        source=source,
        docstring=ast.get_docstring(tree, clean=True) or "",
    )


def chunk_python_source(file_path: str, source: str) -> list[CodeChunk]:
    """Split one Python file into class, method, function and module chunks.

    Syntax-error files produce no chunks; the caller records them as skipped.
    """

    try:
        tree = ast.parse(source, filename=file_path)
    except (SyntaxError, ValueError):
        return []
    lines = source.splitlines()
    chunks: list[CodeChunk] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            chunks.append(
                _function_chunk(
                    node,
                    file_path=file_path,
                    lines=lines,
                    qualname=node.name,
                    chunk_type="function",
                )
            )
        elif isinstance(node, ast.ClassDef):
            _walk_class(node, file_path=file_path, lines=lines, prefix="", chunks=chunks)
    module_chunk = _module_chunk(file_path, tree, lines)
    if module_chunk is not None:
        chunks.append(module_chunk)
    return chunks


def chunk_repository(files: Mapping[str, str]) -> tuple[list[CodeChunk], dict[str, Any]]:
    """Chunk every Python file in a snapshot and return index statistics."""

    chunks: list[CodeChunk] = []
    skipped: list[dict[str, str]] = []
    for path, content in sorted(iter_python_files(files).items()):
        file_chunks = chunk_python_source(path, content)
        if not file_chunks:
            skipped.append({"file_path": path, "reason": "syntax_error_or_empty"})
        chunks.extend(file_chunks)
    stats = {
        "files_indexed": len({c.file_path for c in chunks}),
        "chunks": len(chunks),
        "skipped": skipped,
    }
    return chunks, stats


def build_chunk_text(chunk: CodeChunk) -> str:
    """Render a chunk for embedding; includes path and symbol tokens."""

    header = f"file {chunk.file_path}\n{chunk.chunk_type} {chunk.qualname}"
    if chunk.docstring:
        header += f"\n{docstring_text(chunk.docstring)}"
    return f"{header}\n{chunk.source}"


def docstring_text(docstring: str) -> str:
    return docstring.strip()


def changed_chunk_ids(chunks: Iterable[CodeChunk], diff_files: list[Any]) -> set[str]:
    """Return chunk IDs whose spans overlap a hunk in the pull request diff."""

    ranges_by_file: dict[str, list[tuple[int, int]]] = {}
    for file_diff in diff_files:
        path = getattr(file_diff, "new_path", None)
        if not path:
            continue
        ranges_by_file.setdefault(path, []).extend(file_diff.hunk_new_ranges())
    excluded: set[str] = set()
    for chunk in chunks:
        for start, end in ranges_by_file.get(chunk.file_path, []):
            if chunk.start_line <= end and chunk.end_line >= start:
                excluded.add(chunk.id)
                break
    return excluded
