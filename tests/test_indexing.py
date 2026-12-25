from __future__ import annotations

from repopilot.diff_parser import parse_unified_diff
from repopilot.indexing import (
    build_chunk_text,
    changed_chunk_ids,
    chunk_python_source,
    chunk_repository,
    is_python_path,
    iter_python_files,
)

SOURCE = '''"""Module docstring."""

CONSTANT = 42


def top_level(value, default=0):
    """Add a value."""
    return value + default


class Widget:
    """A widget."""

    def __init__(self, name):
        self.name = name

    def label(self):
        return f"widget:{self.name}"

    class Nested:
        def ping(self):
            return "pong"
'''


def test_chunk_python_source_extracts_functions_classes_and_methods():
    chunks = chunk_python_source("pkg/widgets.py", SOURCE)
    by_qual = {chunk.qualname: chunk for chunk in chunks}
    assert set(by_qual) == {"top_level", "Widget", "Widget.__init__", "Widget.label", "Widget.Nested", "Widget.Nested.ping", "<module>"}

    top = by_qual["top_level"]
    assert top.chunk_type == "function"
    assert top.name == "top_level"
    assert top.start_line == 6 and top.end_line == 8
    assert top.docstring == "Add a value."
    assert "return value + default" in top.source

    assert by_qual["Widget"].chunk_type == "class"
    assert by_qual["Widget.__init__"].chunk_type == "method"
    assert by_qual["Widget.label"].qualname == "Widget.label"
    assert by_qual["Widget.Nested.ping"].chunk_type == "method"
    assert by_qual["Widget.Nested.ping"].source.strip() == 'def ping(self):\n            return "pong"'

    module = by_qual["<module>"]
    assert module.chunk_type == "module"
    assert "CONSTANT = 42" in module.source
    assert module.docstring == "Module docstring."
    # Module-level statements exclude defs and classes.
    assert "class Widget" not in module.source
    assert "def top_level" not in module.source
    assert module.start_line == 1

    # Every chunk carries a stable, unique id.
    assert len({c.id for c in chunks}) == len(chunks)


def test_chunk_python_source_handles_syntax_errors_and_empty_files():
    assert chunk_python_source("broken.py", "def broken(:\n    pass\n") == []
    assert chunk_python_source("empty.py", "") == []
    # A file containing only comments has no statements to index.
    assert chunk_python_source("comments.py", "# only a comment\n") == []


def test_chunk_python_source_includes_decorators_in_span():
    source = "import functools\n\n@functools.cache\ndef cached(x):\n    return x\n"
    chunks = chunk_python_source("cache.py", source)
    func = next(c for c in chunks if c.qualname == "cached")
    assert func.start_line == 3
    assert func.end_line == 5
    assert "@functools.cache" in func.source


def test_iter_python_files_filters_paths_and_binaries(tmp_path):
    files = {
        "pkg/app.py": "x = 1\n",
        "pkg/README.md": "# docs\n",
        ".venv/lib/site.py": "x = 1\n",
        "node_modules/pkg/index.py": "x = 1\n",
        "pkg/__pycache__/app.cpython.py": "x = 1\n",
        "build/generated.py": "x = 1\n",
        "pkg/pkg.egg-info/helper.py": "x = 1\n",
        "pkg/binary.py": "x = 1\x00\n",
        "pkg/big.py": "x = 1\n" * 200,
        "win\\path.py": "x = 1\n",
    }
    selected = iter_python_files(files, max_file_bytes=200)
    assert set(selected) == {"pkg/app.py", "win/path.py"}
    assert is_python_path("A/B.PY") is True
    assert is_python_path("A/B.pyi") is False
    assert iter_python_files(files, max_files=1) == {"pkg/app.py": "x = 1\n"}


def test_chunk_repository_collects_stats_and_skips_broken_files():
    files = {"a.py": "def ok():\n    return 1\n", "broken.py": "def bad(:\n", "notes.txt": "hi"}
    chunks, stats = chunk_repository(files)
    assert [c.qualname for c in chunks] == ["ok"]
    assert stats["files_indexed"] == 1
    assert stats["chunks"] == 1
    assert stats["skipped"] == [{"file_path": "broken.py", "reason": "syntax_error_or_empty"}]


def test_build_chunk_text_contains_location_and_docstring():
    chunk = chunk_python_source("pkg/a.py", 'def fetch(url):\n    """Download a URL."""\n    return url\n')[0]
    text = build_chunk_text(chunk)
    assert text.startswith("file pkg/a.py\nfunction fetch\nDownload a URL.\n")
    assert "def fetch(url):" in text


def test_changed_chunk_ids_marks_overlapping_spans_only():
    source_a = "def first():\n    return 1\n\n\ndef second():\n    return 2\n"
    chunks = chunk_python_source("pkg/a.py", source_a)
    diff = parse_unified_diff(
        "diff --git a/pkg/a.py b/pkg/a.py\n--- a/pkg/a.py\n+++ b/pkg/a.py\n@@ -5,2 +5,2 @@\n def second():\n-    return 2\n+    return 3\n"
    )
    changed = changed_chunk_ids(chunks, diff.files)
    names = {c.qualname for c in chunks if c.id in changed}
    assert names == {"second"}
    # Chunks from other files are unaffected by hunks on pkg/a.py.
    other = chunk_python_source("pkg/b.py", source_a)
    assert changed_chunk_ids(other, diff.files) == set()
