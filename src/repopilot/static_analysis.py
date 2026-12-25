"""Static analysis adapters for Ruff and Bandit."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from .indexing import is_python_path
from .models import (
    PullRequestDiff,
    Severity,
    StaticAnalysisResult,
    StaticFinding,
    normalize_path,
)

# Bandit's module-import warnings and assert/try-pass checks are noisy for
# pull-request review; the actual risky calls are still reported.
BANDIT_SKIP = "B101,B110,B112,B113,B403,B404,B603,B607"
RUFF_SELECT = "E4,E7,E9,F,B"

# Rules whose default Bandit severity understates their real-world impact.
BANDIT_HIGH_IMPACT = {
    "B105",
    "B106",
    "B107",
    "B301",
    "B302",
    "B303",
    "B307",
    "B501",
    "B506",
    "B602",
    "B605",
    "B608",
    "B609",
    "B610",
    "B611",
    "B701",
    "B702",
    "B703",
}

_BANDIT_SKIPPED_IDS = set(BANDIT_SKIP.split(","))


def _bandit_finding(tool: str, raw: dict[str, Any], file_path: str, line: int) -> tuple[StaticFinding | None, str | None]:
    rule_id = str(raw.get("test_id") or "B000")
    if rule_id in _BANDIT_SKIPPED_IDS:
        return None, None
    message = str(raw.get("issue_text") or "Bandit security finding").strip()
    # Never echo detected secrets back into review output.
    if rule_id in {"B105", "B106", "B107"}:
        message = re.sub(r":\s*'[^']*'", ": '[REDACTED]'", message)
        message = re.sub(r'":\s*"[^"]*"', '": "[REDACTED]"', message)
    raw_severity = str(raw.get("issue_severity") or "LOW").upper()
    raw_confidence = str(raw.get("issue_confidence") or "LOW").upper()
    severity_map: dict[str, Severity] = {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}
    severity: Severity = severity_map.get(raw_severity, "medium")
    if rule_id in BANDIT_HIGH_IMPACT:
        severity = "high"
    confidence_map = {"HIGH": 0.92, "MEDIUM": 0.78, "LOW": 0.58}
    confidence = confidence_map.get(raw_confidence, 0.6)
    if rule_id in BANDIT_HIGH_IMPACT:
        confidence = max(confidence, 0.82)
    line_range = raw.get("line_range")
    end_line = None
    if isinstance(line_range, list) and line_range:
        try:
            end_line = max(int(x) for x in line_range)
        except (TypeError, ValueError):
            end_line = None
    return (
        StaticFinding(
            tool="bandit",  # type: ignore[arg-type]
            rule_id=rule_id,
            message=message,
            file_path=file_path,
            line=line,
            end_line=end_line if end_line and end_line >= line else None,
            severity=severity,
            category="security",
            confidence=confidence,
            more_info=raw.get("more_info"),
            column=None,
        ),
        None,
    )


def _ruff_metadata(code: str, name: str) -> tuple[Severity, str, float]:
    if code.startswith("E9"):
        return "high", "bug", 0.98
    if code in {"E722"}:
        return "medium", "bug", 0.9
    if code in {"F401", "F841", "F811"}:
        return "low", "maintainability", 0.86
    if code.startswith("F7") or code in {"F821", "F822", "F823", "F831"}:
        return "high", "bug", 0.96
    if code.startswith("F"):
        return "medium", "bug", 0.86
    if code.startswith("E7"):
        return "low", "style", 0.86
    if code.startswith("E4"):
        return "low", "style", 0.84
    if code.startswith("B"):
        if code in {"B006", "B008"}:
            return "medium", "bug", 0.88
        if name in {"useless-try-except", "unreachable-code"}:
            return "medium", "bug", 0.8
        return "medium", "bug", 0.8
    return "low", "style", 0.75


def _ruff_finding(item: dict[str, Any], file_path: str) -> StaticFinding | None:
    code = str(item.get("code") or "RUFF")
    name = str(item.get("name") or "")
    location = item.get("location") or {}
    try:
        line = int(location.get("row") or 0)
    except (TypeError, ValueError):
        return None
    if line <= 0:
        return None
    message = str(item.get("message") or "Ruff finding").strip()
    if len(message) > 500:
        message = message[:497] + "..."
    severity, category, confidence = _ruff_metadata(code, name)
    end_location = item.get("end_location") or {}
    end_line: int | None = None
    try:
        candidate = int(end_location.get("row")) if end_location.get("row") else None
        if candidate and candidate >= line:
            end_line = candidate
    except (TypeError, ValueError):
        end_line = None
    column: int | None = None
    try:
        if location.get("column") is not None:
            column = int(location["column"]) + 1
    except (TypeError, ValueError):
        column = None
    return StaticFinding(
        tool="ruff",  # type: ignore[arg-type]
        rule_id=code,
        message=message,
        file_path=file_path,
        line=line,
        end_line=end_line,
        severity=severity,
        category=category,  # type: ignore[arg-type]
        confidence=confidence,
        more_info=item.get("url"),
        column=column,
    )


class StaticAnalyzer:
    def __init__(self, *, timeout_seconds: float = 60.0) -> None:
        self.timeout_seconds = timeout_seconds

    def analyze(
        self,
        files: Mapping[str, str],
        diff: PullRequestDiff,
        *,
        allowed_lines: Mapping[str, set[int]] | None = None,
    ) -> StaticAnalysisResult:
        started = time.perf_counter()
        findings: list[StaticFinding] = []
        errors: list[str] = []
        tools: list[str] = []
        targets: list[tuple[str, str]] = []
        allowed: dict[str, set[int]] = {}
        for file_diff in diff.python_files:
            path = file_diff.new_path or ""
            if not path or not is_python_path(path):
                continue
            allowed[path] = (
                set(allowed_lines.get(path, set()))
                if allowed_lines is not None
                else file_diff.added_line_numbers()
            )
            content = files.get(path)
            if content is None:
                # Some benchmark/local snapshots only provide changed files; try a
                # basename-keyed lookup only when the exact path is missing.
                errors.append(f"Changed file not present in snapshot: {path}")
                continue
            if not allowed[path]:
                continue
            targets.append((path, content))
        if allowed_lines is not None:
            allowed.update({path: set(lines) for path, lines in allowed_lines.items()})

        if not targets:
            return StaticAnalysisResult(findings=[], errors=errors, tools=[], duration_ms=(time.perf_counter() - started) * 1000)

        with tempfile.TemporaryDirectory(prefix="repopilot-static-") as tmp:
            root = Path(tmp)
            relative_paths: list[str] = []
            for path, content in targets:
                safe = _safe_relative(path)
                if safe is None:
                    errors.append(f"Skipped unsafe path: {path}")
                    continue
                destination = root / safe
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
                relative_paths.append(safe)
            if not relative_paths:
                return StaticAnalysisResult(
                    findings=[], errors=errors, tools=[], duration_ms=(time.perf_counter() - started) * 1000
                )

            ruff_findings, ruff_error = self._run_ruff(root, relative_paths)
            if ruff_error:
                errors.append(ruff_error)
            else:
                tools.append("ruff")
            findings.extend(ruff_findings)

            bandit_findings, bandit_error = self._run_bandit(root, relative_paths)
            if bandit_error:
                errors.append(bandit_error)
            else:
                tools.append("bandit")
            findings.extend(bandit_findings)

        # Keep only findings anchored to lines changed by the pull request.
        filtered = [
            finding
            for finding in findings
            if finding.line in allowed.get(finding.file_path, set())
        ]
        deduped: dict[tuple[str, str, str, int], StaticFinding] = {}
        for finding in filtered:
            key = (finding.tool, finding.rule_id, finding.file_path, finding.line)
            deduped.setdefault(key, finding)
        ordered = sorted(
            deduped.values(),
            key=lambda f: (f.file_path, f.line, f.tool, f.rule_id),
        )
        return StaticAnalysisResult(
            findings=ordered,
            errors=errors,
            tools=tools,
            duration_ms=(time.perf_counter() - started) * 1000,
        )

    def _run_ruff(self, root: Path, targets: list[str]) -> tuple[list[StaticFinding], str | None]:
        command = [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--output-format",
            "json",
            "--no-cache",
            "--isolated",
            "--select",
            RUFF_SELECT,
            *targets,
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
            )
        except FileNotFoundError:
            return [], "Ruff is not available (python -m ruff failed)"
        except subprocess.TimeoutExpired:
            return [], "Ruff timed out"
        if completed.returncode not in (0, 1):
            detail = (completed.stderr or completed.stdout or "").strip()[:400]
            return [], f"Ruff failed with exit code {completed.returncode}: {detail}"
        stdout = (completed.stdout or "").strip()
        if not stdout:
            return [], None
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError as exc:
            return [], f"Ruff returned invalid JSON: {exc}"
        if not isinstance(data, list):
            return [], "Ruff returned an unexpected JSON payload"
        findings: list[StaticFinding] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            file_path = _relative_to_root(item.get("filename"), root)
            if not file_path:
                continue
            finding = _ruff_finding(item, file_path)
            if finding is not None:
                findings.append(finding)
        return findings, None

    def _run_bandit(self, root: Path, targets: list[str]) -> tuple[list[StaticFinding], str | None]:
        command = [
            sys.executable,
            "-m",
            "bandit",
            "-f",
            "json",
            "-q",
            "-s",
            BANDIT_SKIP,
            *targets,
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
            )
        except FileNotFoundError:
            return [], "Bandit is not available (python -m bandit failed)"
        except subprocess.TimeoutExpired:
            return [], "Bandit timed out"
        if completed.returncode not in (0, 1):
            detail = (completed.stderr or completed.stdout or "").strip()[:400]
            return [], f"Bandit failed with exit code {completed.returncode}: {detail}"
        stdout = (completed.stdout or "").strip()
        if not stdout:
            return [], None
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError as exc:
            return [], f"Bandit returned invalid JSON: {exc}"
        if not isinstance(data, dict):
            return [], "Bandit returned an unexpected JSON payload"
        findings: list[StaticFinding] = []
        for raw in data.get("results") or []:
            if not isinstance(raw, dict):
                continue
            file_path = _relative_to_root(raw.get("filename"), root)
            if not file_path:
                continue
            try:
                line = int(raw.get("line_number") or 0)
            except (TypeError, ValueError):
                continue
            if line <= 0:
                continue
            finding, _ = _bandit_finding("bandit", raw, file_path, line)
            if finding is not None:
                findings.append(finding)
        return findings, None


def _safe_relative(path: str) -> str | None:
    normalized = normalize_path(path)
    if not normalized or normalized.startswith("/") or ".." in normalized.split("/"):
        return None
    drive, _ = os.path.splitdrive(normalized)
    if drive:
        return None
    return normalized


def _relative_to_root(raw: Any, root: Path) -> str | None:
    if not raw:
        return None
    text = str(raw)
    candidate = Path(text)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return normalize_path(text)
    normalized = normalize_path(text)
    if normalized.startswith(".."):
        return None
    return normalized


def finding_to_comment_dict(finding: StaticFinding) -> dict[str, Any]:
    """Convert a static finding into the raw comment schema (rule id added later)."""

    title = f"{finding.rule_id}: {finding.message}"[:180]
    body = (
        f"`{finding.tool}` reported **{finding.rule_id}** on `{finding.file_path}:{finding.line}`: "
        f"{finding.message}"
    )
    suggestion = ""
    if finding.category == "security":
        suggestion = "Replace the unsafe construct with a safer standard-library alternative and validate all inputs."
    elif finding.rule_id in {"F821", "F822", "F823"}:
        suggestion = "Import or define the missing name, or remove the stale reference."
    elif finding.rule_id in {"B006"}:
        suggestion = "Use `None` as the default and create a new container inside the function."
    elif finding.rule_id in {"B008"}:
        suggestion = "Move the function call into the function body or use a sentinel default."
    return {
        "file_path": finding.file_path,
        "line": finding.line,
        "end_line": finding.end_line,
        "severity": finding.severity,
        "category": finding.category,
        "title": title,
        "body": body,
        "suggestion": suggestion,
        "evidence": [finding.evidence],
        "confidence": finding.confidence,
    }
