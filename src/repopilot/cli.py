"""Command-line interface for RepoPilot AI."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .config import Settings, default_dataset_path
from .evaluation import (
    CONFIG_ORDER,
    BenchmarkError,
    load_dataset,
    run_benchmark,
    write_reports,
)
from .factory import build_engine
from .github import GitHubClient, GitHubError, canonical_repo_url, parse_repo_url
from .llm import ProviderError
from .models import ReviewComment, ReviewResult
from .service import review_github_pull
from .validation import comments_to_markdown


def _eprint(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _parse_repo_spec(value: str) -> tuple[str, str]:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("Repository is required (owner/repo or https://github.com/owner/repo)")
    if "://" in raw or raw.startswith("github.com/"):
        return parse_repo_url(raw)
    if raw.count("/") == 1:
        return parse_repo_url("https://github.com/" + raw)
    raise ValueError("Repository must be owner/repo or a GitHub repository URL")


def _settings_with_overrides(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    overrides: dict[str, Any] = {}
    provider = getattr(args, "provider", None)
    if provider:
        overrides["llm_provider"] = str(provider).strip().lower()
    model = getattr(args, "model", None)
    if model:
        overrides["llm_model"] = str(model)
    if getattr(args, "data_dir", None):
        overrides["data_dir"] = Path(args.data_dir)
    return replace(settings, **overrides) if overrides else settings


# ---------------------------------------------------------------------------
# GitHub review posting
# ---------------------------------------------------------------------------


def build_inline_comments(
    result: ReviewResult, *, limit: int = 40
) -> tuple[list[dict[str, Any]], list[ReviewComment]]:
    """Build GitHub review-comment payloads for diff-anchored comments.

    Comments outside the new-side diff lines (or beyond the inline limit) are
    returned as leftovers for the review summary body instead.
    """

    inline: list[dict[str, Any]] = []
    leftover: list[ReviewComment] = []
    for comment in result.comments:
        file_diff = result.diff.find_file(comment.file_path)
        if file_diff is None or comment.line not in file_diff.new_side_lines() or len(inline) >= limit:
            leftover.append(comment)
            continue
        body = (
            f"**RepoPilot AI · {comment.severity.upper()} · {comment.category}** — {comment.title}\n\n"
            f"{comment.body}"
        )
        if comment.suggestion:
            body += f"\n\n**Suggested fix:** {comment.suggestion}"
        if comment.evidence:
            body += "\n\n**Evidence:** " + "; ".join(comment.evidence[:3])
        meta = f"{comment.source}" + (f" · rule {comment.rule_id}" if comment.rule_id else "")
        body += f"\n\n<sub>{meta} · confidence {comment.confidence:.2f}</sub>"
        payload: dict[str, Any] = {
            "path": comment.file_path,
            "line": comment.line,
            "side": "RIGHT",
            "body": body[:6000],
        }
        if (
            comment.end_line
            and comment.end_line > comment.line
            and comment.end_line in file_diff.new_side_lines()
        ):
            payload["start_line"] = comment.line
            payload["start_side"] = "RIGHT"
            payload["line"] = comment.end_line
        inline.append(payload)
    return inline, leftover


def _summary_body(result: ReviewResult, inline_count: int, leftover: Sequence[ReviewComment]) -> str:
    lines = [
        f"## RepoPilot AI review — {result.repo_full_name}"
        + (f" PR #{result.pull_number}" if result.pull_number else ""),
        "",
        f"**Mode:** `{result.mode}` · **Provider:** `{result.provider}`"
        + (f" (`{result.model}`)" if result.model else ""),
        f"**Latency:** {result.metrics.latency_ms:.0f} ms · **Findings:** {len(result.comments)}"
        + (f" · **Inline comments:** {inline_count}" if inline_count else ""),
        "",
    ]
    if not result.comments:
        lines.append("No issues were found on the changed lines.")
    elif leftover:
        counts: dict[str, int] = {}
        for comment in result.comments:
            counts[comment.severity] = counts.get(comment.severity, 0) + 1
        order = ["critical", "high", "medium", "low", "info"]
        bits = ", ".join(f"{sev}: {counts[sev]}" for sev in order if counts.get(sev))
        lines.append(f"Severity breakdown: {bits}.")
        lines.append("")
        lines.append(f"### Additional findings ({len(leftover)})")
        for index, comment in enumerate(leftover, start=1):
            lines.append("")
            lines.append(
                f"**{index}. [{comment.severity.upper()}] `{comment.file_path}:{comment.line}` — {comment.title}**"
            )
            lines.append("")
            lines.append(comment.body)
            if comment.suggestion:
                lines.append("")
                lines.append(f"*Suggested fix:* {comment.suggestion}")
            if comment.evidence:
                lines.append("")
                lines.append("*Evidence:* " + "; ".join(comment.evidence[:3]))
    lines.append("")
    lines.append(
        "<sub>Generated by RepoPilot AI. Findings are static/heuristic review signals and "
        "should be verified before merging.</sub>"
    )
    return "\n".join(lines)[:65_000]


def post_review_to_github(
    github: GitHubClient,
    *,
    owner: str,
    repo: str,
    pull_number: int,
    result: ReviewResult,
    event: str = "COMMENT",
) -> dict[str, Any]:
    """Post inline comments as a pull-request review, falling back to an issue comment."""

    pull = github.get_pull_request(owner, repo, pull_number)
    commit_id = str((pull.get("head") or {}).get("sha") or "")
    if not commit_id:
        raise GitHubError("GitHub did not return a head commit for this pull request.")
    inline, leftover = build_inline_comments(result)
    body = _summary_body(result, len(inline), leftover)
    try:
        data = github.post_review(
            owner,
            repo,
            pull_number,
            commit_id=commit_id,
            body=body,
            comments=inline,
            event=event,
        )
        return {"mode": "review", "inline_comments": len(inline), "url": data.get("html_url")}
    except GitHubError as exc:
        if exc.status_code != 422 or not inline:
            raise
        # GitHub rejects the whole review if any inline anchor is invalid.
        _eprint("Inline review was rejected (422); retrying as a single issue comment.")
        full_body = comments_to_markdown(result)[:65_000]
        data = github.post_issue_comment(owner, repo, pull_number, full_body)
        return {"mode": "issue_comment", "inline_comments": 0, "url": data.get("html_url")}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def command_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .web.app import create_app

    settings = _settings_with_overrides(args)
    app = create_app(settings)
    print(
        f"RepoPilot AI {__version__} — provider={settings.llm_provider} "
        f"embedding={settings.embedding_backend} vector={settings.vector_backend}\n"
        f"Dashboard: http://{args.host}:{args.port}  (API docs at /docs)",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def command_benchmark(args: argparse.Namespace) -> int:
    settings = _settings_with_overrides(args)
    dataset_path = Path(args.dataset) if args.dataset else default_dataset_path()
    try:
        dataset = load_dataset(dataset_path)
    except BenchmarkError as exc:
        _eprint(f"Error: {exc}")
        return 2
    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()] if args.modes else list(CONFIG_ORDER)
    invalid = [mode for mode in modes if mode not in CONFIG_ORDER]
    if invalid:
        _eprint(
            f"Error: unknown mode(s) {', '.join(invalid)}. Expected: {', '.join(CONFIG_ORDER)}"
        )
        return 2

    def progress(mode: str, index: int, total: int, case: Any, case_eval: Any) -> None:
        if args.quiet:
            return
        print(
            f"[{mode}] {index}/{total} {case.id}: TP={case_eval.tp} FP={case_eval.fp} "
            f"FN={case_eval.fn} ({case_eval.latency_ms:.0f} ms)",
            flush=True,
        )

    try:
        results = run_benchmark(
            dataset,
            settings=settings,
            provider_name=settings.llm_provider,
            modes=modes,
            progress=progress,
        )
    except (BenchmarkError, ProviderError, ValueError, GitHubError) as exc:
        _eprint(f"Benchmark failed: {exc}")
        return 1

    output_dir = Path(args.output) if args.output else settings.reports_dir
    paths = write_reports(results, output_dir)
    if results.provider == "offline":
        print(
            "NOTE: The 'offline' provider is a deterministic rule-based reviewer, not an LLM. "
            "These numbers validate the harness and must not be reported as LLM performance."
        )
    print(
        f"\nBenchmark complete: {results.cases_count} cases, {results.expected_findings} expected "
        f"findings, provider={results.provider}\n"
    )
    header = f"{'configuration':<18} {'precision':>9} {'recall':>8} {'f1':>7} {'fp/pr':>7} {'mean ms':>9} {'tp':>4} {'fp':>4} {'fn':>4}"
    print(header)
    print("-" * len(header))
    for config in results.configs:
        print(
            f"{config.config:<18} {config.precision:>9.3f} {config.recall:>8.3f} {config.f1:>7.3f} "
            f"{config.false_positives_per_pr:>7.3f} {config.mean_latency_ms:>9.1f} "
            f"{config.tp:>4} {config.fp:>4} {config.fn:>4}"
        )
    print("\nReports written:")
    for name, path in paths.items():
        print(f"  {name}: {path}")
    return 0


def command_demo(args: argparse.Namespace) -> int:
    settings = _settings_with_overrides(args)
    try:
        engine = build_engine(settings, in_memory=True)
        from .demo import build_demo_case
        from .reviewer import snapshot_id_for

        case = build_demo_case()
        head_files = case["head_files"]
        result = engine.review(
            repo_full_name=case["repo_full_name"],
            diff=case["diff"],
            files=head_files,
            mode=args.mode,
            title=case["title"],
            description=case["description"],
            pull_number=7,
            pull_title=case["title"],
            snapshot_id=snapshot_id_for(head_files, salt="demo-notes"),
            max_steps=min(args.max_steps, settings.max_agent_steps, 3),
            initial_top_k=settings.rag_top_k,
            followup_top_k=settings.rag_followup_top_k,
        )
    except (ProviderError, ValueError, RuntimeError) as exc:
        _eprint(f"Demo review failed: {exc}")
        return 1
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(comments_to_markdown(result), end="")
        print(
            f"\n_Agent steps: {result.agent.steps_used}/{result.agent.max_steps} "
            f"(stop: {result.agent.stopped_reason}) · retrieved chunks: {len(result.retrieved_context)} · "
            f"static warnings: {len(result.static_findings)} · validation dropped: "
            f"{result.validation.dropped_invalid + result.validation.dropped_out_of_scope + result.validation.dropped_no_evidence + result.validation.dropped_duplicate}_"
        )
    return 0


def command_review(args: argparse.Namespace) -> int:
    settings = _settings_with_overrides(args)
    try:
        owner, repo = _parse_repo_spec(args.repo)
    except ValueError as exc:
        _eprint(f"Error: {exc}")
        return 2
    try:
        engine = build_engine(settings, in_memory=True)
        result = review_github_pull(
            engine,
            settings,
            owner=owner,
            repo=repo,
            pull_number=args.pr,
            mode=args.mode,
            token=args.token or None,
            max_steps=args.max_steps,
        )
    except (GitHubError, ProviderError, ValueError, RuntimeError) as exc:
        _eprint(f"Review failed: {exc}")
        return 1
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(comments_to_markdown(result), end="")
    if args.post:
        github = GitHubClient(
            token=args.token or settings.github_token,
            base_url=settings.github_api_url,
            timeout=settings.github_timeout_seconds,
        )
        try:
            outcome = post_review_to_github(
                github,
                owner=owner,
                repo=repo,
                pull_number=args.pr,
                result=result,
                event=args.event,
            )
        except GitHubError as exc:
            _eprint(f"Posting the review failed: {exc}")
            return 1
        _eprint(
            f"Posted {outcome['mode']} to {canonical_repo_url(owner, repo)}#{args.pr} "
            f"({outcome['inline_comments']} inline comments) {outcome.get('url') or ''}"
        )
    return 0


def _resolve_event_pull_number() -> int | None:
    for name in ("PR_NUMBER", "REPOPILOT_PR_NUMBER"):
        value = (os.getenv(name) or "").strip()
        if value.isdigit():
            return int(value)
    event_path = os.getenv("GITHUB_EVENT_PATH")
    if not event_path or not Path(event_path).exists():
        return None
    try:
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pull_request = payload.get("pull_request")
    if isinstance(pull_request, dict) and pull_request.get("number"):
        return int(pull_request["number"])
    issue = payload.get("issue")
    if isinstance(issue, dict) and issue.get("number") and issue.get("pull_request"):
        return int(issue["number"])
    number = payload.get("number") or payload.get("pull_request_number")
    return int(number) if isinstance(number, int) and number > 0 else None


def command_github_review(args: argparse.Namespace) -> int:
    settings = _settings_with_overrides(args)
    repo_spec = args.repo or os.getenv("GITHUB_REPOSITORY") or ""
    try:
        owner, repo = _parse_repo_spec(repo_spec)
    except ValueError as exc:
        _eprint(f"Error: {exc}")
        return 2
    pull_number = args.pr or _resolve_event_pull_number()
    if not pull_number:
        _eprint(
            "Error: could not determine the pull request number. Pass --pr, set PR_NUMBER, "
            "or run inside a GitHub pull_request event (GITHUB_EVENT_PATH)."
        )
        return 2
    token = args.token or settings.github_token
    if not args.no_post and not token:
        _eprint("Error: posting a review requires GITHUB_TOKEN (or --token). Use --no-post for a dry run.")
        return 2
    try:
        engine = build_engine(settings, in_memory=True)
        result = review_github_pull(
            engine,
            settings,
            owner=owner,
            repo=repo,
            pull_number=pull_number,
            mode=args.mode,
            token=token or None,
            max_steps=args.max_steps,
        )
    except (GitHubError, ProviderError, ValueError, RuntimeError) as exc:
        _eprint(f"Review failed: {exc}")
        return 1
    markdown = comments_to_markdown(result)
    if args.output:
        Path(args.output).write_text(markdown, encoding="utf-8")
    step_summary = os.getenv("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as handle:
                handle.write(markdown + "\n")
        except OSError:
            pass
    print(markdown, end="")
    if args.no_post:
        print("\n_dry run: review not posted (--no-post)_")
        return 0
    github = GitHubClient(
        token=token,
        base_url=settings.github_api_url,
        timeout=settings.github_timeout_seconds,
    )
    try:
        outcome = post_review_to_github(
            github,
            owner=owner,
            repo=repo,
            pull_number=pull_number,
            result=result,
            event=args.event,
        )
    except GitHubError as exc:
        _eprint(f"Posting the review failed: {exc}")
        return 1
    print(
        f"\nPosted {outcome['mode']} to {canonical_repo_url(owner, repo)}#{pull_number} "
        f"({outcome['inline_comments']} inline comments): {outcome.get('url') or ''}",
        flush=True,
    )
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repopilot",
        description=(
            "RepoPilot AI — agentic, RAG-based Python code review. "
            "Default provider 'offline' is a deterministic rule-based reviewer, not an LLM."
        ),
    )
    parser.add_argument("--version", action="version", version=f"repopilot {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_llm_options(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--provider",
            choices=["offline", "ollama", "openai"],
            default=None,
            help="LLM provider (default: REPOPILOT_LLM_PROVIDER or offline)",
        )
        p.add_argument("--model", default=None, help="Model name override for the provider")

    # serve
    serve = sub.add_parser("serve", help="Run the FastAPI dashboard and API")
    serve.add_argument("--host", default=os.getenv("REPOPILOT_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.getenv("REPOPILOT_PORT", "8000")))
    serve.add_argument("--data-dir", default=None)
    serve.add_argument("--log-level", default="info")
    add_llm_options(serve)
    serve.set_defaults(func=command_serve)

    # benchmark
    bench = sub.add_parser("benchmark", help="Run the four-configuration benchmark and write reports")
    bench.add_argument("--dataset", default=None, help="Path to dataset.json")
    bench.add_argument("--output", default=None, help="Directory for reports (default: reports/)")
    bench.add_argument(
        "--modes",
        default=None,
        help="Comma-separated subset of: " + ",".join(CONFIG_ORDER),
    )
    bench.add_argument("--quiet", action="store_true", help="Do not print per-case progress")
    add_llm_options(bench)
    bench.set_defaults(func=command_benchmark)

    # demo
    demo = sub.add_parser("demo", help="Review the bundled demo pull request")
    demo.add_argument("--mode", choices=list(CONFIG_ORDER), default="llm_rag_static")
    demo.add_argument("--max-steps", type=int, default=3)
    demo.add_argument("--json", action="store_true")
    add_llm_options(demo)
    demo.set_defaults(func=command_demo)

    # review
    review = sub.add_parser("review", help="Review a GitHub pull request from the command line")
    review.add_argument("--repo", required=True, help="owner/repo or GitHub URL")
    review.add_argument("--pr", type=int, required=True, help="Pull request number")
    review.add_argument("--mode", choices=list(CONFIG_ORDER), default="llm_rag_static")
    review.add_argument("--max-steps", type=int, default=3)
    review.add_argument("--token", default=None, help="GitHub token (default: GITHUB_TOKEN env)")
    review.add_argument("--json", action="store_true")
    review.add_argument("--post", action="store_true", help="Post the review back to GitHub")
    review.add_argument("--event", choices=["COMMENT", "REQUEST_CHANGES"], default="COMMENT")
    add_llm_options(review)
    review.set_defaults(func=command_review)

    # github-review (Action entry point)
    action = sub.add_parser(
        "github-review",
        help="GitHub Action entry point: review the event PR and post inline comments",
    )
    action.add_argument("--repo", default=None, help="owner/repo (default: GITHUB_REPOSITORY)")
    action.add_argument("--pr", type=int, default=None, help="PR number (default: from event)")
    action.add_argument("--mode", choices=list(CONFIG_ORDER), default=os.getenv("REPOPILOT_MODE", "llm_rag_static"))
    action.add_argument("--max-steps", type=int, default=3)
    action.add_argument("--token", default=None)
    action.add_argument("--no-post", action="store_true", help="Dry run: print the review only")
    action.add_argument("--event", choices=["COMMENT", "REQUEST_CHANGES"], default="COMMENT")
    action.add_argument("--output", default=None, help="Write the markdown review to this path")
    add_llm_options(action)
    action.set_defaults(func=command_github_review)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:  # pragma: no cover
        _eprint("Interrupted")
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
