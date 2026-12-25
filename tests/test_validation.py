from __future__ import annotations

from repopilot.diff_parser import parse_unified_diff
from repopilot.models import StaticFinding
from repopilot.validation import (
    comments_to_markdown,
    parse_llm_comments,
    validate_comments,
)

DIFF = parse_unified_diff(
    """\
diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,3 +1,5 @@
 def run(items):
     total = sum(items)
+    result = eval("total")
+    return result
     # end
"""
)
# Added lines are app.py:3 and app.py:4. Context lines (new side) are 1, 2, 5.


def _comment(**overrides):
    base = {
        "file_path": "app.py",
        "line": 3,
        "severity": "high",
        "category": "security",
        "title": "Avoid eval on dynamic input",
        "body": "eval executes arbitrary Python expressions.",
        "suggestion": "Use ast.literal_eval instead.",
        "evidence": ["app.py:3 calls eval()"],
        "confidence": 0.9,
    }
    base.update(overrides)
    return base


def test_parse_llm_comments_normalizes_and_rejects_per_item():
    comments, drops, total = parse_llm_comments(
        [
            _comment(severity="Major", category="vulnerability", file_path="./app.py"),
            _comment(line=0),  # schema invalid: line >= 1
            "not an object",
            _comment(severity="catastrophic"),  # severity literal invalid
            _comment(title="x"),  # title too short
        ]
    )
    assert total == 5
    assert len(comments) == 1
    assert comments[0].severity == "high"
    assert comments[0].category == "security"
    assert comments[0].file_path == "app.py"
    assert comments[0].source == "llm"
    assert len(drops) == 4
    assert all(drop.reason == "invalid_schema" for drop in drops)
    assert any("line" in drop.detail for drop in drops)


def test_parse_llm_comments_handles_non_list_inputs():
    single, drops, total = parse_llm_comments(_comment(category="logic"))
    assert total == 1 and drops == []
    assert single[0].category == "bug"
    none, drops, total = parse_llm_comments(None)
    assert (none, drops, total) == ([], [], 0)
    bad, drops, total = parse_llm_comments("oops")
    assert bad == [] and total == 1 and drops[0].reason == "invalid_schema"


def test_validate_comments_scope_evidence_and_anchors():
    raw = [
        _comment(line=3),  # valid added line
        _comment(line=2, title="Comment on a context line"),  # valid LLM anchor on context line
        _comment(file_path="other.py"),  # file not in the diff
        _comment(line=99),  # line outside hunks
        _comment(line=4, evidence=[]),  # missing evidence
        _comment(line=4, evidence=["   ", ""]),  # whitespace evidence only
        {"bad": "shape"},
    ]
    comments, report = validate_comments(raw, DIFF)
    kept = {(c.line, c.title): c for c in comments}
    assert set(kept) == {(3, "Avoid eval on dynamic input"), (2, "Comment on a context line")}
    assert report.total_generated == 7
    assert report.schema_valid == 6
    assert report.dropped_invalid == 1
    assert report.dropped_out_of_scope == 2  # other.py and line 99
    assert report.dropped_no_evidence == 2
    assert report.retained == 2


def test_validate_comments_requires_evidence_and_reports_counts():
    raw = [_comment(line=3, evidence=[]), _comment(line=4, evidence=["   ", ""])]
    comments, report = validate_comments(raw, DIFF)
    assert comments == []
    assert report.dropped_no_evidence == 2
    assert report.dropped_out_of_scope == 0
    assert report.retained == 0
    assert [drop.reason for drop in report.drops] == ["no_evidence", "no_evidence"]


def test_static_findings_must_be_on_added_lines():
    findings = [
        StaticFinding(
            tool="ruff",
            rule_id="E722",
            message="Do not use bare except",
            file_path="app.py",
            line=3,
            severity="medium",
            category="bug",
            confidence=0.9,
        ),
        StaticFinding(
            tool="ruff",
            rule_id="F841",
            message="Local variable assigned but never used",
            file_path="app.py",
            line=2,  # context line, not added
            severity="low",
            category="maintainability",
            confidence=0.8,
        ),
    ]
    comments, report = validate_comments([], DIFF, static_findings=findings)
    assert len(comments) == 1
    assert comments[0].source == "static"
    assert comments[0].rule_id == "E722"
    assert comments[0].category == "bug"
    assert report.dropped_out_of_scope == 1
    assert report.retained == 1
    assert report.total_generated == 2


def test_duplicate_llm_comments_are_merged_and_severity_is_escalated():
    raw = [
        _comment(line=3, severity="medium", evidence=["first evidence"]),
        _comment(line=3, severity="critical", evidence=["second evidence", "first evidence"], suggestion=""),
        _comment(line=3, title="Different issue title", evidence=["third"]),
    ]
    comments, report = validate_comments(raw, DIFF)
    assert len(comments) == 2
    first = next(c for c in comments if c.title == "Avoid eval on dynamic input")
    assert first.severity == "critical"
    assert first.evidence == ["first evidence", "second evidence"]
    assert first.suggestion == "Use ast.literal_eval instead."
    assert report.dropped_duplicate == 1
    assert report.merged_evidence == 1
    # Same line + category but different title is a separate finding.
    assert any(c.title == "Different issue title" for c in comments)


def test_static_finding_wins_over_duplicate_llm_comment():
    finding = StaticFinding(
        tool="bandit",
        rule_id="B307",
        message="Use of possibly insecure function - consider using safer ast.literal_eval.",
        file_path="app.py",
        line=3,
        severity="high",
        category="security",
        confidence=0.92,
    )
    raw = [_comment(line=3, evidence=["llm saw eval at app.py:3"])]
    comments, report = validate_comments(raw, DIFF, static_findings=[finding])
    assert len(comments) == 1
    kept = comments[0]
    assert kept.source == "static"
    assert kept.rule_id == "B307"
    assert kept.severity == "high"
    assert "B307" in kept.title
    assert "llm saw eval at app.py:3" in kept.evidence
    assert any("B307" in item for item in kept.evidence)
    assert report.dropped_duplicate == 1
    assert report.retained == 1


def test_duplicate_detection_merges_adjacent_lines_only_for_same_title():
    raw = [
        _comment(line=3, title="Problem on line three"),
        _comment(line=4, title="Problem on line three"),  # adjacent and same title -> duplicate
        _comment(line=3, title="Another issue"),  # same line, different title -> kept
    ]
    comments, report = validate_comments(raw, DIFF)
    assert len(comments) == 2
    assert report.dropped_duplicate == 1


def test_end_line_is_cleared_when_outside_diff_and_comments_serialize():
    raw = [_comment(line=3, end_line=99)]
    comments, report = validate_comments(raw, DIFF)
    assert len(comments) == 1
    assert comments[0].end_line is None  # 99 is outside the hunk; cleaned defensively
    raw = [_comment(line=3, end_line=4)]
    comments, _ = validate_comments(raw, DIFF)
    assert comments[0].end_line == 4
    assert report.retained == 1


def test_comments_to_markdown_renders_issue_details():
    raw = [_comment(line=3)]
    retained, _ = validate_comments(raw, DIFF)

    class Result:
        repo_full_name = "acme/demo"
        pull_number = 12
        pull_title = "Add feature"
        mode = "llm_rag_static"
        provider = "offline"
        model = None
        metrics = type("M", (), {"latency_ms": 42.0})()
        comments = retained

    markdown = comments_to_markdown(Result())
    assert "## RepoPilot AI review — acme/demo" in markdown
    assert "**Pull request:** #12 — Add feature" in markdown
    assert "### 1. [HIGH] `app.py:3` — Avoid eval on dynamic input" in markdown
    assert "**Evidence:**" in markdown
    assert "Use ast.literal_eval instead." in markdown


def test_comments_to_markdown_no_comments_message():
    class Result:
        repo_full_name = "acme/demo"
        pull_number = None
        pull_title = ""
        mode = "static_only"
        provider = "static-only"
        model = None
        metrics = type("M", (), {"latency_ms": 5.0})()
        comments = []

    markdown = comments_to_markdown(Result())
    assert "No issues were reported" in markdown
