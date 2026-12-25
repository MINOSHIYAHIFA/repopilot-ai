from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["critical", "high", "medium", "low", "info"]
Category = Literal["bug", "security", "performance", "style", "maintainability", "testing", "other"]
ReviewMode = Literal["static_only", "llm_only", "llm_rag", "llm_rag_static"]

SEVERITY_ORDER: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
CATEGORY_ORDER: list[str] = [
    "bug",
    "security",
    "performance",
    "style",
    "maintainability",
    "testing",
    "other",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Diff models
# ---------------------------------------------------------------------------


class DiffLine(BaseModel):
    kind: Literal["context", "added", "deleted"]
    old_line: int | None = None
    new_line: int | None = None
    content: str


class DiffHunk(BaseModel):
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    section: str = ""
    lines: list[DiffLine] = Field(default_factory=list)

    def added_lines(self) -> list[DiffLine]:
        return [line for line in self.lines if line.kind == "added" and line.new_line is not None]

    def new_side_lines(self) -> set[int]:
        return {
            line.new_line
            for line in self.lines
            if line.kind in {"added", "context"} and line.new_line is not None
        }

    def new_range(self) -> tuple[int, int]:
        return (self.new_start, self.new_start + max(self.new_lines, 1) - 1)


class FileDiff(BaseModel):
    old_path: str | None = None
    new_path: str | None = None
    status: Literal["added", "modified", "deleted", "renamed"] = "modified"
    is_python: bool = False
    additions: int = 0
    deletions: int = 0
    hunks: list[DiffHunk] = Field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""

    @property
    def display_path(self) -> str:
        return self.new_path or self.old_path or ""

    def active_paths(self) -> list[str]:
        paths: list[str] = []
        if self.new_path:
            paths.append(self.new_path)
        if self.old_path and self.old_path not in paths:
            paths.append(self.old_path)
        return paths

    def added_lines(self) -> list[DiffLine]:
        return [line for hunk in self.hunks for line in hunk.added_lines()]

    def added_line_numbers(self) -> set[int]:
        return {line.new_line for line in self.added_lines() if line.new_line is not None}

    def new_side_lines(self) -> set[int]:
        return {number for hunk in self.hunks for number in hunk.new_side_lines()}

    def hunk_new_ranges(self) -> list[tuple[int, int]]:
        return [hunk.new_range() for hunk in self.hunks]


class PullRequestDiff(BaseModel):
    files: list[FileDiff] = Field(default_factory=list)

    @property
    def python_files(self) -> list[FileDiff]:
        return [f for f in self.files if f.is_python and f.new_path and f.status != "deleted"]

    def active_files(self) -> list[FileDiff]:
        return [f for f in self.files if f.new_path and f.status != "deleted"]

    def find_file(self, path: str) -> FileDiff | None:
        normalized = normalize_path(path)
        for file_diff in self.active_files():
            if normalized == file_diff.new_path or (
                file_diff.old_path and normalized.replace("\\", "/") == file_diff.old_path
            ):
                return file_diff
        return None

    @property
    def total_additions(self) -> int:
        return sum(f.additions for f in self.files)

    @property
    def total_deletions(self) -> int:
        return sum(f.deletions for f in self.files)

    @property
    def added_line_count(self) -> int:
        return sum(len(f.added_lines()) for f in self.active_files())


def normalize_path(path: str) -> str:
    path = (path or "").strip().strip("\"'").replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path.lstrip("/")


# ---------------------------------------------------------------------------
# Code chunks / retrieval
# ---------------------------------------------------------------------------


class CodeChunk(BaseModel):
    id: str
    file_path: str
    name: str
    qualname: str
    chunk_type: Literal["function", "method", "class", "module"]
    start_line: int
    end_line: int
    source: str
    docstring: str = ""
    language: str = "python"


class ContextChunk(CodeChunk):
    score: float = 0.0
    rank: int = 0


# ---------------------------------------------------------------------------
# Static analysis
# ---------------------------------------------------------------------------


class StaticFinding(BaseModel):
    tool: Literal["ruff", "bandit"]
    rule_id: str
    message: str
    file_path: str
    line: int
    end_line: int | None = None
    severity: Severity = "medium"
    category: Category = "bug"
    confidence: float = 0.7
    more_info: str | None = None
    column: int | None = None

    @property
    def evidence(self) -> str:
        return f"{self.tool} {self.rule_id} at {self.file_path}:{self.line}: {self.message}"


class StaticAnalysisResult(BaseModel):
    findings: list[StaticFinding] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    duration_ms: float = 0.0


# ---------------------------------------------------------------------------
# Review comments and validation
# ---------------------------------------------------------------------------

_SEVERITY_ALIASES = {
    "blocker": "critical",
    "critical": "critical",
    "error": "high",
    "high": "high",
    "major": "high",
    "warning": "medium",
    "moderate": "medium",
    "medium": "medium",
    "minor": "low",
    "low": "low",
    "nit": "info",
    "info": "info",
    "informational": "info",
    "trivial": "info",
    "suggestion": "info",
}

_CATEGORY_ALIASES = {
    "bug": "bug",
    "correctness": "bug",
    "logic": "bug",
    "error": "bug",
    "reliability": "bug",
    "security": "security",
    "vulnerability": "security",
    "performance": "performance",
    "perf": "performance",
    "style": "style",
    "formatting": "style",
    "lint": "style",
    "maintainability": "maintainability",
    "refactor": "maintainability",
    "quality": "maintainability",
    "readability": "maintainability",
    "testing": "testing",
    "test": "testing",
    "tests": "testing",
    "other": "other",
}


class RawComment(BaseModel):
    """The JSON schema the LLM is asked to follow for each comment."""

    model_config = ConfigDict(extra="ignore")

    file_path: str
    line: int = Field(ge=1)
    end_line: int | None = Field(default=None, ge=1)
    severity: Severity
    category: Category
    title: str = Field(min_length=3, max_length=180)
    body: str = Field(min_length=5, max_length=6000)
    suggestion: str = Field(default="", max_length=4000)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> Any:
        if isinstance(value, str):
            return _SEVERITY_ALIASES.get(value.strip().lower(), value.strip().lower())
        return value

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, value: Any) -> Any:
        if isinstance(value, str):
            return _CATEGORY_ALIASES.get(value.strip().lower(), value.strip().lower())
        return value

    @field_validator("file_path", mode="before")
    @classmethod
    def _normalize_file_path(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return normalize_path(value)

    @field_validator("title", "body", "suggestion", mode="before")
    @classmethod
    def _coerce_text(cls, value: Any) -> Any:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("evidence", mode="before")
    @classmethod
    def _coerce_evidence(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, (list, tuple)):
            result: list[str] = []
            for item in value:
                if item is None:
                    continue
                text = str(item).strip()
                if text:
                    result.append(text[:600])
            return result
        return value

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, value: Any) -> Any:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.6
        return max(0.0, min(1.0, number))

    @field_validator("end_line")
    @classmethod
    def _check_end_line(cls, value: int | None, info: Any) -> int | None:
        line = info.data.get("line")
        if value is not None and line is not None and value < line:
            return None
        return value


class ReviewComment(RawComment):
    id: str
    source: Literal["llm", "static"] = "llm"
    rule_id: str | None = None


class ValidationDrop(BaseModel):
    reason: Literal["invalid_schema", "out_of_scope", "no_evidence", "duplicate"]
    detail: str
    file_path: str | None = None
    line: int | None = None
    category: str | None = None
    title: str | None = None


class ValidationReport(BaseModel):
    total_generated: int = 0
    schema_valid: int = 0
    dropped_invalid: int = 0
    dropped_out_of_scope: int = 0
    dropped_no_evidence: int = 0
    dropped_duplicate: int = 0
    merged_evidence: int = 0
    retained: int = 0
    drops: list[ValidationDrop] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Agent trace / configuration
# ---------------------------------------------------------------------------


class ReviewConfig(BaseModel):
    mode: ReviewMode = "llm_rag_static"
    max_steps: int = 3
    initial_top_k: int = 4
    followup_top_k: int = 3

    @property
    def use_static(self) -> bool:
        return self.mode in {"static_only", "llm_rag_static"}

    @property
    def use_llm(self) -> bool:
        return self.mode != "static_only"

    @property
    def use_rag(self) -> bool:
        return self.mode in {"llm_rag", "llm_rag_static"}

    @property
    def label(self) -> str:
        return MODE_LABELS[self.mode]


MODE_LABELS: dict[str, str] = {
    "static_only": "Static only (Ruff + Bandit)",
    "llm_only": "LLM only",
    "llm_rag": "LLM + RAG",
    "llm_rag_static": "LLM + RAG + Static",
}


class AgentStep(BaseModel):
    step: int
    action: Literal["final", "request_context", "invalid_response", "no_action"]
    query: str | None = None
    must_final: bool = False
    retrieved: list[str] = Field(default_factory=list)
    raw_excerpt: str = ""
    error: str | None = None
    duration_ms: float = 0.0


class AgentTrace(BaseModel):
    provider: str
    model: str | None = None
    max_steps: int = 3
    steps: list[AgentStep] = Field(default_factory=list)
    stopped_reason: str = "final"

    @property
    def steps_used(self) -> int:
        return len(self.steps)

    @property
    def context_requests(self) -> int:
        return sum(1 for step in self.steps if step.action == "request_context")


class ReviewMetrics(BaseModel):
    latency_ms: float = 0.0
    indexing_ms: float = 0.0
    static_ms: float = 0.0
    retrieval_ms: float = 0.0
    llm_ms: float = 0.0
    validation_ms: float = 0.0
    retrieved_chunks: int = 0


class ReviewSummary(BaseModel):
    total_comments: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    by_category: dict[str, int] = Field(default_factory=dict)
    by_source: dict[str, int] = Field(default_factory=dict)
    static_warnings: int = 0
    files_changed: int = 0
    added_lines: int = 0
    agent_steps: int = 0


class ReviewResult(BaseModel):
    review_id: str | None = None
    repo_full_name: str
    repository_url: str | None = None
    pull_number: int | None = None
    pull_title: str = ""
    pull_url: str | None = None
    mode: ReviewMode = "llm_rag_static"
    provider: str = "offline"
    model: str | None = None
    diff: PullRequestDiff
    comments: list[ReviewComment] = Field(default_factory=list)
    static_findings: list[StaticFinding] = Field(default_factory=list)
    static_errors: list[str] = Field(default_factory=list)
    validation: ValidationReport = Field(default_factory=ValidationReport)
    agent: AgentTrace = Field(default_factory=lambda: AgentTrace(provider="offline"))
    retrieved_context: list[ContextChunk] = Field(default_factory=list)
    metrics: ReviewMetrics = Field(default_factory=ReviewMetrics)
    summary: ReviewSummary = Field(default_factory=ReviewSummary)
    created_at: str = Field(default_factory=utc_now)


# ---------------------------------------------------------------------------
# API-facing records
# ---------------------------------------------------------------------------


class UserRecord(BaseModel):
    id: int
    email: str
    created_at: str


class RepoRecord(BaseModel):
    id: int
    url: str
    owner: str
    name: str
    full_name: str
    default_branch: str = "main"
    private: bool = False
    description: str | None = None
    html_url: str | None = None
    source: str = "github"
    created_at: str


class PullSummary(BaseModel):
    number: int
    title: str
    author: str
    state: str
    url: str | None = None
    head_sha: str = ""
    base_ref: str = ""
    head_ref: str = ""
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class ReviewRecord(BaseModel):
    review_id: str
    repo_full_name: str
    pull_number: int | None = None
    pull_title: str = ""
    mode: str
    provider: str
    created_at: str
    comments_count: int = 0
    latency_ms: float = 0.0
    critical: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def stable_id(*parts: Any, length: int = 16) -> str:
    digest = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8"), usedforsecurity=False).hexdigest()
    return digest[:length]


def comment_fingerprint(comment: RawComment) -> str:
    normalized_title = re.sub(r"[^a-z0-9]+", " ", comment.title.lower()).strip()
    return f"{comment.file_path}|{comment.line}|{comment.category}|{normalized_title}"


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
