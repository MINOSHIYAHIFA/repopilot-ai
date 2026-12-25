from __future__ import annotations

from repopilot.diff_parser import build_unified_diff, parse_unified_diff
from repopilot.static_analysis import StaticAnalyzer, finding_to_comment_dict

BASE = {
    "app/security.py": '''"""Security helpers."""


def existing():
    password = "unchanged-secret-value"
    return password
''',
    "app/legacy.py": "def legacy():\n    return eval('1 + 1')\n",
}

HEAD = {
    "app/security.py": '''"""Security helpers."""

import pickle
import subprocess

API_TOKEN = "sk_live_9f8e7d6c5b4a3210"


def existing():
    password = "unchanged-secret-value"
    return password


def load(blob):
    return pickle.loads(blob)


def run(cmd):
    subprocess.run(cmd, shell=True, check=True)
''',
    "app/legacy.py": "def legacy():\n    return eval('1 + 1')\n\n\ndef new_eval(text):\n    return eval(text)\n",
    "app/bugs.py": '''def normalize(tags, defaults=[]):
    try:
        return [tag.strip() for tag in (tags or defaults)]
    except:
        return defaults


def uses_missing():
    return helper_that_does_not_exist()
''',
}


def test_static_analyzer_reports_tools_and_added_line_findings_only():
    diff = parse_unified_diff(build_unified_diff(BASE, HEAD))
    result = StaticAnalyzer().analyze(HEAD, diff)
    assert result.errors == []
    assert set(result.tools) == {"ruff", "bandit"}
    rules = {finding.rule_id for finding in result.findings}
    assert {"B105", "B301", "B602", "B006", "E722", "F821"} <= rules

    by_rule = {finding.rule_id: finding for finding in result.findings}
    token = by_rule["B105"]
    assert token.tool == "bandit"
    assert token.file_path == "app/security.py"
    assert token.line == 6
    assert token.category == "security" and token.severity == "high"
    assert token.confidence >= 0.82
    # Secrets are redacted before leaving the analyzer.
    assert "sk_live_9f8e7d6c5b4a3210" not in token.message
    assert "[REDACTED]" in token.message
    # Bandit also scans unchanged lines, but the analyzer drops findings that
    # are not anchored to added lines, so only the new token is reported.
    token_findings = [f for f in result.findings if f.rule_id == "B105"]
    assert len(token_findings) == 1
    assert "unchanged-secret-value" not in token_findings[0].message

    # The pre-existing eval() in app/legacy.py is not reported; the new one is.
    eval_findings = [f for f in result.findings if f.rule_id == "B307"]
    assert eval_findings == [eval_findings[0]]
    assert all(f.line == 6 and f.file_path == "app/legacy.py" for f in eval_findings)

    assert by_rule["B301"].file_path == "app/security.py" and by_rule["B301"].line == 15
    assert by_rule["B602"].file_path == "app/security.py" and by_rule["B602"].line == 19
    assert by_rule["B006"].file_path == "app/bugs.py" and by_rule["B006"].line == 1
    assert by_rule["B006"].category == "bug" and by_rule["B006"].severity == "medium"
    assert by_rule["E722"].line == 4
    assert by_rule["F821"].line == 9
    assert result.duration_ms >= 0


def test_static_analyzer_skips_non_python_deleted_and_missing_files():
    base = {"gone.py": "def old():\n    eval('1')\n", "README.md": "old\n"}
    head = {"README.md": "new\n"}
    diff = parse_unified_diff(build_unified_diff(base, head))
    result = StaticAnalyzer().analyze(head, diff)
    assert result.findings == []
    assert result.tools == []
    assert result.errors == []

    # A Python diff whose file is missing from the snapshot is reported as an error.
    diff = parse_unified_diff(
        "diff --git a/missing.py b/missing.py\n--- a/missing.py\n+++ b/missing.py\n@@ -1 +1,2 @@\n x = 1\n+y = eval('2')\n"
    )
    missing = StaticAnalyzer().analyze({}, diff)
    assert missing.findings == []
    assert any("missing.py" in error for error in missing.errors)


def test_static_analyzer_respects_allowed_lines_override():
    diff = parse_unified_diff(build_unified_diff(BASE, HEAD))
    # Restrict analysis to a single line, which should only yield the B105 finding.
    result = StaticAnalyzer().analyze(HEAD, diff, allowed_lines={"app/security.py": {6}})
    assert {f.rule_id for f in result.findings} == {"B105"}


def test_static_finding_to_comment_dict_shape():
    diff = parse_unified_diff(build_unified_diff(BASE, HEAD))
    result = StaticAnalyzer().analyze(HEAD, diff)
    finding = next(f for f in result.findings if f.rule_id == "B006")
    raw = finding_to_comment_dict(finding)
    assert raw["file_path"] == "app/bugs.py"
    assert raw["line"] == 1
    assert raw["category"] == "bug"
    assert raw["severity"] == "medium"
    assert raw["title"].startswith("B006: ")
    assert raw["evidence"] == [finding.evidence]
    assert raw["suggestion"]
