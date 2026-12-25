"""Reproducible benchmark harness, metrics, charts and reports (Module 6)."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import math
import statistics
import tempfile
import time
from pathlib import Path
from typing import Callable, Sequence

from pydantic import BaseModel, Field

from .config import Settings
from .diff_parser import parse_unified_diff
from .embeddings import create_embedder
from .llm import create_provider
from .models import ReviewComment, ReviewResult, utc_now
from .reviewer import ReviewEngine
from .static_analysis import StaticAnalyzer
from .vector_store import SQLiteVectorStore

CONFIG_ORDER: list[str] = ["static_only", "llm_only", "llm_rag", "llm_rag_static"]
CONFIG_LABELS: dict[str, str] = {
    "static_only": "Static only (Ruff + Bandit)",
    "llm_only": "LLM only",
    "llm_rag": "LLM + RAG",
    "llm_rag_static": "LLM + RAG + Static",
}
CONFIG_SHORT: dict[str, str] = {
    "static_only": "Static only",
    "llm_only": "LLM only",
    "llm_rag": "LLM + RAG",
    "llm_rag_static": "LLM + RAG + Static",
}


class BenchmarkError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Dataset models
# ---------------------------------------------------------------------------


class MatchingConfig(BaseModel):
    require_same_file: bool = True
    require_same_category: bool = True
    line_tolerance: int = 1


class ExpectedFinding(BaseModel):
    id: str
    file_path: str
    line: int
    line_content: str = ""
    category: str
    severity: str
    title: str
    rationale: str = ""
    source: str = ""


class BenchmarkCase(BaseModel):
    id: str
    project: str
    source: str
    title: str
    description: str = ""
    base_files: dict[str, str]
    head_files: dict[str, str]
    diff: str
    expected: list[ExpectedFinding]


class BenchmarkDataset(BaseModel):
    schema_version: int = 1
    name: str
    description: str = ""
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    cases: list[BenchmarkCase]


def load_dataset(path: str | Path) -> BenchmarkDataset:
    dataset_path = Path(path)
    if not dataset_path.exists():
        raise BenchmarkError(f"Benchmark dataset not found: {dataset_path}")
    try:
        dataset = BenchmarkDataset.model_validate_json(dataset_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BenchmarkError(f"Benchmark dataset is invalid: {exc}") from exc
    seen_ids: set[str] = set()
    for case in dataset.cases:
        if case.id in seen_ids:
            raise BenchmarkError(f"Duplicate benchmark case id: {case.id}")
        seen_ids.add(case.id)
        if not case.expected:
            raise BenchmarkError(f"Benchmark case {case.id} has no expected findings")
        if parse_unified_diff(case.diff).files == []:
            raise BenchmarkError(f"Benchmark case {case.id} has an empty diff")
        if not case.head_files:
            raise BenchmarkError(f"Benchmark case {case.id} has no head files")
    if not dataset.cases:
        raise BenchmarkError("Benchmark dataset has no cases")
    return dataset


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------


class PredictionSummary(BaseModel):
    id: str
    file_path: str
    line: int
    severity: str
    category: str
    title: str
    source: str
    rule_id: str | None = None
    confidence: float = 0.0


class MatchPair(BaseModel):
    expected_id: str
    prediction_id: str
    expected_line: int
    predicted_line: int
    line_distance: int
    title: str


class CaseEval(BaseModel):
    case_id: str
    project: str
    source: str
    config: str
    tp: int
    fp: int
    fn: int
    precision: float
    recall: float
    latency_ms: float
    agent_steps: int = 0
    context_requests: int = 0
    retrieved_chunks: int = 0
    stopped_reason: str = ""
    static_warnings: int = 0
    dropped_invalid: int = 0
    dropped_out_of_scope: int = 0
    dropped_no_evidence: int = 0
    dropped_duplicate: int = 0
    predictions: list[PredictionSummary] = Field(default_factory=list)
    matches: list[MatchPair] = Field(default_factory=list)
    false_positives: list[PredictionSummary] = Field(default_factory=list)
    false_negatives: list[ExpectedFinding] = Field(default_factory=list)


class MetricSlice(BaseModel):
    cases: int
    tp: int
    fp: int
    fn: int
    precision: float
    recall: float
    f1: float


class ConfigMetrics(BaseModel):
    config: str
    label: str
    short_label: str
    cases: int
    tp: int
    fp: int
    fn: int
    precision: float
    recall: float
    f1: float
    false_positives_per_pr: float
    mean_latency_ms: float
    median_latency_ms: float
    p95_latency_ms: float
    total_latency_ms: float
    by_source: dict[str, MetricSlice] = Field(default_factory=dict)
    mean_agent_steps: float = 0.0
    total_context_requests: int = 0
    mean_retrieved_chunks: float = 0.0
    dropped_invalid: int = 0
    dropped_out_of_scope: int = 0
    dropped_no_evidence: int = 0
    dropped_duplicate: int = 0


class BenchmarkResults(BaseModel):
    dataset_name: str
    dataset_version: int
    generated_at: str
    provider: str
    model: str | None = None
    embedding_backend: str
    vector_backend: str
    cases_count: int
    expected_findings: int
    matching: MatchingConfig
    configs: list[ConfigMetrics]
    case_results: list[CaseEval]
    notes: list[str] = Field(default_factory=list)
    total_elapsed_ms: float = 0.0


# ---------------------------------------------------------------------------
# Matching and metrics
# ---------------------------------------------------------------------------


def _safe_div(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _f1(precision: float, recall: float) -> float:
    return 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0


def _percentile(values: Sequence[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def _prediction_summary(comment: ReviewComment) -> PredictionSummary:
    return PredictionSummary(
        id=comment.id,
        file_path=comment.file_path,
        line=comment.line,
        severity=comment.severity,
        category=comment.category,
        title=comment.title,
        source=comment.source,
        rule_id=comment.rule_id,
        confidence=comment.confidence,
    )


def evaluate_case(
    *,
    case: BenchmarkCase,
    result: ReviewResult,
    config: str,
    matching: MatchingConfig,
) -> CaseEval:
    """Greedy one-to-one matching by file, category and line tolerance."""

    tolerance = max(0, matching.line_tolerance)
    predictions = result.comments
    expected = case.expected
    candidates: list[tuple[int, int, int]] = []
    for pred_index, prediction in enumerate(predictions):
        for exp_index, label in enumerate(expected):
            if matching.require_same_file and prediction.file_path != label.file_path:
                continue
            if matching.require_same_category and prediction.category != label.category:
                continue
            distance = abs(prediction.line - label.line)
            if distance <= tolerance:
                candidates.append((distance, pred_index, exp_index))
    candidates.sort(key=lambda item: (item[0], item[2], item[1]))
    matched_pred: set[int] = set()
    matched_exp: set[int] = set()
    matches: list[MatchPair] = []
    for distance, pred_index, exp_index in candidates:
        if pred_index in matched_pred or exp_index in matched_exp:
            continue
        matched_pred.add(pred_index)
        matched_exp.add(exp_index)
        prediction = predictions[pred_index]
        label = expected[exp_index]
        matches.append(
            MatchPair(
                expected_id=label.id,
                prediction_id=prediction.id,
                expected_line=label.line,
                predicted_line=prediction.line,
                line_distance=distance,
                title=label.title,
            )
        )
    false_positives = [
        _prediction_summary(prediction)
        for index, prediction in enumerate(predictions)
        if index not in matched_pred
    ]
    false_negatives = [label for index, label in enumerate(expected) if index not in matched_exp]
    tp = len(matches)
    fp = len(false_positives)
    fn = len(false_negatives)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    return CaseEval(
        case_id=case.id,
        project=case.project,
        source=case.source,
        config=config,
        tp=tp,
        fp=fp,
        fn=fn,
        precision=round(precision, 6),
        recall=round(recall, 6),
        latency_ms=round(result.metrics.latency_ms, 3),
        agent_steps=result.agent.steps_used,
        context_requests=result.agent.context_requests,
        retrieved_chunks=len(result.retrieved_context),
        stopped_reason=result.agent.stopped_reason,
        static_warnings=len(result.static_findings),
        dropped_invalid=result.validation.dropped_invalid,
        dropped_out_of_scope=result.validation.dropped_out_of_scope,
        dropped_no_evidence=result.validation.dropped_no_evidence,
        dropped_duplicate=result.validation.dropped_duplicate,
        predictions=[_prediction_summary(comment) for comment in predictions],
        matches=matches,
        false_positives=false_positives,
        false_negatives=false_negatives,
    )


def _metric_slice(case_results: Sequence[CaseEval]) -> MetricSlice:
    tp = sum(c.tp for c in case_results)
    fp = sum(c.fp for c in case_results)
    fn = sum(c.fn for c in case_results)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    return MetricSlice(
        cases=len(case_results),
        tp=tp,
        fp=fp,
        fn=fn,
        precision=round(precision, 6),
        recall=round(recall, 6),
        f1=round(_f1(precision, recall), 6),
    )


def aggregate_config(config: str, cases: Sequence[CaseEval]) -> ConfigMetrics:
    tp = sum(c.tp for c in cases)
    fp = sum(c.fp for c in cases)
    fn = sum(c.fn for c in cases)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    latencies = [c.latency_ms for c in cases]
    sources = sorted({c.source for c in cases})
    return ConfigMetrics(
        config=config,
        label=CONFIG_LABELS.get(config, config),
        short_label=CONFIG_SHORT.get(config, config),
        cases=len(cases),
        tp=tp,
        fp=fp,
        fn=fn,
        precision=round(precision, 6),
        recall=round(recall, 6),
        f1=round(_f1(precision, recall), 6),
        false_positives_per_pr=round(_safe_div(fp, len(cases)), 6),
        mean_latency_ms=round(statistics.fmean(latencies), 3) if latencies else 0.0,
        median_latency_ms=round(statistics.median(latencies), 3) if latencies else 0.0,
        p95_latency_ms=round(_percentile(latencies, 0.95), 3),
        total_latency_ms=round(sum(latencies), 3),
        by_source={source: _metric_slice([c for c in cases if c.source == source]) for source in sources},
        mean_agent_steps=round(statistics.fmean([c.agent_steps for c in cases]), 3) if cases else 0.0,
        total_context_requests=sum(c.context_requests for c in cases),
        mean_retrieved_chunks=round(statistics.fmean([c.retrieved_chunks for c in cases]), 3) if cases else 0.0,
        dropped_invalid=sum(c.dropped_invalid for c in cases),
        dropped_out_of_scope=sum(c.dropped_out_of_scope for c in cases),
        dropped_no_evidence=sum(c.dropped_no_evidence for c in cases),
        dropped_duplicate=sum(c.dropped_duplicate for c in cases),
    )


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _case_snapshot_id(case: BenchmarkCase) -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    for path in sorted(case.head_files):
        digest.update(path.encode("utf-8"))
        digest.update(case.head_files[path].encode("utf-8", errors="ignore"))
    return f"bench-{case.id}-{digest.hexdigest()[:12]}"


def run_benchmark(
    dataset: BenchmarkDataset,
    *,
    settings: Settings | None = None,
    provider_name: str | None = None,
    modes: Sequence[str] | None = None,
    progress: Callable[[str, int, int, BenchmarkCase, CaseEval], None] | None = None,
) -> BenchmarkResults:
    """Run every selected configuration on every case and aggregate metrics."""

    settings = settings or Settings.from_env()
    selected_modes = list(modes or CONFIG_ORDER)
    unknown_modes = [mode for mode in selected_modes if mode not in CONFIG_ORDER]
    if unknown_modes:
        raise BenchmarkError(f"Unknown benchmark mode(s): {', '.join(unknown_modes)}")
    effective_provider = (provider_name or settings.llm_provider or "offline").strip().lower()
    # Settings is a dataclass; build a shallow copy with the benchmark overrides.
    from dataclasses import replace

    run_settings = replace(settings, llm_provider=effective_provider, max_agent_steps=3)

    embedder = create_embedder(
        run_settings.embedding_backend,
        model_name=run_settings.embedding_model,
        dimension=run_settings.embedding_dimension,
    )
    provider = create_provider(effective_provider, run_settings)
    static_analyzer = StaticAnalyzer()

    benchmark_started = time.perf_counter()
    all_case_results: list[CaseEval] = []
    configs_metrics: list[ConfigMetrics] = []

    for mode in selected_modes:
        config_cases: list[CaseEval] = []
        # A fresh vector store per configuration guarantees no warm-cache bias
        # between the RAG-enabled runs and the baselines.
        with tempfile.TemporaryDirectory(prefix="repopilot-benchmark-") as tmp:
            store = SQLiteVectorStore(Path(tmp) / "vectors.db")
            engine = ReviewEngine(
                provider=provider,
                embedder=embedder,
                vector_store=store,
                static_analyzer=static_analyzer,
            )
            try:
                total = len(dataset.cases)
                for index, case in enumerate(dataset.cases, start=1):
                    diff = parse_unified_diff(case.diff)
                    try:
                        result = engine.review(
                            repo_full_name=f"benchmark/{case.project}",
                            diff=diff,
                            files=case.head_files,
                            mode=mode,
                            title=case.title,
                            description=case.description,
                            pull_number=index,
                            pull_title=case.title,
                            snapshot_id=_case_snapshot_id(case),
                            max_steps=3,
                            initial_top_k=run_settings.rag_top_k,
                            followup_top_k=run_settings.rag_followup_top_k,
                        )
                    except Exception as exc:  # pragma: no cover - defensive context
                        raise BenchmarkError(
                            f"Benchmark run failed for case={case.id} mode={mode}: {exc}"
                        ) from exc
                    if mode != "static_only" and result.agent.stopped_reason == "provider_error":
                        detail = next(
                            (step.error for step in result.agent.steps if step.error),
                            "unknown provider error",
                        )
                        raise BenchmarkError(
                            f"LLM provider '{effective_provider}' failed on case {case.id}: {detail}"
                        )
                    case_eval = evaluate_case(
                        case=case, result=result, config=mode, matching=dataset.matching
                    )
                    config_cases.append(case_eval)
                    if progress is not None:
                        progress(mode, index, total, case, case_eval)
            finally:
                close = getattr(store, "close", None)
                if callable(close):
                    close()
        all_case_results.extend(config_cases)
        configs_metrics.append(aggregate_config(mode, config_cases))

    notes: list[str] = []
    if effective_provider == "offline":
        notes.append(
            "The offline provider is a deterministic rule-based reviewer, not an LLM. These "
            "numbers validate the pipeline and evaluation harness; they do not measure LLM quality."
        )
        notes.append(
            "Latency includes static-analysis subprocess startup, repository indexing (for RAG "
            "configurations), retrieval, generation and validation on the benchmark machine."
        )
    notes.append(
        "Benchmark projects are bundled miniature codebases and hand-labelled feature PRs; they are "
        "not sampled from large third-party open-source repositories."
    )
    model = getattr(provider, "model", None)
    return BenchmarkResults(
        dataset_name=dataset.name,
        dataset_version=dataset.schema_version,
        generated_at=utc_now(),
        provider=getattr(provider, "name", effective_provider),
        model=str(model) if model else None,
        embedding_backend=getattr(embedder, "name", run_settings.embedding_backend),
        vector_backend=run_settings.vector_backend,
        cases_count=len(dataset.cases),
        expected_findings=sum(len(case.expected) for case in dataset.cases),
        matching=dataset.matching,
        configs=configs_metrics,
        case_results=all_case_results,
        notes=notes,
        total_elapsed_ms=round((time.perf_counter() - benchmark_started) * 1000, 3),
    )


# ---------------------------------------------------------------------------
# SVG charts (no plotting dependency)
# ---------------------------------------------------------------------------

_SERIES_COLORS = ["#2563eb", "#16a34a", "#f59e0b", "#dc2626"]


def _nice_ceiling(value: float) -> float:
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    fraction = value / (10**exponent)
    for candidate in (1.0, 2.0, 2.5, 5.0, 10.0):
        if fraction <= candidate:
            return candidate * (10**exponent)
    return 10 ** (exponent + 1)


def grouped_bar_chart_svg(
    *,
    title: str,
    categories: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    y_max: float | None = None,
    value_format: str = "{:.2f}",
    y_label: str = "",
    y_ticks: int = 5,
) -> str:
    width, height = 820, 410
    margin_left, margin_right, margin_top, margin_bottom = 68, 24, 86, 76
    plot_width = width - margin_left - margin_right
    plot_height = height - margin_top - margin_bottom
    all_values = [float(value) for _, values in series for value in values] or [0.0]
    top = y_max if y_max is not None else _nice_ceiling(max(all_values) * 1.2 if max(all_values) > 0 else 1.0)
    top = max(top, 0.0001)
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{html.escape(title)}">',
        "<style>"
        "text{font-family:'Segoe UI',Arial,sans-serif;fill:#0f172a}"
        ".title{font-size:18px;font-weight:700}"
        ".label{font-size:12px;fill:#475569}"
        ".tick{font-size:11px;fill:#64748b}"
        ".value{font-size:11px;font-weight:600;fill:#0f172a}"
        ".axis{stroke:#cbd5e1;stroke-width:1}"
        ".grid{stroke:#e2e8f0;stroke-width:1}"
        "</style>",
        f'<rect width="{width}" height="{height}" rx="14" fill="#ffffff"/>',
        f'<text x="{width / 2}" y="30" text-anchor="middle" class="title">{html.escape(title)}</text>',
    ]
    # Legend
    legend_width = len(series) * 130
    start_x = (width - legend_width) / 2
    for index, (name, _) in enumerate(series):
        color = _SERIES_COLORS[index % len(_SERIES_COLORS)]
        legend_x = start_x + index * 130
        parts.append(
            f'<rect x="{legend_x:.1f}" y="46" width="12" height="12" rx="3" fill="{color}"/>'
            f'<text x="{legend_x + 18:.1f}" y="56" class="label">{html.escape(name)}</text>'
        )
    # Grid and y-axis ticks
    for tick in range(y_ticks + 1):
        value = top * tick / y_ticks
        y = margin_top + plot_height - (value / top) * plot_height
        parts.append(
            f'<line x1="{margin_left}" y1="{y:.2f}" x2="{width - margin_right}" y2="{y:.2f}" class="grid"/>'
        )
        parts.append(
            f'<text x="{margin_left - 10}" y="{y + 4:.2f}" text-anchor="end" class="tick">'
            f"{html.escape(value_format.format(value))}</text>"
        )
    parts.append(
        f'<line x1="{margin_left}" y1="{margin_top + plot_height}" x2="{width - margin_right}" '
        f'y2="{margin_top + plot_height}" class="axis"/>'
    )
    if y_label:
        parts.append(
            f'<text x="18" y="{margin_top + plot_height / 2}" text-anchor="middle" class="label" '
            f'transform="rotate(-90 18 {margin_top + plot_height / 2})">{html.escape(y_label)}</text>'
        )
    group_width = plot_width / max(len(categories), 1)
    series_count = max(len(series), 1)
    bar_width = min(38.0, (group_width - 22) / series_count)
    for group_index, category in enumerate(categories):
        group_center = margin_left + group_width * (group_index + 0.5)
        total_bars_width = bar_width * series_count
        for series_index, (_, values) in enumerate(series):
            raw_value = float(values[group_index]) if group_index < len(values) else 0.0
            bar_height = max(0.0, min(raw_value / top, 1.0) * plot_height)
            x = group_center - total_bars_width / 2 + series_index * bar_width
            y = margin_top + plot_height - bar_height
            color = _SERIES_COLORS[series_index % len(_SERIES_COLORS)]
            if bar_height > 0:
                parts.append(
                    f'<rect x="{x:.2f}" y="{y:.2f}" width="{bar_width:.2f}" height="{bar_height:.2f}" '
                    f'rx="3" fill="{color}"/>'
                )
            label_y = max(y - 6, margin_top + 12)
            parts.append(
                f'<text x="{x + bar_width / 2:.2f}" y="{label_y:.2f}" text-anchor="middle" '
                f'class="value">{html.escape(value_format.format(raw_value))}</text>'
            )
        parts.append(
            f'<text x="{group_center:.2f}" y="{margin_top + plot_height + 24}" text-anchor="middle" '
            f'class="label">{html.escape(category)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def build_charts(results: BenchmarkResults, charts_dir: Path) -> dict[str, str]:
    charts_dir.mkdir(parents=True, exist_ok=True)
    configs = results.configs
    labels = [config.short_label for config in configs]
    chart_specs: dict[str, tuple[str, list[tuple[str, list[float]]], float | None, str, str]] = {
        "precision_recall.svg": (
            "Precision, recall and F1 by configuration",
            [
                ("Precision", [config.precision for config in configs]),
                ("Recall", [config.recall for config in configs]),
                ("F1", [config.f1 for config in configs]),
            ],
            1.0,
            "{:.2f}",
            "score (0-1)",
        ),
        "false_positives_per_pr.svg": (
            "False positives per pull request (lower is better)",
            [("FP / PR", [config.false_positives_per_pr for config in configs])],
            None,
            "{:.2f}",
            "false positives per PR",
        ),
        "latency.svg": (
            "Review latency by configuration",
            [
                ("Median ms", [config.median_latency_ms for config in configs]),
                ("Mean ms", [config.mean_latency_ms for config in configs]),
            ],
            None,
            "{:.0f}",
            "milliseconds",
        ),
    }
    paths: dict[str, str] = {}
    for filename, (title, series, y_max, value_format, y_label) in chart_specs.items():
        svg = grouped_bar_chart_svg(
            title=title,
            categories=labels,
            series=series,
            y_max=y_max,
            value_format=value_format,
            y_label=y_label,
        )
        target = charts_dir / filename
        target.write_text(svg, encoding="utf-8")
        paths[filename] = str(target)
    return paths


# ---------------------------------------------------------------------------
# CSV / Markdown reports
# ---------------------------------------------------------------------------


def write_csv(results: BenchmarkResults, path: Path) -> None:
    columns = [
        "config",
        "label",
        "cases",
        "tp",
        "fp",
        "fn",
        "precision",
        "recall",
        "f1",
        "false_positives_per_pr",
        "mean_latency_ms",
        "median_latency_ms",
        "p95_latency_ms",
        "mean_agent_steps",
        "injected_recall",
        "hand_labelled_recall",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for config in results.configs:
            writer.writerow(
                {
                    "config": config.config,
                    "label": config.label,
                    "cases": config.cases,
                    "tp": config.tp,
                    "fp": config.fp,
                    "fn": config.fn,
                    "precision": f"{config.precision:.4f}",
                    "recall": f"{config.recall:.4f}",
                    "f1": f"{config.f1:.4f}",
                    "false_positives_per_pr": f"{config.false_positives_per_pr:.4f}",
                    "mean_latency_ms": f"{config.mean_latency_ms:.2f}",
                    "median_latency_ms": f"{config.median_latency_ms:.2f}",
                    "p95_latency_ms": f"{config.p95_latency_ms:.2f}",
                    "mean_agent_steps": f"{config.mean_agent_steps:.3f}",
                    "injected_recall": f"{config.by_source.get('injected', MetricSlice(cases=0, tp=0, fp=0, fn=0, precision=0, recall=0, f1=0)).recall:.4f}",
                    "hand_labelled_recall": f"{config.by_source.get('hand_labelled', MetricSlice(cases=0, tp=0, fp=0, fn=0, precision=0, recall=0, f1=0)).recall:.4f}",
                }
            )


def _provider_warning(results: BenchmarkResults) -> str:
    if results.provider == "offline":
        return (
            "> **Provider note.** This report was generated with the deterministic `offline` "
            "rule-based provider, **not a language model**. It verifies the benchmark harness, "
            "the four configurations and the reporting pipeline. Re-run the same command with "
            "`--provider ollama` or `--provider openai` to measure a real LLM; offline numbers "
            "must not be presented as LLM performance."
        )
    return (
        f"> **Provider note.** Generated with provider `{results.provider}`"
        + (f" (model `{results.model}`)" if results.model else "")
        + ". Model outputs can vary between runs; keep temperature low and record the model version."
    )


def _sum_by_config(results: BenchmarkResults, config: str) -> list[CaseEval]:
    return [case for case in results.case_results if case.config == config]


def render_markdown_report(results: BenchmarkResults) -> str:
    lines: list[str] = []
    # Composition is derived from the first configuration (every configuration
    # runs the same cases) so the report stays accurate for custom datasets.
    sample_cases = _sum_by_config(results, results.configs[0].config) if results.configs else []
    projects = sorted({case.project for case in sample_cases})
    injected_cases = sum(1 for case in sample_cases if case.source == "injected")
    hand_cases = sum(1 for case in sample_cases if case.source == "hand_labelled")

    def _label_total(source: str) -> int:
        if not results.configs:
            return 0
        slice_ = results.configs[0].by_source.get(source)
        return slice_.tp + slice_.fn if slice_ else 0

    injected_labels = _label_total("injected")
    hand_labels = _label_total("hand_labelled")
    lines.append("# RepoPilot AI — Evaluation Report")
    lines.append("")
    lines.append(f"Generated: `{results.generated_at}`")
    lines.append("")
    lines.append(f"Provider: `{results.provider}`" + (f" · Model: `{results.model}`" if results.model else ""))
    lines.append(f"Embedding backend: `{results.embedding_backend}` · Vector backend: `{results.vector_backend}`")
    lines.append("")
    lines.append(_provider_warning(results))
    lines.append("")
    lines.append("## 1. Benchmark design")
    lines.append("")
    lines.append(
        f"- **Dataset:** `{results.dataset_name}` (schema v{results.dataset_version})"
    )
    lines.append(
        f"- **Size:** {results.cases_count} pull requests, {results.expected_findings} expected findings"
    )
    project_names = ", ".join(f"`{name}`" for name in projects) or "no projects"
    lines.append(
        f"- **Composition:** {injected_cases} injected-defect PRs and {hand_cases} hand-labelled "
        f"feature PRs across {len(projects)} bundled project(s) ({project_names}). The labels are "
        "authored for this benchmark, not sampled from third-party repositories."
    )
    lines.append(
        f"- **Matching:** same file and category, line distance ≤ {results.matching.line_tolerance}; "
        "greedy one-to-one matching ordered by line distance. Each unmatched prediction is a false "
        "positive and each unmatched label is a false negative."
    )
    lines.append(
        "- **Configurations:** `static_only` (Ruff + Bandit), `llm_only` (no repository context), "
        "`llm_rag` (retrieved repository context), `llm_rag_static` (RAG + static signals + validated "
        "LLM comments)."
    )
    lines.append(
        "- **Metrics:** precision = TP/(TP+FP), recall = TP/(TP+FN), FP/PR = false positives divided "
        "by all pull requests, latency = wall-clock time for one review (mean, median and p95)."
    )
    lines.append("")
    lines.append("## 2. Results")
    lines.append("")
    lines.append(
        "| Configuration | Precision | Recall | F1 | FP / PR | Mean latency (ms) | Median latency (ms) | TP | FP | FN |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for config in results.configs:
        lines.append(
            f"| {config.label} | {config.precision:.3f} | {config.recall:.3f} | {config.f1:.3f} | "
            f"{config.false_positives_per_pr:.3f} | {config.mean_latency_ms:.1f} | "
            f"{config.median_latency_ms:.1f} | {config.tp} | {config.fp} | {config.fn} |"
        )
    lines.append("")
    lines.append("### Recall by label source")
    lines.append("")
    lines.append(
        f"| Configuration | Injected bugs (TP/{injected_labels}) | Injected recall | "
        f"Hand-labelled (TP/{hand_labels}) | Hand-labelled recall |"
    )
    lines.append("|---|---:|---:|---:|---:|")
    for config in results.configs:
        injected = config.by_source.get("injected")
        hand = config.by_source.get("hand_labelled")
        injected_recall = f"{injected.recall:.3f}" if injected else "n/a"
        hand_recall = f"{hand.recall:.3f}" if hand else "n/a"
        injected_cell = f"{injected.tp}/{injected.tp + injected.fn}" if injected else "n/a"
        hand_cell = f"{hand.tp}/{hand.tp + hand.fn}" if hand else "n/a"
        lines.append(
            f"| {config.short_label} | {injected_cell} | {injected_recall} | {hand_cell} | {hand_recall} |"
        )
    lines.append("")
    lines.append("### Validation and agent behaviour")
    lines.append("")
    lines.append(
        "| Configuration | Invalid schema | Out of scope | No evidence | Duplicates merged | Mean agent steps | Context requests |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for config in results.configs:
        lines.append(
            f"| {config.short_label} | {config.dropped_invalid} | {config.dropped_out_of_scope} | "
            f"{config.dropped_no_evidence} | {config.dropped_duplicate} | "
            f"{config.mean_agent_steps:.2f} | {config.total_context_requests} |"
        )
    lines.append("")
    lines.append("## 3. Charts")
    lines.append("")
    lines.append("![Precision, recall and F1 by configuration](charts/precision_recall.svg)")
    lines.append("")
    lines.append("![False positives per pull request](charts/false_positives_per_pr.svg)")
    lines.append("")
    lines.append("![Review latency by configuration](charts/latency.svg)")
    lines.append("")
    lines.append("## 4. Failure analysis")
    lines.append("")
    for config in results.configs:
        case_rows = _sum_by_config(results, config.config)
        missed = [label for case in case_rows for label in case.false_negatives]
        fps = [prediction for case in case_rows for prediction in case.false_positives]
        lines.append(f"### {config.label}")
        lines.append("")
        if missed:
            lines.append(f"**Missed findings ({len(missed)}):**")
            for label in missed:
                lines.append(
                    f"- `{label.id}` · {label.category}/{label.severity} · {label.title}"
                )
        else:
            lines.append("**Missed findings:** none.")
        lines.append("")
        if fps:
            lines.append(f"**False positives ({len(fps)}):**")
            for prediction in fps:
                lines.append(
                    f"- `{prediction.file_path}:{prediction.line}` · {prediction.category} · {prediction.title}"
                )
        else:
            lines.append("**False positives:** none.")
        lines.append("")
    lines.append("### Interpretation")
    lines.append("")
    if results.provider == "offline":
        lines.append(
            "- The offline provider can only recognise patterns encoded in its rules (plus simple "
            "call-signature mismatches against retrieved definitions). Hand-labelled semantic and "
            f"security defects ({hand_cases} in this benchmark) are largely out of its reach; a "
            "capable LLM is needed to test whether those labels are reachable."
        )
        lines.append(
            "- Differences between configurations therefore measure the *harness wiring*: RAG lets "
            "the offline rule checker validate calls against retrieved definitions, and static "
            "signals add lint/security findings the rule provider does not cover."
        )
    lines.append(
        "- Duplicate comments from the LLM and static tools are merged, with the tool-grounded "
        "finding retained as the anchor. This prevents inflated false-positive counts and keeps "
        "evidence attached to one location."
    )
    lines.append(
        "- Static-only precision/recall reflects Ruff rule selection (`E4,E7,E9,F,B`) and Bandit "
        "skips (`B101,B110,B112,B113,B403,B404,B603,B607`) anchored to added lines only."
    )
    lines.append("")
    lines.append("## 5. Limitations")
    lines.append("")
    lines.append(
        f"- **Small, curated benchmark.** The {results.cases_count} cases come from bundled "
        "miniature projects or hand-written feature PRs. They are not a random sample of real "
        "open-source pull requests, so absolute precision, recall and latency do not establish "
        "performance on large repositories."
    )
    lines.append(
        "- **Label subjectivity.** Each target issue is labelled by the project author; there is no "
        "multi-annotator agreement study. Matching requires the same category and a line within one "
        "line, so valid comments on a different category or distant line count as errors."
    )
    lines.append(
        "- **Latency variance.** Static analysis launches Ruff and Bandit subprocesses and latency "
        "depends on hardware, cold caches, provider network latency and model speed. The offline "
        "numbers are only a lower bound for network-backed LLMs."
    )
    lines.append(
        "- **Offline provider is not an LLM.** The checked-in offline report demonstrates "
        "reproducibility and harness correctness. Conclusions about LLM review quality require "
        "re-running the benchmark with Ollama or a hosted provider."
    )
    lines.append(
        "- **Scope and budgets.** Reviews are limited to Python files, the configured changed-file "
        "and repository-size caps, and at most three agent steps. Review comments are not executed "
        "against the code; evaluation compares against known labels."
    )
    lines.append("")
    lines.append("## 6. Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("# Offline, zero-dependency run used for this report")
    lines.append("repopilot benchmark --dataset benchmarks/dataset.json --output reports --provider offline")
    lines.append("")
    lines.append("# Real LLM run (local Ollama; model must be pulled first)")
    lines.append("ollama pull qwen2.5-coder:7b")
    lines.append("repopilot benchmark --dataset benchmarks/dataset.json --output reports-llm --provider ollama")
    lines.append("```")
    lines.append("")
    lines.append(
        f"Full per-case predictions, matches and timing data are in `benchmark_results.json` "
        f"(total benchmark wall time: {results.total_elapsed_ms / 1000:.1f} s)."
    )
    lines.append("")
    return "\n".join(lines)


def write_reports(results: BenchmarkResults, output_dir: str | Path) -> dict[str, str]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    results_path = out / "benchmark_results.json"
    results_path.write_text(
        json.dumps(results.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    csv_path = out / "benchmark_table.csv"
    write_csv(results, csv_path)
    charts = build_charts(results, out / "charts")
    report_path = out / "evaluation_report.md"
    report_path.write_text(render_markdown_report(results), encoding="utf-8")
    return {
        "results_json": str(results_path),
        "table_csv": str(csv_path),
        "report_markdown": str(report_path),
        **{f"chart_{name}": path for name, path in charts.items()},
    }
