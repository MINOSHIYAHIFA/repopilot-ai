from __future__ import annotations

import json

import pytest

from repopilot.config import Settings
from repopilot.diff_parser import build_unified_diff, parse_unified_diff
from repopilot.embeddings import HashingEmbedder
from repopilot.factory import build_engine
from repopilot.llm import LLMProvider, ProviderError
from repopilot.models import StaticAnalysisResult, StaticFinding
from repopilot.reviewer import MAX_AGENT_STEPS, ReviewEngine, snapshot_id_for
from repopilot.vector_store import SQLiteVectorStore

BASE_FILES = {
    "pkg/service.py": "def create_note(store, title, body, *, pinned=False):\n    return None\n",
    "pkg/helpers.py": "def helper(value):\n    return value\n",
    "pkg/formatting.py": "def format_title(title):\n    return title.strip().title()\n",
}
HEAD_FILES = {
    **BASE_FILES,
    "app/main.py": (
        "from pkg.service import create_note\n"
        "\n"
        "def run(store):\n"
        "    value = helper(store)\n"
        "    create_note(store, 't', 'b', source='import')\n"
        "    return value\n"
    ),
}


def _diff():
    return parse_unified_diff(build_unified_diff(BASE_FILES, HEAD_FILES))


def raw_comment(**overrides):
    base = {
        "file_path": "app/main.py",
        "line": 5,
        "severity": "high",
        "category": "bug",
        "title": "Unexpected source keyword",
        "body": "create_note does not accept a source keyword argument, so this call raises TypeError.",
        "suggestion": "Remove the source keyword argument.",
        "evidence": ["app/main.py:5 passes source='import'"],
        "confidence": 0.9,
    }
    base.update(overrides)
    return base


class ScriptedProvider(LLMProvider):
    name = "scripted"
    model = "scripted-v1"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, messages, task, *, step, must_final):
        self.calls.append(
            {
                "step": step,
                "must_final": must_final,
                "messages": [message.content for message in messages],
                "context_ids": [chunk.id for chunk in task.context],
                "context_requests": list(task.context_requests),
                "static_findings": len(task.static_findings),
            }
        )
        index = len(self.calls) - 1
        item = self.responses[min(index, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(messages, task, step=step, must_final=must_final)
        return item


class FakeStaticAnalyzer:
    def __init__(self, findings=None, errors=None):
        self.findings = list(findings or [])
        self.errors = list(errors or [])
        self.calls = 0

    def analyze(self, files, diff, allowed_lines=None):
        self.calls += 1
        return StaticAnalysisResult(
            findings=list(self.findings),
            errors=list(self.errors),
            tools=["ruff"] if self.findings else [],
            duration_ms=0.1,
        )


def make_engine(provider, *, static_findings=None):
    store = SQLiteVectorStore(":memory:")
    return ReviewEngine(
        provider=provider,
        embedder=HashingEmbedder(dimension=64),
        vector_store=store,
        static_analyzer=FakeStaticAnalyzer(static_findings),
    )


def run_review(engine, **overrides):
    params = {
        "repo_full_name": "acme/demo",
        "diff": _diff(),
        "files": HEAD_FILES,
        "mode": "llm_rag",
        "title": "Add caller",
        "description": "Adds a caller module.",
        "pull_number": 3,
        "pull_title": "Add caller",
        "max_steps": 3,
        "initial_top_k": 4,
        "followup_top_k": 3,
    }
    params.update(overrides)
    return engine.review(**params)


# ---------------------------------------------------------------------------
# Bounded agent loop
# ---------------------------------------------------------------------------


def test_agent_loop_is_hard_bounded_to_three_steps():
    provider = ScriptedProvider(['{"action": "request_context", "query": "def helper definition"}'])
    engine = make_engine(provider)

    result = run_review(engine, max_steps=10)

    assert MAX_AGENT_STEPS == 3
    assert len(provider.calls) == 3
    assert [call["step"] for call in provider.calls] == [1, 2, 3]
    assert [call["must_final"] for call in provider.calls] == [False, False, True]
    assert result.agent.max_steps == 3
    assert result.agent.steps_used == 3
    assert [step.action for step in result.agent.steps] == ["request_context", "request_context", "no_action"]
    assert result.agent.stopped_reason == "step_budget_exhausted"
    assert result.agent.steps[-1].must_final is True
    assert "final step" in (result.agent.steps[-1].error or "")
    assert result.comments == []


def test_agent_loop_must_final_on_last_step_and_no_step_numbering_gaps():
    # The provider returns a final answer on step 2 after one context request.
    def second_step_final(messages, task, *, step, must_final):
        return json.dumps({"action": "final", "comments": []})

    provider = ScriptedProvider(
        [
            '{"action": "request_context", "query": "def helper function definition"}',
            second_step_final,
            second_step_final,
        ]
    )
    engine = make_engine(provider)
    result = run_review(engine, max_steps=3)

    assert len(provider.calls) == 2
    assert provider.calls[0]["must_final"] is False
    assert provider.calls[1]["must_final"] is False  # step 2 of 3 still allows a request
    assert [step.step for step in result.agent.steps] == [1, 2]
    assert [step.action for step in result.agent.steps] == ["request_context", "final"]
    assert result.agent.stopped_reason == "final"


def test_context_request_retrieves_fresh_chunks_and_appends_followup_prompt():
    query = "def format_title function definition"
    provider = ScriptedProvider(
        [
            json.dumps({"action": "request_context", "query": query}),
            json.dumps({"action": "final", "comments": [raw_comment()]}),
        ]
    )
    engine = make_engine(provider)

    result = run_review(engine, mode="llm_rag", initial_top_k=2, followup_top_k=2, max_steps=2)

    assert len(provider.calls) == 2
    first, second = provider.calls
    assert first["must_final"] is False and second["must_final"] is True
    # Initial retrieval (top_k=2) found the callees of the changed code, not format_title.
    assert len(first["context_ids"]) == 2
    assert len(second["context_ids"]) == 3
    assert second["context_requests"] == [query]
    # A follow-up turn was appended: system, user, assistant(raw), user(prompt).
    assert len(second["messages"]) == 4
    assert second["messages"][2] == provider.responses[0]
    assert query in second["messages"][3]
    assert "pkg/formatting.py" in second["messages"][3]
    assert "[C3]" in second["messages"][3]  # new chunks continue the context numbering

    request_step, final_step = result.agent.steps
    assert request_step.action == "request_context"
    assert request_step.query == query
    assert request_step.retrieved and any(
        "pkg/formatting.py" in item and "format_title" in item for item in request_step.retrieved
    )
    assert final_step.action == "final" and final_step.must_final is True

    chunks = result.retrieved_context
    assert {chunk.file_path for chunk in chunks} == {
        "pkg/service.py",
        "pkg/helpers.py",
        "pkg/formatting.py",
    }
    assert chunks[0].rank == 1 and chunks[0].score >= chunks[1].score
    assert chunks[2].qualname == "format_title"
    assert result.metrics.retrieved_chunks == 3
    assert result.comments and result.comments[0].line == 5


def test_llm_only_never_retrieves_context_even_if_model_asks():
    provider = ScriptedProvider(['{"action": "request_context", "query": "def helper definition"}'])
    engine = make_engine(provider)

    result = run_review(engine, mode="llm_only")

    assert len(provider.calls) == 1
    assert provider.calls[0]["must_final"] is True
    assert provider.calls[0]["context_ids"] == []
    step = result.agent.steps[0]
    assert step.action == "no_action" and step.must_final is True
    assert "RAG is disabled" in (step.error or "")
    assert result.agent.stopped_reason == "context_unavailable"
    assert result.retrieved_context == []
    assert result.metrics.retrieved_chunks == 0
    assert result.metrics.indexing_ms == 0 and result.metrics.static_ms == 0


def test_invalid_json_response_stops_loop_and_is_traced():
    provider = ScriptedProvider(["I think the code looks fine!"])
    engine = make_engine(provider)

    result = run_review(engine, mode="llm_only")

    assert len(provider.calls) == 1
    assert result.agent.stopped_reason == "invalid_response"
    assert result.agent.steps_used == 1
    step = result.agent.steps[0]
    assert step.action == "invalid_response"
    assert step.raw_excerpt and "looks fine" in step.raw_excerpt
    assert step.error and "JSON" in step.error
    assert result.comments == []
    assert result.validation.total_generated == 0


def test_provider_error_stops_loop_and_is_traced():
    provider = ScriptedProvider([ProviderError("LLM is down")])
    engine = make_engine(provider)

    result = run_review(engine, mode="llm_only")

    assert len(provider.calls) == 1
    assert result.agent.stopped_reason == "provider_error"
    step = result.agent.steps[0]
    assert step.action == "invalid_response"
    assert step.error == "LLM is down"
    assert result.comments == []


def test_unknown_mode_is_rejected():
    engine = make_engine(ScriptedProvider(["{}"]))
    with pytest.raises(ValueError, match="Unknown review mode"):
        run_review(engine, mode="not_a_mode")


# ---------------------------------------------------------------------------
# Static-only mode and validation integration
# ---------------------------------------------------------------------------


def _finding(rule_id="F821", line=5, category="bug", severity="high", message="Undefined name `create_note`"):
    return StaticFinding(
        tool="ruff",
        rule_id=rule_id,
        message=message,
        file_path="app/main.py",
        line=line,
        severity=severity,
        category=category,
        confidence=0.95,
        end_line=None,
        more_info="https://docs.astral.sh/ruff/rules/",
    )


def test_static_only_skips_provider_and_retrieval():
    provider = ScriptedProvider([])
    engine = make_engine(provider, static_findings=[_finding()])

    result = run_review(engine, mode="static_only")

    assert provider.calls == []
    assert result.provider == "static-only" and result.model is None
    assert result.agent.steps == []
    assert result.agent.stopped_reason == "static_only"
    assert result.retrieved_context == []
    assert [comment.source for comment in result.comments] == ["static"]
    assert result.comments[0].rule_id == "F821"
    assert result.metrics.static_ms >= 0
    assert result.static_findings and result.summary.static_warnings == 1


def test_validation_dedupes_static_and_llm_results_and_counts_drops():
    provider = ScriptedProvider(
        [
            json.dumps(
                {
                    "action": "final",
                    "comments": [
                        raw_comment(),  # duplicate of static F821 on the same line/category
                        raw_comment(
                            line=6,
                            title="Return can be simplified",
                            category="style",
                            severity="low",
                            body="The temporary variable is returned immediately and can be inlined.",
                            suggestion="Return helper(store) directly.",
                            evidence=["app/main.py:6 returns value directly"],
                        ),
                        raw_comment(line=99),  # outside the diff
                        raw_comment(line=4, title="Missing evidence", evidence=[]),
                        {"bad": "shape"},
                    ],
                }
            )
        ]
    )
    findings = [
        _finding(),
        _finding(
            rule_id="F401",
            line=4,
            category="style",
            severity="low",
            message="Unused import",
        ),
    ]
    engine = make_engine(provider, static_findings=findings)

    result = run_review(engine, mode="llm_rag_static")

    # The provider sees the static findings in its task.
    assert provider.calls[0]["static_findings"] == 2
    assert result.agent.steps_used == 1

    comments = result.comments
    assert [(c.source, c.rule_id) for c in comments] == [
        ("static", "F821"),
        ("static", "F401"),
        ("llm", None),
    ]
    merged = comments[0]
    assert merged.file_path == "app/main.py" and merged.line == 5
    assert merged.title.startswith("F821: ")
    assert merged.category == "bug" and merged.severity == "high"
    assert "app/main.py:5 passes source='import'" in merged.evidence
    assert any("ruff F821" in item for item in merged.evidence)
    assert merged.confidence == 0.95

    style = comments[2]
    assert style.line == 6 and style.category == "style" and style.severity == "low"

    report = result.validation
    assert report.total_generated == 7  # 5 LLM + 2 static
    assert report.schema_valid == 6
    assert report.dropped_invalid == 1
    assert report.dropped_out_of_scope == 1
    assert report.dropped_no_evidence == 1
    assert report.dropped_duplicate == 1
    assert report.merged_evidence == 1
    assert report.retained == 3
    reasons = {drop.reason for drop in report.drops}
    assert reasons == {"invalid_schema", "out_of_scope", "no_evidence", "duplicate"}

    # Summary reflects retained comments only.
    assert result.summary.total_comments == 3
    assert result.summary.by_source == {"static": 2, "llm": 1}
    assert result.summary.by_severity == {"high": 1, "low": 2}
    assert result.summary.agent_steps == 1
    assert result.summary.added_lines == 6
    assert result.summary.files_changed == 1 or result.summary.files_changed >= 1


def test_final_step_invalid_request_still_stops_cleanly():
    # On the last allowed step, a request for context is not honoured.
    provider = ScriptedProvider(['{"action": "request_context", "query": "def create_note"}'])
    engine = make_engine(provider)
    result = run_review(engine, mode="llm_rag", max_steps=1)
    assert len(provider.calls) == 1
    assert provider.calls[0]["must_final"] is True
    assert result.agent.steps[0].action == "no_action"
    assert "final step" in (result.agent.steps[0].error or "")
    assert result.agent.stopped_reason == "step_budget_exhausted"


# ---------------------------------------------------------------------------
# Snapshot ids and factory wiring
# ---------------------------------------------------------------------------


def test_snapshot_id_is_stable_and_sensitive_to_content_and_salt():
    first = snapshot_id_for(HEAD_FILES, salt="repo")
    assert first.startswith("snap-") and len(first) == len("snap-") + 24
    assert first == snapshot_id_for(dict(reversed(list(HEAD_FILES.items()))), salt="repo")
    assert first != snapshot_id_for(HEAD_FILES, salt="other")
    changed = {**HEAD_FILES, "app/main.py": HEAD_FILES["app/main.py"] + "# changed\n"}
    assert first != snapshot_id_for(changed, salt="repo")


def test_build_engine_wires_offline_components(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", reports_dir=tmp_path / "reports")
    engine = build_engine(settings, in_memory=True)
    assert isinstance(engine, ReviewEngine)
    assert engine.provider.name == "offline"
    assert engine.retriever.vector_store.name == "sqlite"
    assert (tmp_path / "data" / "vectors").is_dir()
