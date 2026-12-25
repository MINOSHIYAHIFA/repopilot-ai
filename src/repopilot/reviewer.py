"""Review engine: retrieval, static signals, bounded agent loop and validation."""

from __future__ import annotations

import hashlib
import time
from typing import Any, Mapping

from .embeddings import Embedder
from .indexing import changed_chunk_ids, chunk_repository, iter_python_files
from .llm import (
    ChatMessage,
    DecisionParseError,
    LLMProvider,
    ProviderError,
    ReviewTask,
    parse_decision,
)
from .llm.prompts import SYSTEM_PROMPT, build_followup_prompt, build_initial_prompt
from .models import (
    MODE_LABELS,
    AgentStep,
    AgentTrace,
    ContextChunk,
    PullRequestDiff,
    ReviewComment,
    ReviewConfig,
    ReviewMetrics,
    ReviewResult,
    ReviewSummary,
    StaticFinding,
    utc_now,
)
from .rag import Retriever, build_retrieval_query
from .static_analysis import StaticAnalyzer
from .validation import validate_comments
from .vector_store import VectorStore

MAX_AGENT_STEPS = 3  # hard upper bound for the bounded agentic loop


def snapshot_id_for(files: Mapping[str, str], salt: str = "") -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    digest.update(salt.encode("utf-8"))
    for path in sorted(files):
        digest.update(path.encode("utf-8", errors="ignore"))
        digest.update(b"\0")
        digest.update(files[path].encode("utf-8", errors="ignore"))
        digest.update(b"\0")
    return "snap-" + digest.hexdigest()[:24]


def _raw_excerpt(raw: Any, limit: int = 450) -> str:
    text = raw if isinstance(raw, str) else str(raw)
    text = " ".join(text.split())
    return text[:limit]


class ReviewEngine:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        embedder: Embedder,
        vector_store: VectorStore,
        static_analyzer: StaticAnalyzer | None = None,
    ) -> None:
        self.provider = provider
        self.retriever = Retriever(embedder, vector_store)
        self.static_analyzer = static_analyzer or StaticAnalyzer()

    def review(
        self,
        *,
        repo_full_name: str,
        diff: PullRequestDiff,
        files: Mapping[str, str],
        mode: str = "llm_rag_static",
        title: str = "",
        description: str = "",
        pull_number: int | None = None,
        pull_title: str = "",
        pull_url: str | None = None,
        repository_url: str | None = None,
        snapshot_id: str | None = None,
        max_steps: int = MAX_AGENT_STEPS,
        initial_top_k: int = 4,
        followup_top_k: int = 3,
    ) -> ReviewResult:
        started = time.perf_counter()
        if mode not in MODE_LABELS:
            raise ValueError(f"Unknown review mode: {mode!r}")
        bounded_steps = max(1, min(int(max_steps), MAX_AGENT_STEPS))
        config = ReviewConfig(
            mode=mode,  # type: ignore[arg-type]
            max_steps=bounded_steps,
            initial_top_k=max(1, int(initial_top_k)),
            followup_top_k=max(1, int(followup_top_k)),
        )
        metrics = ReviewMetrics()
        snapshot = snapshot_id or snapshot_id_for(files, salt=repo_full_name)

        # ------------------------------------------------------------------
        # Static analysis (Module 4)
        # ------------------------------------------------------------------
        static_findings: list[StaticFinding] = []
        static_errors: list[str] = []
        if config.use_static:
            static_started = time.perf_counter()
            static_result = self.static_analyzer.analyze(files, diff)
            metrics.static_ms = round((time.perf_counter() - static_started) * 1000, 3)
            static_findings = static_result.findings
            static_errors = static_result.errors

        # ------------------------------------------------------------------
        # Repository indexing and initial RAG retrieval (Modules 2 + 3)
        # ------------------------------------------------------------------
        context: list[ContextChunk] = []
        excluded_ids: set[str] = set()
        if config.use_rag:
            index_started = time.perf_counter()
            self.retriever.index_repository(snapshot, files)
            chunks_for_overlap, _ = chunk_repository(iter_python_files(files))
            excluded_ids = changed_chunk_ids(chunks_for_overlap, diff.files)
            metrics.indexing_ms = round((time.perf_counter() - index_started) * 1000, 3)

            query = build_retrieval_query(diff, title=title or pull_title, description=description)
            if query.strip():
                retrieval_started = time.perf_counter()
                context = self.retriever.search(
                    snapshot,
                    query,
                    top_k=config.initial_top_k,
                    exclude_ids=excluded_ids,
                )
                metrics.retrieval_ms += round((time.perf_counter() - retrieval_started) * 1000, 3)

        # ------------------------------------------------------------------
        # Agentic LLM review (Module 5)
        # ------------------------------------------------------------------
        raw_comments: Any = []
        steps: list[AgentStep] = []
        stopped_reason = "static_only"
        task = ReviewTask(
            title=title or pull_title,
            description=description,
            repo_full_name=repo_full_name,
            diff=diff,
            config=config,
            static_findings=static_findings,
            context=list(context),
            context_requests=[],
        )

        if config.use_llm:
            stopped_reason = "max_steps_exhausted"
            allow_context_requests = config.use_rag
            messages: list[ChatMessage] = [
                ChatMessage(role="system", content=SYSTEM_PROMPT),
                ChatMessage(role="user", content=build_initial_prompt(task)),
            ]
            seen_context_ids = {chunk.id for chunk in task.context}

            for step in range(1, config.max_steps + 1):
                must_final = step == config.max_steps or not allow_context_requests
                step_started = time.perf_counter()
                try:
                    raw = self.provider.complete(
                        messages, task, step=step, must_final=must_final
                    )
                except ProviderError as exc:
                    metrics.llm_ms += round((time.perf_counter() - step_started) * 1000, 3)
                    steps.append(
                        AgentStep(
                            step=step,
                            action="invalid_response",
                            must_final=must_final,
                            error=str(exc)[:500],
                            duration_ms=round((time.perf_counter() - step_started) * 1000, 3),
                        )
                    )
                    stopped_reason = "provider_error"
                    break
                metrics.llm_ms += round((time.perf_counter() - step_started) * 1000, 3)
                step_elapsed = round((time.perf_counter() - step_started) * 1000, 3)

                try:
                    decision = parse_decision(raw)
                except DecisionParseError as exc:
                    steps.append(
                        AgentStep(
                            step=step,
                            action="invalid_response",
                            must_final=must_final,
                            raw_excerpt=_raw_excerpt(raw),
                            error=str(exc)[:300],
                            duration_ms=step_elapsed,
                        )
                    )
                    stopped_reason = "invalid_response"
                    break

                if decision.action == "request_context":
                    if not allow_context_requests or must_final:
                        if not allow_context_requests:
                            reason = (
                                "Context was requested but RAG is disabled in this mode; "
                                "the model must answer with action='final'."
                            )
                            stop_reason = "context_unavailable"
                        else:
                            reason = (
                                "Context requested on the final step; the model must answer "
                                "with action='final'."
                            )
                            stop_reason = "step_budget_exhausted"
                        steps.append(
                            AgentStep(
                                step=step,
                                action="no_action",
                                query=decision.query,
                                must_final=must_final,
                                raw_excerpt=_raw_excerpt(raw),
                                error=reason,
                                duration_ms=step_elapsed,
                            )
                        )
                        stopped_reason = stop_reason
                        break

                    query = decision.query or ""
                    retrieval_started = time.perf_counter()
                    new_chunks = self.retriever.search(
                        snapshot,
                        query,
                        top_k=config.followup_top_k,
                        exclude_ids=excluded_ids | seen_context_ids,
                    )
                    metrics.retrieval_ms += round((time.perf_counter() - retrieval_started) * 1000, 3)
                    start_index = len(task.context)
                    for chunk in new_chunks:
                        if chunk.id not in seen_context_ids:
                            seen_context_ids.add(chunk.id)
                            task.context.append(chunk)
                    task.context_requests.append(query)
                    steps.append(
                        AgentStep(
                            step=step,
                            action="request_context",
                            query=query,
                            must_final=must_final,
                            retrieved=[
                                f"{c.file_path}:{c.start_line}-{c.end_line} {c.qualname}"
                                for c in new_chunks
                            ],
                            raw_excerpt=_raw_excerpt(raw),
                            duration_ms=step_elapsed,
                        )
                    )
                    next_step = step + 1
                    messages.append(ChatMessage(role="assistant", content=raw))
                    messages.append(
                        ChatMessage(
                            role="user",
                            content=build_followup_prompt(
                                step=next_step,
                                max_steps=config.max_steps,
                                query=query,
                                new_chunks=new_chunks,
                                start_index=start_index,
                                must_final=next_step >= config.max_steps,
                            ),
                        )
                    )
                    stopped_reason = "max_steps_exhausted"
                    continue

                # decision.action == "final"
                raw_comments = decision.comments
                steps.append(
                    AgentStep(
                        step=step,
                        action="final",
                        must_final=must_final,
                        raw_excerpt=_raw_excerpt(raw),
                        duration_ms=step_elapsed,
                    )
                )
                stopped_reason = "final"
                break

        # ------------------------------------------------------------------
        # Validation, scope anchoring, evidence and deduplication (Module 6A)
        # ------------------------------------------------------------------
        validation_started = time.perf_counter()
        comments, validation = validate_comments(
            raw_comments if config.use_llm else [],
            diff,
            static_findings=static_findings if config.use_static else [],
        )
        metrics.validation_ms = round((time.perf_counter() - validation_started) * 1000, 3)
        metrics.retrieved_chunks = len(task.context) if config.use_rag else 0
        metrics.latency_ms = round((time.perf_counter() - started) * 1000, 3)

        provider_name = self.provider.name if config.use_llm else "static-only"
        model = self.provider.model if config.use_llm else None
        trace = AgentTrace(
            provider=provider_name,
            model=model,
            max_steps=config.max_steps,
            steps=steps,
            stopped_reason=stopped_reason,
        )
        summary = _build_summary(
            comments=comments,
            static_findings=static_findings,
            diff=diff,
            agent_steps=len(steps),
        )
        return ReviewResult(
            repo_full_name=repo_full_name,
            repository_url=repository_url,
            pull_number=pull_number,
            pull_title=pull_title or title,
            pull_url=pull_url,
            mode=config.mode,
            provider=provider_name,
            model=model,
            diff=diff,
            comments=comments,
            static_findings=static_findings,
            static_errors=static_errors,
            validation=validation,
            agent=trace,
            retrieved_context=task.context if config.use_rag else [],
            metrics=metrics,
            summary=summary,
            created_at=utc_now(),
        )


def _build_summary(
    *,
    comments: list[ReviewComment],
    static_findings: list[StaticFinding],
    diff: PullRequestDiff,
    agent_steps: int,
) -> ReviewSummary:
    by_severity: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for comment in comments:
        by_severity[comment.severity] = by_severity.get(comment.severity, 0) + 1
        by_category[comment.category] = by_category.get(comment.category, 0) + 1
        by_source[comment.source] = by_source.get(comment.source, 0) + 1
    return ReviewSummary(
        total_comments=len(comments),
        by_severity=by_severity,
        by_category=by_category,
        by_source=by_source,
        static_warnings=len(static_findings),
        files_changed=len(diff.active_files()),
        added_lines=diff.added_line_count,
        agent_steps=agent_steps,
    )
