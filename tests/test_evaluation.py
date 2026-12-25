from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from repopilot.config import PROJECT_ROOT, Settings
from repopilot.diff_parser import build_unified_diff
from repopilot.evaluation import (
    CONFIG_ORDER,
    BenchmarkCase,
    BenchmarkDataset,
    BenchmarkError,
    CaseEval,
    ExpectedFinding,
    MatchingConfig,
    aggregate_config,
    evaluate_case,
    grouped_bar_chart_svg,
    load_dataset,
    render_markdown_report,
    run_benchmark,
    write_reports,
)
from repopilot.llm import ProviderError
from repopilot.models import (
    AgentStep,
    AgentTrace,
    ContextChunk,
    PullRequestDiff,
    ReviewComment,
    ReviewMetrics,
    ReviewResult,
    ValidationReport,
)


def label(label_id: str, line: int, *, file_path: str = "app/mod.py", category: str = "bug", **extra) -> ExpectedFinding:
    return ExpectedFinding(
        id=label_id,
        file_path=file_path,
        line=line,
        category=category,
        severity=extra.pop("severity", "medium"),
        title=extra.pop("title", f"Expected issue {label_id}"),
        **extra,
    )


def comment(
    file_path: str,
    line: int,
    *,
    category: str = "bug",
    severity: str = "medium",
    source: str = "llm",
    title: str | None = None,
    cid: str | None = None,
) -> ReviewComment:
    return ReviewComment(
        id=cid or f"{source}-{file_path}-{line}-{category}-{title or 'issue'}",
        file_path=file_path,
        line=line,
        severity=severity,
        category=category,
        title=title or f"Predicted issue at {file_path}:{line}",
        body="A sufficiently detailed explanation of the problem.",
        suggestion="Apply the fix.",
        evidence=[f"{file_path}:{line} shows the problem"],
        confidence=0.9,
        source=source,
    )


def make_result(
    comments: list[ReviewComment],
    *,
    latency_ms: float = 12.5,
    steps: int = 1,
    context_requests: int = 0,
    retrieved_chunks: int = 0,
    validation: ValidationReport | None = None,
) -> ReviewResult:
    agent_steps = [
        AgentStep(step=index + 1, action="request_context" if index < context_requests else "final")
        for index in range(max(steps, context_requests))
    ]
    return ReviewResult(
        repo_full_name="acme/demo",
        mode="llm_rag",
        provider="scripted",
        diff=PullRequestDiff(),
        comments=comments,
        static_findings=[],
        validation=validation or ValidationReport(),
        agent=AgentTrace(provider="scripted", steps=agent_steps, stopped_reason="final"),
        retrieved_context=[
            ContextChunk(
                id=f"chunk-{index}",
                file_path="pkg/ref.py",
                name=f"ref_{index}",
                qualname=f"ref_{index}",
                chunk_type="function",
                start_line=1,
                end_line=2,
                source="def ref():\n    return None",
                score=0.5,
                rank=index + 1,
            )
            for index in range(retrieved_chunks)
        ],
        metrics=ReviewMetrics(latency_ms=latency_ms, retrieved_chunks=retrieved_chunks),
    )


def make_case(case_id: str, expected: list[ExpectedFinding], *, source: str = "injected") -> BenchmarkCase:
    return BenchmarkCase(
        id=case_id,
        project="mini",
        source=source,
        title="Test case",
        description="Tiny case for unit tests.",
        base_files={},
        head_files={"app/mod.py": "x = 1\n"},
        diff="--- a/app/mod.py\n+++ b/app/mod.py\n@@ -1 +1 @@\n-x = 0\n+x = 1\n",
        expected=expected,
    )


# ---------------------------------------------------------------------------
# Dataset loading
# ---------------------------------------------------------------------------


def test_checked_in_dataset_is_well_formed():
    dataset = load_dataset(PROJECT_ROOT / "benchmarks" / "dataset.json")
    assert dataset.name == "repopilot-curated-benchmark-v1"
    assert dataset.matching.line_tolerance == 1
    assert len(dataset.cases) == 16
    assert sum(1 for case in dataset.cases if case.source == "injected") == 11
    assert sum(1 for case in dataset.cases if case.source == "hand_labelled") == 5
    assert sum(len(case.expected) for case in dataset.cases) == 16
    ids = [case.id for case in dataset.cases]
    assert len(ids) == len(set(ids))
    label_ids = [item.id for case in dataset.cases for item in case.expected]
    assert len(label_ids) == len(set(label_ids))
    assert {case.project for case in dataset.cases} == {"tasklite", "miniblog", "shopapi"}
    for case in dataset.cases:
        assert case.diff.strip()
        assert case.head_files
        for item in case.expected:
            assert item.file_path in case.head_files
            assert item.rationale.strip()


def test_load_dataset_rejects_missing_and_invalid_files(tmp_path):
    with pytest.raises(BenchmarkError, match="not found"):
        load_dataset(tmp_path / "missing.json")

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(BenchmarkError, match="invalid"):
        load_dataset(bad)

    def write(payload: dict) -> Path:
        path = tmp_path / "dataset.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    valid_case = {
        "id": "c1",
        "project": "mini",
        "source": "injected",
        "title": "t",
        "base_files": {},
        "head_files": {"a.py": "x = 1\n"},
        "diff": "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x = 0\n+x = 1\n",
        "expected": [
            {
                "id": "e1",
                "file_path": "a.py",
                "line": 1,
                "category": "bug",
                "severity": "medium",
                "title": "Issue",
            }
        ],
    }
    valid = {"name": "test", "cases": [valid_case]}
    assert len(load_dataset(write(valid)).cases) == 1

    with pytest.raises(BenchmarkError, match="no cases"):
        load_dataset(write({"name": "empty", "cases": []}))
    with pytest.raises(BenchmarkError, match="Duplicate benchmark case id"):
        load_dataset(write({**valid, "cases": [valid_case, valid_case]}))

    no_expected = {**valid_case, "expected": []}
    with pytest.raises(BenchmarkError, match="no expected findings"):
        load_dataset(write({**valid, "cases": [no_expected]}))

    empty_diff = {**valid_case, "diff": ""}
    with pytest.raises(BenchmarkError, match="empty diff"):
        load_dataset(write({**valid, "cases": [empty_diff]}))

    no_head = {**valid_case, "head_files": {}}
    with pytest.raises(BenchmarkError, match="no head files"):
        load_dataset(write({**valid, "cases": [no_head]}))


# ---------------------------------------------------------------------------
# Matching and per-case metrics
# ---------------------------------------------------------------------------


def test_evaluate_case_matches_same_file_category_and_line_tolerance():
    case = make_case(
        "case-1",
        [
            label("exact", 10, file_path="a.py", category="bug"),
            label("near", 20, file_path="b.py", category="security"),
            label("missed", 30, file_path="a.py", category="style"),
        ],
    )
    result = make_result(
        [
            comment("a.py", 10, category="bug"),
            comment("b.py", 21, category="security"),  # within +1 tolerance
            comment("a.py", 40, category="bug"),  # right file/category, too far -> FP
            comment("b.py", 20, category="bug"),  # same line, wrong category -> FP
            comment("c.py", 30, category="style"),  # same line/category, wrong file -> FP
        ],
        latency_ms=20.0,
        steps=2,
        context_requests=1,
        retrieved_chunks=3,
        validation=ValidationReport(
            dropped_invalid=1,
            dropped_out_of_scope=2,
            dropped_no_evidence=3,
            dropped_duplicate=4,
        ),
    )
    result.static_findings = []

    evaluation = evaluate_case(case=case, result=result, config="llm_rag", matching=MatchingConfig())

    assert evaluation.case_id == "case-1"
    assert evaluation.config == "llm_rag"
    assert evaluation.source == "injected"
    assert (evaluation.tp, evaluation.fp, evaluation.fn) == (2, 3, 1)
    assert evaluation.precision == pytest.approx(0.4)
    assert evaluation.recall == pytest.approx(2 / 3, abs=1e-6)
    assert evaluation.latency_ms == 20.0
    assert evaluation.agent_steps == 2
    assert evaluation.context_requests == 1
    assert evaluation.retrieved_chunks == 3
    assert evaluation.stopped_reason == "final"
    assert (evaluation.dropped_invalid, evaluation.dropped_out_of_scope) == (1, 2)
    assert (evaluation.dropped_no_evidence, evaluation.dropped_duplicate) == (3, 4)
    assert len(evaluation.predictions) == 5

    assert {match.expected_id for match in evaluation.matches} == {"exact", "near"}
    near = next(match for match in evaluation.matches if match.expected_id == "near")
    assert near.expected_line == 20 and near.predicted_line == 21 and near.line_distance == 1
    assert [item.title for item in evaluation.false_negatives] == ["Expected issue missed"]
    assert len(evaluation.false_positives) == 3
    assert {item.file_path for item in evaluation.false_positives} == {"a.py", "b.py", "c.py"}
    assert evaluation.false_negatives[0].id == "missed"


def test_evaluate_case_matching_is_one_to_one_and_prefers_closest_pairs():
    labels = [label("e1", 10), label("e2", 11)]
    predictions = [comment("app/mod.py", 10), comment("app/mod.py", 11)]
    result = make_result(predictions)
    evaluation = evaluate_case(
        case=make_case("one-to-one", labels), result=result, config="llm_rag", matching=MatchingConfig()
    )
    assert (evaluation.tp, evaluation.fp, evaluation.fn) == (2, 0, 0)
    assert {match.expected_id for match in evaluation.matches} == {"e1", "e2"}

    # Two labels compete for one prediction: the nearest label wins and the
    # other label is a false negative; the second prediction is a false positive.
    labels = [label("e1", 10), label("e2", 12)]
    predictions = [comment("app/mod.py", 11), comment("app/mod.py", 40)]
    evaluation = evaluate_case(
        case=make_case("greedy", labels),
        result=make_result(predictions),
        config="llm_rag",
        matching=MatchingConfig(),
    )
    assert (evaluation.tp, evaluation.fp, evaluation.fn) == (1, 1, 1)
    assert evaluation.matches[0].expected_id == "e1"
    assert evaluation.false_negatives[0].id == "e2"
    assert evaluation.false_positives[0].line == 40

    # Zero tolerance only accepts exact lines.
    predictions = [comment("app/mod.py", 11)]
    evaluation = evaluate_case(
        case=make_case("exact-only", [label("e1", 10)]),
        result=make_result(predictions),
        config="llm_rag",
        matching=MatchingConfig(line_tolerance=0),
    )
    assert (evaluation.tp, evaluation.fp, evaluation.fn) == (0, 1, 1)
    assert evaluation.precision == 0.0 and evaluation.recall == 0.0


def test_evaluate_case_optional_matching_flags_and_empty_sets():
    case = make_case("loose", [label("e1", 10, file_path="a.py", category="security")])
    result = make_result([comment("b.py", 11, category="bug")])

    strict = evaluate_case(case=case, result=result, config="llm_rag", matching=MatchingConfig())
    assert (strict.tp, strict.fp, strict.fn) == (0, 1, 1)

    loose = evaluate_case(
        case=case,
        result=result,
        config="llm_rag",
        matching=MatchingConfig(require_same_file=False, require_same_category=False),
    )
    assert (loose.tp, loose.fp, loose.fn) == (1, 0, 0)
    assert loose.precision == 1.0 and loose.recall == 1.0

    empty = evaluate_case(
        case=make_case("empty-result", [label("e1", 10)]),
        result=make_result([], latency_ms=3.0),
        config="static_only",
        matching=MatchingConfig(),
    )
    assert (empty.tp, empty.fp, empty.fn) == (0, 0, 1)
    assert empty.precision == 0.0 and empty.recall == 0.0
    assert empty.predictions == [] and empty.matches == []


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _case_eval(
    tp: int,
    fp: int,
    fn: int,
    latency: float,
    *,
    source: str = "injected",
    config: str = "llm_rag",
    agent_steps: int = 1,
    context_requests: int = 0,
    retrieved_chunks: int = 0,
    **counts: int,
) -> CaseEval:
    return CaseEval(
        case_id=f"c-{source}-{latency}",
        project="mini",
        source=source,
        config=config,
        tp=tp,
        fp=fp,
        fn=fn,
        precision=0.0,
        recall=0.0,
        latency_ms=latency,
        agent_steps=agent_steps,
        context_requests=context_requests,
        retrieved_chunks=retrieved_chunks,
        **counts,
    )


def test_aggregate_config_computes_metrics_slices_and_latency_percentiles():
    cases = [
        _case_eval(3, 0, 1, 10.0, agent_steps=1, retrieved_chunks=4, dropped_invalid=1, dropped_duplicate=2),
        _case_eval(
            2,
            1,
            0,
            20.0,
            agent_steps=3,
            context_requests=2,
            retrieved_chunks=5,
            dropped_out_of_scope=1,
        ),
        _case_eval(
            0,
            0,
            2,
            30.0,
            source="hand_labelled",
            agent_steps=2,
            context_requests=1,
            dropped_no_evidence=1,
        ),
        _case_eval(1, 1, 0, 40.0, source="hand_labelled", agent_steps=0, retrieved_chunks=3),
    ]

    metrics = aggregate_config("llm_rag", cases)

    assert metrics.config == "llm_rag"
    assert metrics.label == "LLM + RAG"
    assert metrics.short_label == "LLM + RAG"
    assert metrics.cases == 4
    assert (metrics.tp, metrics.fp, metrics.fn) == (6, 2, 3)
    assert metrics.precision == pytest.approx(0.75)
    assert metrics.recall == pytest.approx(6 / 9, abs=1e-6)
    assert metrics.f1 == pytest.approx(2 * 0.75 * (6 / 9) / (0.75 + 6 / 9), abs=1e-6)
    assert metrics.false_positives_per_pr == pytest.approx(0.5)
    assert metrics.mean_latency_ms == pytest.approx(25.0)
    assert metrics.median_latency_ms == pytest.approx(25.0)
    assert metrics.p95_latency_ms == pytest.approx(38.5)
    assert metrics.total_latency_ms == pytest.approx(100.0)
    assert metrics.mean_agent_steps == pytest.approx(1.5)
    assert metrics.total_context_requests == 3
    assert metrics.mean_retrieved_chunks == pytest.approx(3.0)
    assert (metrics.dropped_invalid, metrics.dropped_out_of_scope) == (1, 1)
    assert (metrics.dropped_no_evidence, metrics.dropped_duplicate) == (1, 2)

    assert set(metrics.by_source) == {"injected", "hand_labelled"}
    injected = metrics.by_source["injected"]
    assert (injected.cases, injected.tp, injected.fp, injected.fn) == (2, 5, 1, 1)
    assert injected.precision == pytest.approx(5 / 6, abs=1e-6)
    assert injected.recall == pytest.approx(5 / 6, abs=1e-6)
    assert injected.f1 == pytest.approx(5 / 6, abs=1e-6)
    hand = metrics.by_source["hand_labelled"]
    assert (hand.cases, hand.tp, hand.fp, hand.fn) == (2, 1, 1, 2)
    assert hand.precision == pytest.approx(0.5)
    assert hand.recall == pytest.approx(1 / 3, abs=1e-6)
    assert hand.f1 == pytest.approx(0.4)


def test_aggregate_config_handles_empty_slices():
    metrics = aggregate_config("static_only", [])
    assert metrics.cases == 0
    assert (metrics.tp, metrics.fp, metrics.fn) == (0, 0, 0)
    assert metrics.precision == 0.0 and metrics.recall == 0.0 and metrics.f1 == 0.0
    assert metrics.false_positives_per_pr == 0.0
    assert metrics.mean_latency_ms == 0.0 and metrics.median_latency_ms == 0.0
    assert metrics.p95_latency_ms == 0.0
    assert metrics.by_source == {}


# ---------------------------------------------------------------------------
# Benchmark runner
# ---------------------------------------------------------------------------

MODULE_SOURCE = '''\
import pickle


def load(blob, items=[]):
    try:
        data = pickle.loads(blob)
    except:
        return items
    return data
'''

AVERAGE_SOURCE = '''\
def average(values):
    return sum(values) / len(values)
'''

SHARED_FILES = {"pkg/store.py": "def default_items():\n    return []\n"}


def tiny_dataset() -> BenchmarkDataset:
    head_one = {**SHARED_FILES, "pkg/mod.py": MODULE_SOURCE}
    head_two = {**SHARED_FILES, "pkg/calc.py": AVERAGE_SOURCE}
    case_one = BenchmarkCase(
        id="case-module",
        project="mini",
        source="injected",
        title="Add module loader",
        description="Adds a pickle loader with mutable default and bare except.",
        base_files=dict(SHARED_FILES),
        head_files=head_one,
        diff=build_unified_diff(SHARED_FILES, head_one),
        expected=[
            label("mod-default", 4, file_path="pkg/mod.py", category="bug", title="Mutable default argument"),
            label("mod-pickle", 6, file_path="pkg/mod.py", category="security", severity="high", title="Unsafe pickle"),
            label("mod-except", 7, file_path="pkg/mod.py", category="bug", title="Bare except"),
        ],
    )
    case_two = BenchmarkCase(
        id="case-average",
        project="mini",
        source="hand_labelled",
        title="Add average helper",
        description="Adds a helper that divides by zero on an empty list.",
        base_files=dict(SHARED_FILES),
        head_files=head_two,
        diff=build_unified_diff(SHARED_FILES, head_two),
        expected=[
            label(
                "avg-zero",
                2,
                file_path="pkg/calc.py",
                category="bug",
                title="Division by zero when values is empty",
                rationale="len(values) is zero for an empty list.",
            )
        ],
    )
    return BenchmarkDataset(name="tiny-benchmark", description="unit test dataset", cases=[case_one, case_two])


def test_run_benchmark_all_four_configurations_with_offline_provider(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", reports_dir=tmp_path / "reports", llm_provider="offline")
    progress_calls: list[tuple[str, str, int, int]] = []

    def progress(mode, index, total, case, case_eval):
        progress_calls.append((mode, case.id, index, total))

    results = run_benchmark(
        tiny_dataset(),
        settings=settings,
        provider_name="offline",
        progress=progress,
    )

    assert results.provider == "offline"
    assert results.model == "rules-v1"
    assert results.dataset_name == "tiny-benchmark"
    assert results.cases_count == 2
    assert results.expected_findings == 4
    assert [config.config for config in results.configs] == CONFIG_ORDER
    assert len(results.case_results) == 8
    assert len(progress_calls) == 8
    assert all(total == 2 for _, _, _, total in progress_calls)
    assert [index for _, _, index, _ in progress_calls[:2]] == [1, 2]
    assert results.embedding_backend == "hashing-384"
    assert results.vector_backend == "sqlite"
    assert results.total_elapsed_ms > 0

    by_config = {config.config: config for config in results.configs}
    for mode in CONFIG_ORDER:
        config = by_config[mode]
        # The three concrete defects are found in every configuration; the
        # hand-labelled division-by-zero bug is only reachable by an LLM.
        assert (config.tp, config.fp, config.fn) == (3, 0, 1), mode
        assert config.precision == pytest.approx(1.0)
        assert config.recall == pytest.approx(0.75)
        assert config.f1 == pytest.approx(2 * 1.0 * 0.75 / 1.75, abs=1e-6)
        assert config.false_positives_per_pr == 0.0
        assert config.by_source["injected"].recall == pytest.approx(1.0)
        assert config.by_source["hand_labelled"].recall == pytest.approx(0.0)
        assert config.mean_latency_ms > 0

    assert by_config["static_only"].mean_agent_steps == 0.0
    assert by_config["llm_only"].mean_agent_steps == 1.0
    assert by_config["llm_rag"].mean_agent_steps == 1.0
    assert by_config["llm_rag_static"].mean_agent_steps == 1.0

    # RAG modes have an unchanged file to retrieve; non-RAG modes do not.
    assert by_config["static_only"].mean_retrieved_chunks == 0.0
    assert by_config["llm_only"].mean_retrieved_chunks == 0.0

    # Offline-specific disclosure notes are mandatory.
    notes = " ".join(results.notes).lower()
    assert "not an llm" in notes
    assert "deterministic" in notes
    assert "not sampled from large" in notes

    case_rows = {(row.config, row.case_id): row for row in results.case_results}
    hand = case_rows[("llm_rag_static", "case-average")]
    assert (hand.tp, hand.fp, hand.fn) == (0, 0, 1)
    assert hand.false_negatives[0].id == "avg-zero"
    assert len(hand.predictions) == 0

    injected_static = case_rows[("static_only", "case-module")]
    assert injected_static.tp == 3 and injected_static.fn == 0
    assert {match.expected_id for match in injected_static.matches} == {
        "mod-default",
        "mod-pickle",
        "mod-except",
    }
    assert injected_static.agent_steps == 0 and injected_static.stopped_reason == "static_only"

    injected_rag = case_rows[("llm_rag", "case-module")]
    assert injected_rag.retrieved_chunks >= 1
    assert injected_rag.agent_steps == 1


def test_run_benchmark_mode_subset_and_validation(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", llm_provider="offline")
    results = run_benchmark(tiny_dataset(), settings=settings, modes=["static_only"])
    assert [config.config for config in results.configs] == ["static_only"]
    assert len(results.case_results) == 2

    with pytest.raises(BenchmarkError, match="Unknown benchmark mode"):
        run_benchmark(tiny_dataset(), settings=settings, modes=["bogus"])


def test_run_benchmark_surfaces_provider_failures(tmp_path, monkeypatch):
    class FailingProvider:
        name = "ollama"
        model = "broken-model"

        def complete(self, messages, task, *, step, must_final):
            raise ProviderError("Ollama is not running")

    monkeypatch.setattr("repopilot.evaluation.create_provider", lambda name, settings: FailingProvider())
    settings = Settings(data_dir=tmp_path / "data", llm_provider="ollama")

    with pytest.raises(BenchmarkError, match="LLM provider 'ollama' failed on case case-module: Ollama is not running"):
        run_benchmark(tiny_dataset(), settings=settings, modes=["llm_only"])

    # static_only never calls the provider, so it is unaffected by the failure.
    results = run_benchmark(tiny_dataset(), settings=settings, modes=["static_only"])
    assert results.provider == "ollama"
    assert results.model == "broken-model"
    assert "not an llm" not in " ".join(results.notes).lower()


# ---------------------------------------------------------------------------
# Reports and charts
# ---------------------------------------------------------------------------


def test_grouped_bar_chart_svg_escapes_labels_and_handles_zero_values():
    svg = grouped_bar_chart_svg(
        title="Scores <test> & more",
        categories=["Static <only>", "LLM & RAG"],
        series=[("Precision", [1.0, 0.0]), ("Recall & F1", [0.5, 0.25])],
        y_max=1.0,
        value_format="{:.2f}",
        y_label="score",
    )
    assert svg.startswith("<svg xmlns=")
    assert svg.rstrip().endswith("</svg>")
    assert "Scores &lt;test&gt; &amp; more" in svg
    assert "Static &lt;only&gt;" in svg
    assert "LLM &amp; RAG" in svg
    assert "Recall &amp; F1" in svg
    assert ">1.00<" in svg and ">0.50<" in svg and ">0.00<" in svg
    # Zero bars are not drawn as rectangles, only labelled.
    assert svg.count('rx="3" fill="#16a34a"') >= 1


def test_write_reports_and_render_markdown(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", llm_provider="offline")
    results = run_benchmark(tiny_dataset(), settings=settings, modes=["static_only", "llm_rag_static"])
    out = tmp_path / "out"

    paths = write_reports(results, out)

    assert set(paths) == {
        "results_json",
        "table_csv",
        "report_markdown",
        "chart_precision_recall.svg",
        "chart_false_positives_per_pr.svg",
        "chart_latency.svg",
    }
    for key, value in paths.items():
        path = Path(value)
        assert path.exists(), key
        assert path.stat().st_size > 0, key

    payload = json.loads((out / "benchmark_results.json").read_text(encoding="utf-8"))
    assert payload["provider"] == "offline"
    assert [config["config"] for config in payload["configs"]] == ["static_only", "llm_rag_static"]
    assert payload["cases_count"] == 2 and payload["expected_findings"] == 4
    assert len(payload["case_results"]) == 4
    assert payload["configs"][0]["by_source"]["injected"]["recall"] == 1.0

    with (out / "benchmark_table.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["config"] == "static_only"
    assert rows[0]["cases"] == "2"
    assert rows[0]["tp"] == "3" and rows[0]["fn"] == "1"
    assert rows[0]["precision"] == "1.0000"
    assert rows[0]["recall"] == "0.7500"
    assert rows[0]["injected_recall"] == "1.0000"
    assert rows[0]["hand_labelled_recall"] == "0.0000"
    assert rows[1]["config"] == "llm_rag_static"
    assert float(rows[1]["mean_agent_steps"]) == 1.0

    report = (out / "evaluation_report.md").read_text(encoding="utf-8")
    assert report.startswith("# RepoPilot AI — Evaluation Report")
    assert "**not a language model**" in report
    assert "must not be presented as LLM performance" in report
    assert "tiny-benchmark" in report
    assert "## 4. Failure analysis" in report
    for config in CONFIG_ORDER:
        if config in {"static_only", "llm_rag_static"}:
            continue
        assert config not in report.split("## 4. Failure analysis")[1].split("### Interpretation")[0]
    failure_section = report.split("## 4. Failure analysis")[1]
    assert "Division by zero when values is empty" in failure_section
    assert "**False positives:** none." in failure_section
    assert "### Interpretation" in report and "## 5. Limitations" in report
    assert "charts/precision_recall.svg" in report
    assert "not a random sample of real open-source pull requests" in report

    for name in ("precision_recall.svg", "false_positives_per_pr.svg", "latency.svg"):
        svg = (out / "charts" / name).read_text(encoding="utf-8")
        assert svg.startswith("<svg") and "aria-label" in svg


def test_markdown_report_for_llm_provider_has_no_offline_disclaimer(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", llm_provider="offline")
    results = run_benchmark(tiny_dataset(), settings=settings, modes=["llm_only"])
    hosted = results.model_copy(update={"provider": "ollama", "model": "qwen2.5-coder:7b"})

    report = render_markdown_report(hosted)

    provider_note = report.split("## 1. Benchmark design")[0]
    assert "**not a language model**" not in provider_note
    assert "provider `ollama`" in provider_note
    assert "qwen2.5-coder:7b" in provider_note
    assert "LLM-only offline-provider warnings" not in report
    assert "The offline provider can only recognise patterns" not in report
    # The checked-in dataset is still a small curated benchmark.
    assert "not a random sample" in report
