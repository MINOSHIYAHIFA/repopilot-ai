"""Validation and deduplication of review comments."""

from __future__ import annotations

import re
from typing import Any, Sequence

from pydantic import ValidationError

from .models import (
    SEVERITY_ORDER,
    PullRequestDiff,
    RawComment,
    ReviewComment,
    StaticFinding,
    ValidationDrop,
    ValidationReport,
    stable_id,
)
from .static_analysis import finding_to_comment_dict

_MAX_REPORTED_DROPS = 100


def _schema_error_detail(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors()[:4]:
        location = ".".join(str(item) for item in error.get("loc", ())) or "comment"
        parts.append(f"{location}: {error.get('msg', 'invalid')}")
    return "; ".join(parts)[:500]


def parse_llm_comments(
    raw_comments: Any,
) -> tuple[list[ReviewComment], list[ValidationDrop], int]:
    """Validate raw LLM comment dicts against the comment JSON schema.

    Returns ``(candidates, invalid_drops, total_seen)``. Each item is validated
    independently so one malformed comment cannot discard the whole review.
    """

    if raw_comments is None:
        return [], [], 0
    if isinstance(raw_comments, dict):
        items: list[Any] = [raw_comments]
    elif isinstance(raw_comments, list):
        items = raw_comments
    else:
        return (
            [],
            [
                ValidationDrop(
                    reason="invalid_schema",
                    detail="comments must be a JSON array",
                )
            ],
            1,
        )

    candidates: list[ReviewComment] = []
    drops: list[ValidationDrop] = []
    for item in items:
        if not isinstance(item, dict):
            drops.append(
                ValidationDrop(
                    reason="invalid_schema",
                    detail="comment entry is not a JSON object",
                )
            )
            continue
        try:
            parsed = RawComment.model_validate(item)
        except ValidationError as exc:
            raw_path = item.get("file_path")
            raw_line = item.get("line")
            drops.append(
                ValidationDrop(
                    reason="invalid_schema",
                    detail=_schema_error_detail(exc),
                    file_path=str(raw_path)[:200] if raw_path is not None else None,
                    line=raw_line if isinstance(raw_line, int) else None,
                    category=str(item.get("category"))[:40] if item.get("category") is not None else None,
                    title=str(item.get("title"))[:180] if item.get("title") is not None else None,
                )
            )
            continue
        candidates.append(
            ReviewComment(
                **parsed.model_dump(),
                id=stable_id("llm", parsed.file_path, parsed.line, parsed.category, parsed.title),
                source="llm",
            )
        )
    return candidates, drops, len(items)


def _static_candidates(findings: Sequence[StaticFinding]) -> list[ReviewComment]:
    candidates: list[ReviewComment] = []
    for finding in findings:
        raw = finding_to_comment_dict(finding)
        try:
            parsed = RawComment.model_validate(raw)
        except ValidationError:  # pragma: no cover - defensive; converter shapes data
            continue
        candidates.append(
            ReviewComment(
                **parsed.model_dump(),
                id=stable_id("static", finding.tool, finding.rule_id, finding.file_path, finding.line),
                source="static",
                rule_id=finding.rule_id,
            )
        )
    return candidates


def _normalized_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _titles_similar(left: str, right: str) -> bool:
    """Loose title match: identical wording or mostly shared significant tokens."""

    norm_left, norm_right = _normalized_title(left), _normalized_title(right)
    if not norm_left or not norm_right:
        return False
    if norm_left == norm_right:
        return True
    tokens_left, tokens_right = set(norm_left.split()), set(norm_right.split())
    if not tokens_left or not tokens_right:
        return False
    overlap = len(tokens_left & tokens_right) / len(tokens_left | tokens_right)
    return overlap >= 0.75


def _same_semantic_issue(existing: ReviewComment, candidate: ReviewComment) -> bool:
    if existing.file_path != candidate.file_path or existing.category != candidate.category:
        return False
    distance = abs(existing.line - candidate.line)
    if distance > 1:
        return False
    if existing.source == "static" and candidate.source == "static":
        # Different rules firing on the same line are distinct findings; the
        # same rule repeating on the same line is the only static duplicate.
        return existing.rule_id == candidate.rule_id and existing.line == candidate.line
    if existing.line == candidate.line:
        if existing.source == "static" or candidate.source == "static":
            # A tool-grounded finding owns its line/category: an LLM
            # restatement of the same location is folded into it.
            return True
        return _titles_similar(existing.title, candidate.title)
    # Adjacent lines only merge when both titles describe the same issue.
    return _titles_similar(existing.title, candidate.title)


def _merge_into(existing: ReviewComment, candidate: ReviewComment) -> bool:
    """Merge duplicate evidence into the retained comment.

    Returns True when at least one new evidence item was added.
    """

    added = False
    seen = {item.strip().lower() for item in existing.evidence}
    for item in candidate.evidence:
        key = item.strip().lower()
        if key and key not in seen and len(existing.evidence) < 20:
            existing.evidence.append(item)
            seen.add(key)
            added = True
    if SEVERITY_ORDER[candidate.severity] < SEVERITY_ORDER[existing.severity]:
        existing.severity = candidate.severity
    existing.confidence = max(existing.confidence, candidate.confidence)
    if not existing.suggestion and candidate.suggestion:
        existing.suggestion = candidate.suggestion
    return added


def validate_comments(
    raw_comments: Any,
    diff: PullRequestDiff,
    *,
    static_findings: Sequence[StaticFinding] = (),
) -> tuple[list[ReviewComment], ValidationReport]:
    """Validate scope, line anchors, evidence, duplicates and category bounds."""

    llm_candidates, invalid_drops, total_llm = parse_llm_comments(raw_comments)
    static_candidates = _static_candidates(static_findings)

    report = ValidationReport(
        total_generated=total_llm + len(static_findings),
        schema_valid=len(llm_candidates) + len(static_candidates),
        dropped_invalid=len(invalid_drops),
    )
    drops: list[ValidationDrop] = list(invalid_drops)

    def add_drop(drop: ValidationDrop) -> None:
        if len(drops) < _MAX_REPORTED_DROPS:
            drops.append(drop)

    retained: list[ReviewComment] = []
    # Static candidates are processed first so their anchored location wins
    # when the LLM repeats the same issue.
    for candidate in [*static_candidates, *llm_candidates]:
        file_diff = diff.find_file(candidate.file_path)
        if file_diff is None or file_diff.new_path is None:
            report.dropped_out_of_scope += 1
            add_drop(
                ValidationDrop(
                    reason="out_of_scope",
                    detail="file is not an active file in this pull request",
                    file_path=candidate.file_path,
                    line=candidate.line,
                    category=candidate.category,
                    title=candidate.title,
                )
            )
            continue
        allowed_lines = (
            file_diff.added_line_numbers()
            if candidate.source == "static"
            else file_diff.new_side_lines()
        )
        if candidate.line not in allowed_lines:
            report.dropped_out_of_scope += 1
            add_drop(
                ValidationDrop(
                    reason="out_of_scope",
                    detail=(
                        "static findings must anchor to an added line"
                        if candidate.source == "static"
                        else "line is not part of the pull request diff"
                    ),
                    file_path=file_diff.new_path,
                    line=candidate.line,
                    category=candidate.category,
                    title=candidate.title,
                )
            )
            continue
        candidate.file_path = file_diff.new_path
        if candidate.end_line is not None and candidate.end_line not in allowed_lines:
            candidate.end_line = None

        cleaned_evidence = [item.strip() for item in candidate.evidence if item and item.strip()]
        if not cleaned_evidence:
            report.dropped_no_evidence += 1
            add_drop(
                ValidationDrop(
                    reason="no_evidence",
                    detail="comment has no supporting evidence",
                    file_path=candidate.file_path,
                    line=candidate.line,
                    category=candidate.category,
                    title=candidate.title,
                )
            )
            continue
        candidate.evidence = cleaned_evidence[:20]

        duplicate_index: int | None = None
        for index, existing in enumerate(retained):
            if _same_semantic_issue(existing, candidate):
                duplicate_index = index
                break
        if duplicate_index is not None:
            existing = retained[duplicate_index]
            if candidate.source == "static" and existing.source == "llm":
                # A tool-grounded finding should own the location; keep the LLM
                # explanation as extra evidence if it is not already present.
                merged_evidence = list(candidate.evidence)
                _merge_into(candidate, existing)
                candidate.evidence = merged_evidence[:20]
                retained[duplicate_index] = candidate
                existing = candidate
                report.merged_evidence += 1
            elif _merge_into(existing, candidate):
                report.merged_evidence += 1
            report.dropped_duplicate += 1
            add_drop(
                ValidationDrop(
                    reason="duplicate",
                    detail=f"merged into existing finding at {existing.file_path}:{existing.line}",
                    file_path=candidate.file_path,
                    line=candidate.line,
                    category=candidate.category,
                    title=candidate.title,
                )
            )
            continue
        retained.append(candidate)

    report.drops = drops
    report.retained = len(retained)
    return retained, report


def comments_to_markdown(result: Any) -> str:
    """Render a markdown review for exports, GitHub comments and the CLI."""

    lines: list[str] = []
    lines.append(f"## RepoPilot AI review — {result.repo_full_name}")
    if result.pull_number is not None:
        lines.append("")
        lines.append(f"**Pull request:** #{result.pull_number} — {result.pull_title}")
    lines.append(
        f"**Mode:** `{result.mode}` · **Provider:** `{result.provider}`"
        + (f" (`{result.model}`)" if result.model else "")
    )
    lines.append(f"**Latency:** {result.metrics.latency_ms:.0f} ms")
    lines.append("")
    comments = result.comments
    if not comments:
        lines.append("No issues were reported for the changed lines.")
        return "\n".join(lines) + "\n"

    counts: dict[str, int] = {}
    for comment in comments:
        counts[comment.severity] = counts.get(comment.severity, 0) + 1
    order = ["critical", "high", "medium", "low", "info"]
    summary_bits = [f"{sev}: {counts[sev]}" for sev in order if counts.get(sev)]
    lines.append(f"Found **{len(comments)}** finding(s) ({', '.join(summary_bits)}).")
    lines.append("")
    for index, comment in enumerate(comments, start=1):
        lines.append(
            f"### {index}. [{comment.severity.upper()}] `{comment.file_path}:{comment.line}` — {comment.title}"
        )
        lines.append("")
        lines.append(f"- **Category:** {comment.category}")
        lines.append(f"- **Source:** {comment.source}" + (f" ({comment.rule_id})" if comment.rule_id else ""))
        lines.append(f"- **Confidence:** {comment.confidence:.2f}")
        lines.append("")
        lines.append(comment.body)
        if comment.suggestion:
            lines.append("")
            lines.append(f"**Suggested fix:** {comment.suggestion}")
        if comment.evidence:
            lines.append("")
            lines.append("**Evidence:**")
            for evidence in comment.evidence:
                lines.append(f"- {evidence}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
