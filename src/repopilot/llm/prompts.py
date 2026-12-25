"""Prompt construction for the review agent."""

from __future__ import annotations

import json
from typing import Sequence

from ..models import ContextChunk, PullRequestDiff, StaticFinding
from .base import ReviewTask

COMMENT_SCHEMA_EXAMPLE = {
    "file_path": "package/module.py",
    "line": 42,
    "end_line": None,
    "severity": "high",
    "category": "bug",
    "title": "Short, specific finding title",
    "body": "Explain the failure mode, why it matters, and the concrete trigger.",
    "suggestion": "Describe or show the smallest correct change.",
    "evidence": ["path/to/file.py:42 shows ...", "retrieved definition at ..."],
    "confidence": 0.86,
}

SYSTEM_PROMPT = f"""You are RepoPilot AI, a careful senior Python code reviewer.
You review ONLY the changes introduced by a pull request and report concrete,
grounded issues a maintainer should act on. Avoid generic advice, praise, and
speculative comments that are not supported by the diff or retrieved context.

You operate in a bounded loop. On any step before the final one you may ask
for more repository context. Your entire reply must be one JSON object in one
of these two shapes:

1. Request more context (only when steps remain and RAG is enabled):
{{"action": "request_context", "query": "symbol names or behaviour to search for"}}

2. Finish the review:
{{"action": "final", "comments": [COMMENT, ...]}}

Each COMMENT must follow this JSON schema:
{json.dumps(COMMENT_SCHEMA_EXAMPLE, indent=2)}

Rules:
- severity is one of: critical, high, medium, low, info.
- category is one of: bug, security, performance, style, maintainability, testing, other.
- line must be a new-file line number visible in the diff (ideally an added line).
  Never invent line numbers. file_path must be a changed file path from the diff.
- Report bugs, security flaws, data loss, crashes, incorrect behaviour, and
  meaningful performance problems. Use style/maintainability only for material
  problems; do not nitpick formatting.
- Every comment needs at least one concrete evidence item: a diff line, a
  static-analysis rule, or a retrieved definition reference (file and lines).
- If static findings are supplied, do not repeat them as separate comments;
  they are already included. You may cite a static rule as supporting evidence.
- Do not duplicate the same issue at the same location. Finish with an empty
  comments list if the change is sound. Output JSON only, with no markdown.
"""


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def format_context_chunks(chunks: Sequence[ContextChunk], start_index: int = 0) -> str:
    if not chunks:
        return "(no repository context retrieved)"
    blocks: list[str] = []
    for offset, chunk in enumerate(chunks):
        number = start_index + offset + 1
        doc = f"\nDocstring: {chunk.docstring}" if chunk.docstring else ""
        blocks.append(
            f"[C{number}] {chunk.file_path}:{chunk.start_line}-{chunk.end_line} "
            f"{chunk.chunk_type} `{chunk.qualname}` (similarity={chunk.score:.3f}){doc}\n"
            f"```python\n{_clip(chunk.source, 2600)}\n```"
        )
    return "\n\n".join(blocks)


def format_static_findings(findings: Sequence[StaticFinding]) -> str:
    if not findings:
        return "(no static-analysis findings on added lines)"
    lines = []
    for finding in findings[:30]:
        lines.append(
            f"[S] {finding.tool}:{finding.rule_id} [{finding.severity}/{finding.category}] "
            f"{finding.file_path}:{finding.line} — {finding.message}"
        )
    if len(findings) > 30:
        lines.append(f"... and {len(findings) - 30} more static findings")
    return "\n".join(lines)


def format_diff(diff: PullRequestDiff, max_chars: int = 17000) -> str:
    blocks: list[str] = []
    for file_diff in diff.active_files():
        if not file_diff.is_python:
            continue
        path = file_diff.new_path or ""
        blocks.append(
            f"File: {path} ({file_diff.status}, +{file_diff.additions}/-{file_diff.deletions})"
        )
        for hunk in file_diff.hunks:
            header = (
                f"@@ -{hunk.old_start},{hunk.old_lines} +{hunk.new_start},{hunk.new_lines} @@"
                + (f" {hunk.section}" if hunk.section else "")
            )
            blocks.append(header)
            for line in hunk.lines:
                if line.kind == "added":
                    blocks.append(f"+ {line.new_line:>4} | {line.content}")
                elif line.kind == "context":
                    blocks.append(f"  {line.new_line:>4} | {line.content}")
                else:
                    blocks.append(f"-      | {line.content}")
        blocks.append("")
    if not blocks:
        return "(no Python changes in this pull request)"
    return _clip("\n".join(blocks).rstrip(), max_chars)


def build_initial_prompt(task: ReviewTask) -> str:
    config = task.config
    steps = max(1, config.max_steps)
    rag_note = (
        "RAG is enabled: you may request additional repository context before finalising."
        if config.use_rag
        else "RAG is disabled: return the final review immediately; never request context."
    )
    if config.use_rag and steps > 1:
        loop_note = (
            f"You have at most {steps} model steps in total. Steps 1-{steps - 1} may either "
            "request context or return the final review. The last step must be final."
        )
    else:
        loop_note = "Return the final review in this step."
    sections = [
        "## Pull request",
        f"Repository: {task.repo_full_name}",
        f"Title: {task.title or '(untitled pull request)'}",
        f"Description: {_clip(task.description.strip(), 1200) if task.description.strip() else '(none)'}",
        "",
        f"Review mode: {config.label}. {rag_note}",
        loop_note,
        "",
        "## Static analysis signals (already included in the final review)",
        format_static_findings(task.static_findings) if config.use_static else "(disabled for this run)",
        "",
        "## Retrieved repository context",
        format_context_chunks(task.context) if config.use_rag else "(disabled for this run)",
        "",
        "## Pull request diff (new-file line numbers are shown)",
        format_diff(task.diff),
        "",
        "Return the JSON object for step 1 now.",
    ]
    return "\n".join(sections)


def build_step_reminder(step: int, max_steps: int, must_final: bool) -> str:
    if must_final:
        return (
            f"Step {step} of {max_steps} is the final step. You must return "
            '{"action": "final", "comments": [...]} now; context requests are no longer allowed.'
        )
    return (
        f"Step {step} of {max_steps}. Return JSON only. You may request one more "
        "context lookup or return your final review."
    )


def build_followup_prompt(
    *,
    step: int,
    max_steps: int,
    query: str,
    new_chunks: Sequence[ContextChunk],
    start_index: int,
    must_final: bool,
) -> str:
    context = format_context_chunks(new_chunks, start_index=start_index) if new_chunks else "(no matching chunks found)"
    return "\n".join(
        [
            f"### Context response for query: {query}",
            context,
            "",
            build_step_reminder(step=step, max_steps=max_steps, must_final=must_final),
        ]
    )
