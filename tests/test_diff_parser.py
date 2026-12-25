from __future__ import annotations

import pytest

from repopilot.diff_parser import build_unified_diff, diff_from_patch, parse_unified_diff

MODIFIED_DIFF = """\
diff --git a/app/service.py b/app/service.py
index 1111111..2222222 100644
--- a/app/service.py
+++ b/app/service.py
@@ -1,4 +1,6 @@
 def greet(name):
-    return "hi " + name
+    greeting = f"hi {name}"
+    return greeting
 
 
 def helper():
@@ -10,2 +12,3 @@ def helper():
     value = 1
+    value += 1
     return value
"""


def test_parse_modified_diff_line_numbers_and_counts():
    diff = parse_unified_diff(MODIFIED_DIFF)
    assert len(diff.files) == 1
    file_diff = diff.files[0]
    assert file_diff.old_path == "app/service.py"
    assert file_diff.new_path == "app/service.py"
    assert file_diff.status == "modified"
    assert file_diff.is_python is True
    assert file_diff.additions == 3
    assert file_diff.deletions == 1
    assert len(file_diff.hunks) == 2
    assert file_diff.added_line_numbers() == {2, 3, 13}
    # Context lines on the new side include added + unchanged lines in hunks.
    assert file_diff.new_side_lines() == {1, 2, 3, 4, 5, 6, 12, 13, 14}
    assert diff.python_files == [file_diff]
    assert diff.total_additions == 3
    assert diff.total_deletions == 1
    assert diff.find_file("app/service.py") is file_diff
    assert diff.find_file("app/other.py") is None


def test_parse_diff_handles_crlf_and_blank_context_lines():
    text = MODIFIED_DIFF.replace("\n", "\r\n")
    diff = parse_unified_diff(text)
    assert len(diff.files) == 1
    assert diff.files[0].additions == 3


def test_parse_added_deleted_and_renamed_files():
    text = """\
diff --git a/new_module.py b/new_module.py
new file mode 100644
index 0000000..1234567
--- /dev/null
+++ b/new_module.py
@@ -0,0 +1,2 @@
+def fresh():
+    return 1
diff --git a/old_module.py b/old_module.py
deleted file mode 100644
index 1234567..0000000
--- a/old_module.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def stale():
-    return 2
diff --git a/pkg/old_name.py b/pkg/new_name.py
similarity index 100%
rename from pkg/old_name.py
rename to pkg/new_name.py
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
 hello
+world
"""
    diff = parse_unified_diff(text)
    by_path = {f.new_path or f.old_path: f for f in diff.files}
    assert by_path["new_module.py"].status == "added"
    assert by_path["new_module.py"].old_path is None
    assert by_path["new_module.py"].added_line_numbers() == {1, 2}
    assert by_path["old_module.py"].status == "deleted"
    assert by_path["old_module.py"].new_path is None
    assert by_path["pkg/new_name.py"].status == "renamed"
    assert by_path["pkg/new_name.py"].old_path == "pkg/old_name.py"
    assert by_path["README.md"].is_python is False
    # Only active, Python files are reviewable.
    assert [f.path for f in diff.python_files] == ["new_module.py", "pkg/new_name.py"]
    assert [f.path for f in diff.active_files()] == ["new_module.py", "pkg/new_name.py", "README.md"]
    assert diff.total_additions == 2 + 0 + 0 + 1
    assert diff.total_deletions == 2


def test_hand_written_diff_without_git_header():
    text = """\
--- a/tool.py
+++ b/tool.py
@@ -1,2 +1,2 @@
-x = 1
+x = 2
 y = 3
"""
    diff = parse_unified_diff(text)
    assert len(diff.files) == 1
    assert diff.files[0].new_path == "tool.py"
    assert diff.files[0].added_lines()[0].content == "x = 2"
    assert diff.files[0].added_lines()[0].new_line == 1


def test_build_unified_diff_round_trip():
    base = {"pkg/a.py": "def f():\n    return 1\n", "pkg/gone.py": "x = 1\n"}
    head = {"pkg/a.py": "def f():\n    value = 1\n    return value\n", "pkg/added.py": "TOKEN = 'abc'\n"}
    text = build_unified_diff(base, head)
    assert "diff --git a/pkg/a.py b/pkg/a.py" in text
    diff = parse_unified_diff(text)
    by_path = {f.path: f for f in diff.files}
    assert by_path["pkg/a.py"].status == "modified"
    assert by_path["pkg/added.py"].status == "added"
    assert by_path["pkg/gone.py"].status == "deleted"
    assert "    value = 1" in [line.content for line in by_path["pkg/a.py"].added_lines()]
    # Identical snapshots produce an empty diff.
    assert build_unified_diff(base, base) == ""
    assert parse_unified_diff("").files == []


def test_diff_from_patch_states():
    patch = "@@ -1,2 +1,3 @@\n def f():\n-    return 1\n+    x = 1\n+    return x\n"
    assert diff_from_patch("pkg/new.py", "added", patch).status == "added"
    assert diff_from_patch("pkg/new.py", "added", patch).old_path is None

    renamed = diff_from_patch("pkg/new.py", "renamed", patch, previous_filename="pkg/old.py", additions=9, deletions=4)
    assert renamed.status == "renamed"
    assert renamed.old_path == "pkg/old.py"
    assert renamed.new_path == "pkg/new.py"
    assert renamed.additions == 9 and renamed.deletions == 4
    assert renamed.added_line_numbers() == {2, 3}

    removed = diff_from_patch("pkg/old.py", "removed", "@@ -1 +0,0 @@\n-x = 1\n")
    assert removed.status == "deleted"
    assert removed.new_path is None
    assert removed.is_python is True

    no_patch = diff_from_patch("pkg/empty.py", "modified", None)
    assert no_patch.hunks == []
    assert no_patch.is_python is True
    assert diff_from_patch("docs/readme.md", "modified", None).is_python is False
    # Passing a Windows-style path normalizes separators.
    assert diff_from_patch("pkg\\win.py", "modified", None).new_path == "pkg/win.py"


def test_deleted_hunk_marks_only_deletions():
    diff = parse_unified_diff(
        "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,1 @@\n-a = 1\n b = 2\n"
    )
    file_diff = diff.files[0]
    assert file_diff.added_line_numbers() == set()
    assert file_diff.new_side_lines() == {1}
    assert [(line.kind, line.old_line, line.new_line) for line in file_diff.hunks[0].lines] == [
        ("deleted", 1, None),
        ("context", 2, 1),
    ]


@pytest.mark.parametrize("raw", ["", "   ", "not a diff at all\n"])
def test_non_diff_input_is_empty(raw):
    assert parse_unified_diff(raw).files == []
