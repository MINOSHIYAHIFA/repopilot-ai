"""LLM provider interface, review-task view and decision parsing."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal

from ..models import ContextChunk, PullRequestDiff, ReviewConfig, StaticFinding


@dataclass
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass
class ReviewTask:
    """Structured task passed to providers alongside rendered chat messages."""

    title: str
    description: str
    repo_full_name: str
    diff: PullRequestDiff
    config: ReviewConfig
    static_findings: list[StaticFinding] = field(default_factory=list)
    context: list[ContextChunk] = field(default_factory=list)
    context_requests: list[str] = field(default_factory=list)


@dataclass
class AgentDecision:
    action: Literal["final", "request_context"]
    query: str | None = None
    comments: Any = field(default_factory=list)
    rationale: str = ""


class DecisionParseError(ValueError):
    """Raised when a model response is not a valid agent decision."""


class LLMProvider(ABC):
    name: str = "base"
    model: str | None = None

    @abstractmethod
    def complete(
        self,
        messages: list[ChatMessage],
        task: ReviewTask,
        *,
        step: int,
        must_final: bool,
    ) -> str:
        """Return a JSON-serialized ``AgentDecision`` (or raise a provider error)."""


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response, tolerating fences."""

    if not isinstance(text, str):
        raise DecisionParseError("model response is not text")
    stripped = text.strip()
    if not stripped:
        raise DecisionParseError("model returned an empty response")
    fenced = stripped
    if fenced.startswith("```"):
        lines = fenced.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        fenced = "\n".join(lines).strip()
    try:
        parsed = json.loads(fenced)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise DecisionParseError("response does not contain a JSON object")


def parse_decision(raw: str) -> AgentDecision:
    parsed = extract_json_object(raw)
    raw_action = str(parsed.get("action", "")).strip().lower().replace("-", "_")
    if not raw_action:
        if "query" in parsed and "comments" not in parsed:
            raw_action = "request_context"
        elif "comments" in parsed:
            raw_action = "final"
    if raw_action in {"request_context", "request", "retrieve", "retrieve_context", "context", "tool"}:
        query = parsed.get("query") or parsed.get("request") or parsed.get("arguments")
        if isinstance(query, dict):
            query = query.get("query") or query.get("question")
        if not isinstance(query, str) or not query.strip():
            raise DecisionParseError("request_context response requires a non-empty query string")
        return AgentDecision(action="request_context", query=query.strip()[:1000])
    if raw_action in {"final", "finalize", "answer", "review", "finish"}:
        comments = parsed.get("comments", [])
        if isinstance(comments, dict):
            comments = [comments]
        if comments is None:
            comments = []
        rationale = parsed.get("rationale") or parsed.get("summary") or ""
        return AgentDecision(
            action="final",
            comments=comments,
            rationale=str(rationale)[:1000],
        )
    raise DecisionParseError("response must use action 'final' or 'request_context'")


class ProviderError(RuntimeError):
    """Raised when an external LLM provider fails or times out."""
