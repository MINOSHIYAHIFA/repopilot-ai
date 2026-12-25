from __future__ import annotations

import json
from pathlib import Path

import pytest

import repopilot.cli as cli
import repopilot.service as service_module
from repopilot.diff_parser import build_unified_diff, parse_unified_diff
from repopilot.evaluation import BenchmarkCase, BenchmarkDataset, ExpectedFinding, MatchingConfig
from repopilot.github import GitHubError
from repopilot.llm import ProviderError
from repopilot.models import ReviewComment, ReviewResult

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

DIFF_FILES = {
    "app/mod.py": "def run():\n    a = 1\n    b = 2\n    return a + b\n",
}


def make_review(*comments: ReviewComment) -> ReviewResult:
    diff = parse_unified_diff(build_unified_diff({}, DIFF_FILES))
    return ReviewResult(
        repo_full_name="acme/demo",
        pull_number=9,
        pull_title="Add mod",
        mode="llm_rag_static",
        provider="offline",
        model="rules-v1",
        diff=diff,
        comments=list(comments),
    )


def make_comment(
    line: int,
    *,
    title: str = "Issue title",
    severity: str = "high",
    category: str = "bug",
    end_line: int | None = None,
    source: str = "llm",
    rule_id: str | None = None,
    evidence: list[str] | None = None,
) -> ReviewComment:
    return ReviewComment(
        id=f"c-{line}-{title}".replace(" ", "-"),
        file_path="app/mod.py",
        line=line,
        end_line=end_line,
        severity=severity,
        category=category,
        title=title,
        body="A detailed explanation of the issue on this line.",
        suggestion="Apply this fix.",
        evidence=evidence if evidence is not None else [f"app/mod.py:{line}"],
        confidence=0.8,
        source=source,
        rule_id=rule_id,
    )


class FakePostingGitHub:
    def __init__(self, *, post_review_error: GitHubError | None = None, head_sha: str = "abc123"):
        self.post_review_error = post_review_error
        self.head_sha = head_sha
        self.review_calls: list[dict] = []
        self.issue_calls: list[dict] = []

    def get_pull_request(self, owner, repo, number):
        return {"number": number, "head": {"sha": self.head_sha}}

    def post_review(self, owner, repo, number, *, commit_id, body, comments, event="COMMENT"):
        self.review_calls.append(
            {"owner": owner, "repo": repo, "number": number, "commit_id": commit_id, "body": body, "comments": comments, "event": event}
        )
        if self.post_review_error is not None:
            raise self.post_review_error
        return {"html_url": "https://github.com/acme/demo/pull/9#pullrequestreview-1"}

    def post_issue_comment(self, owner, repo, number, body):
        self.issue_calls.append({"owner": owner, "repo": repo, "number": number, "body": body})
        return {"html_url": "https://github.com/acme/demo/pull/9#issuecomment-2"}


class FakePullGitHub(FakePostingGitHub):
    """Fake GitHub client covering both review fetching and review posting."""

    def list_pull_request_files(self, owner, repo, number, *, max_files=300):
        return [
            {
                "filename": "pkg/loader.py",
                "status": "added",
                "patch": "@@ -0,0 +1,2 @@\n+import pickle\n+data = pickle.loads(blob)\n",
                "additions": 2,
            }
        ]

    def download_tarball(self, owner, repo, ref, **kwargs):
        return {
            "pkg/loader.py": "import pickle\ndata = pickle.loads(blob)\n",
            "pkg/helpers.py": "def helper(value):\n    return value\n",
        }


# ---------------------------------------------------------------------------
# Repo spec parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("acme/demo", ("acme", "demo")),
        ("https://github.com/acme/demo", ("acme", "demo")),
        ("https://github.com/acme/demo.git", ("acme", "demo")),
        ("github.com/acme/demo", ("acme", "demo")),
    ],
)
def test_parse_repo_spec(value, expected):
    assert cli._parse_repo_spec(value) == expected


@pytest.mark.parametrize("value", ["", "   ", "acme", "a/b/c", "https://gitlab.com/acme/demo", "https://github.com/acme"])
def test_parse_repo_spec_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        cli._parse_repo_spec(value)


# ---------------------------------------------------------------------------
# Inline comment building and posting
# ---------------------------------------------------------------------------


def test_build_inline_comments_anchors_to_new_side_lines():
    anchored = make_comment(2, evidence=["app/mod.py:2 sets a", "app/mod.py:3 sets b", "third", "fourth"])
    ranged = make_comment(3, title="Range issue", end_line=4, source="static", rule_id="B301")
    outside = make_comment(40, title="Outside diff")
    end_outside = make_comment(4, title="Bad range", end_line=99)

    inline, leftover = cli.build_inline_comments(make_review(anchored, ranged, outside, end_outside))

    assert [item["line"] for item in inline] == [2, 4, 4]
    first = inline[0]
    assert first == {
        "path": "app/mod.py",
        "line": 2,
        "side": "RIGHT",
        "body": first["body"],
    }
    body = first["body"]
    assert "**RepoPilot AI · HIGH · bug** — Issue title" in body
    assert "A detailed explanation" in body
    assert "**Suggested fix:** Apply this fix." in body
    assert "**Evidence:** app/mod.py:2 sets a; app/mod.py:3 sets b; third" in body
    assert "fourth" not in body  # only the first three evidence items
    assert "<sub>llm · confidence 0.80</sub>" in body

    # A multi-line comment includes start_line/start_side only when both ends
    # are part of the new-side diff.
    second = inline[1]
    assert second["start_line"] == 3 and second["start_side"] == "RIGHT"
    assert second["line"] == 4 and second["side"] == "RIGHT"
    assert "static · rule B301" in second["body"]

    third = inline[2]
    assert "start_line" not in third and third["line"] == 4

    # A multi-line hint whose end line is outside the diff is still anchored
    # at its start line, without a start_line range.
    assert [comment.title for comment in leftover] == ["Outside diff"]


def test_build_inline_comments_respects_limit():
    comments = [make_comment(line) for line in range(1, 6)]
    comments[0].line = 1
    inline, leftover = cli.build_inline_comments(make_review(*comments), limit=2)
    assert len(inline) == 2 and len(leftover) == 3


def test_summary_body_includes_leftover_findings_and_empty_message():
    comments = [
        make_comment(2, title="Anchored issue"),
        make_comment(39, title="Outside issue", severity="critical", category="security"),
        make_comment(38, title="Unanchored issue", severity="low", category="style"),
    ]
    result = make_review(*comments)

    from repopilot.validation import comments_to_markdown

    markdown = comments_to_markdown(result)
    assert "Outside issue" in markdown

    inline, leftover = cli.build_inline_comments(result)
    body = cli._summary_body(result, len(inline), leftover)
    assert "## RepoPilot AI review — acme/demo PR #9" in body
    assert "**Mode:** `llm_rag_static` · **Provider:** `offline` (`rules-v1`)" in body
    assert "### Additional findings (2)" in body
    assert "Outside issue" in body and "Unanchored issue" in body
    assert "Severity breakdown: critical: 1, high: 1, low: 1." in body

    empty = cli._summary_body(make_review(), 0, [])
    assert "No issues were found on the changed lines." in empty
    assert "Additional findings" not in empty


def test_post_review_to_github_posts_inline_review():
    github = FakePostingGitHub()
    result = make_review(make_comment(2), make_comment(39, title="Outside"))

    outcome = cli.post_review_to_github(github, owner="acme", repo="demo", pull_number=9, result=result)

    assert outcome == {
        "mode": "review",
        "inline_comments": 1,
        "url": "https://github.com/acme/demo/pull/9#pullrequestreview-1",
    }
    assert len(github.review_calls) == 1 and github.issue_calls == []
    call = github.review_calls[0]
    assert call["commit_id"] == "abc123" and call["event"] == "COMMENT"
    assert call["comments"][0]["line"] == 2
    assert "Additional findings (1)" in call["body"] and "Outside" in call["body"]
    assert call["body"].endswith("</sub>")


def test_post_review_to_github_falls_back_to_issue_comment_on_422():
    github = FakePostingGitHub(post_review_error=GitHubError("Unprocessable", status_code=422))
    result = make_review(make_comment(2), make_comment(39, title="Outside"))

    outcome = cli.post_review_to_github(
        github, owner="acme", repo="demo", pull_number=9, result=result, event="REQUEST_CHANGES"
    )

    assert outcome == {
        "mode": "issue_comment",
        "inline_comments": 0,
        "url": "https://github.com/acme/demo/pull/9#issuecomment-2",
    }
    assert github.review_calls[0]["event"] == "REQUEST_CHANGES"
    assert len(github.issue_calls) == 1
    body = github.issue_calls[0]["body"]
    assert "Outside" in body and "## RepoPilot AI review" in body


def test_post_review_to_github_does_not_fall_back_for_other_errors_or_no_inline():
    github = FakePostingGitHub(post_review_error=GitHubError("Server error", status_code=500))
    with pytest.raises(GitHubError, match="Server error"):
        cli.post_review_to_github(github, owner="acme", repo="demo", pull_number=9, result=make_review(make_comment(2)))
    assert github.issue_calls == []

    # With no inline comments there is nothing to reject; a 422 is raised.
    rejected = FakePostingGitHub(post_review_error=GitHubError("Unprocessable", status_code=422))
    with pytest.raises(GitHubError, match="Unprocessable"):
        cli.post_review_to_github(rejected, owner="acme", repo="demo", pull_number=9, result=make_review(make_comment(39)))
    assert rejected.issue_calls == []

    missing_sha = FakePostingGitHub(head_sha="")
    with pytest.raises(GitHubError, match="head commit"):
        cli.post_review_to_github(missing_sha, owner="acme", repo="demo", pull_number=9, result=make_review(make_comment(2)))


# ---------------------------------------------------------------------------
# Event resolution
# ---------------------------------------------------------------------------


def test_resolve_event_pull_number_prefers_env_and_parses_event_payload(tmp_path, monkeypatch):
    monkeypatch.delenv("PR_NUMBER", raising=False)
    monkeypatch.delenv("REPOPILOT_PR_NUMBER", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    assert cli._resolve_event_pull_number() is None

    monkeypatch.setenv("PR_NUMBER", "42")
    assert cli._resolve_event_pull_number() == 42
    monkeypatch.setenv("PR_NUMBER", "not-a-number")
    monkeypatch.setenv("REPOPILOT_PR_NUMBER", "43")
    assert cli._resolve_event_pull_number() == 43
    monkeypatch.delenv("REPOPILOT_PR_NUMBER")
    monkeypatch.delenv("PR_NUMBER")

    event_path = tmp_path / "event.json"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    def payload(value) -> int | None:
        event_path.write_text(json.dumps(value), encoding="utf-8")
        return cli._resolve_event_pull_number()

    assert payload({"pull_request": {"number": 7}}) == 7
    assert payload({"issue": {"number": 8, "pull_request": {"url": "x"}}}) == 8
    assert payload({"issue": {"number": 9}}) is None
    assert payload({"number": 10}) == 10
    assert payload({"pull_request_number": 11}) == 11
    assert payload({"number": -1}) is None
    assert payload({"number": "12"}) is None

    event_path.write_text("{broken", encoding="utf-8")
    assert cli._resolve_event_pull_number() is None
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing.json"))
    assert cli._resolve_event_pull_number() is None


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def offline_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in [
        "REPOPILOT_LLM_PROVIDER",
        "REPOPILOT_LLM_MODEL",
        "REPOPILOT_DATA_DIR",
        "REPOPILOT_REPORTS_DIR",
        "GITHUB_REPOSITORY",
        "GITHUB_TOKEN",
        "REPOPILOT_GITHUB_TOKEN",
        "PR_NUMBER",
        "REPOPILOT_PR_NUMBER",
        "GITHUB_EVENT_PATH",
        "GITHUB_STEP_SUMMARY",
    ]:
        monkeypatch.delenv(name, raising=False)


def write_dataset(path: Path) -> Path:
    base = {"pkg/store.py": "def default_items():\n    return []\n"}
    head = {
        **base,
        "pkg/mod.py": (
            "import pickle\n"
            "\n"
            "\n"
            "def load(blob, items=[]):\n"
            "    try:\n"
            "        data = pickle.loads(blob)\n"
            "    except:\n"
            "        return items\n"
            "    return data\n"
        ),
    }
    dataset = BenchmarkDataset(
        name="cli-tiny",
        matching=MatchingConfig(),
        cases=[
            BenchmarkCase(
                id="case-one",
                project="mini",
                source="injected",
                title="Add loader",
                description="Adds a loader.",
                base_files=base,
                head_files=head,
                diff=build_unified_diff(base, head),
                expected=[
                    ExpectedFinding(
                        id="e1", file_path="pkg/mod.py", line=4, category="bug", severity="medium", title="Mutable default"
                    ),
                    ExpectedFinding(
                        id="e2", file_path="pkg/mod.py", line=6, category="security", severity="high", title="Unsafe pickle"
                    ),
                ],
            )
        ],
    )
    path.write_text(dataset.model_dump_json(), encoding="utf-8")
    return path


def test_cli_demo_prints_markdown_and_json(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)

    assert cli.main(["demo", "--mode", "llm_rag_static"]) == 0
    out = capsys.readouterr().out
    assert "## RepoPilot AI review" in out and "repopilot/demo-notes" in out
    assert "_Agent steps:" in out and "retrieved chunks:" in out
    # In-memory engine should not leave a workspace data directory behind.
    assert not (tmp_path / "data").exists() or not any((tmp_path / "data").rglob("*.db"))

    assert cli.main(["demo", "--mode", "static_only", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "static_only" and payload["provider"] == "static-only"
    assert len(payload["comments"]) > 0
    assert all(item["source"] == "static" for item in payload["comments"])


def test_cli_demo_handles_provider_failure(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise ProviderError("no model available")

    monkeypatch.setattr("repopilot.factory.create_provider", boom)
    assert cli.main(["demo", "--provider", "ollama"]) == 1
    captured = capsys.readouterr()
    assert "Demo review failed: no model available" in captured.err


def test_cli_benchmark_writes_reports_and_notes_offline_provider(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    dataset = write_dataset(tmp_path / "dataset.json")
    output = tmp_path / "out"

    code = cli.main(
        [
            "benchmark",
            "--dataset",
            str(dataset),
            "--output",
            str(output),
            "--provider",
            "offline",
            "--modes",
            "static_only,llm_rag_static",
            "--quiet",
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "not an LLM" in captured.out
    assert "static_only" in captured.out and "llm_rag_static" in captured.out
    assert "[static_only]" not in captured.out  # --quiet suppresses progress

    for name in [
        "benchmark_results.json",
        "benchmark_table.csv",
        "evaluation_report.md",
        "charts/precision_recall.svg",
        "charts/false_positives_per_pr.svg",
        "charts/latency.svg",
    ]:
        assert (output / name).is_file(), name

    results = json.loads((output / "benchmark_results.json").read_text(encoding="utf-8"))
    assert results["provider"] == "offline" and results["dataset_name"] == "cli-tiny"
    assert [config["config"] for config in results["configs"]] == ["static_only", "llm_rag_static"]
    assert results["expected_findings"] == 2 and results["cases_count"] == 1


def test_cli_benchmark_progress_and_error_paths(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REPOPILOT_REPORTS_DIR", str(tmp_path / "default-reports"))
    dataset = write_dataset(tmp_path / "dataset.json")

    assert cli.main(["benchmark", "--dataset", str(dataset), "--output", str(tmp_path / "o1"), "--modes", "llm_only"]) == 0
    out = capsys.readouterr().out
    assert "[llm_only] 1/1 case-one: TP=" in out

    assert cli.main(["benchmark", "--dataset", str(tmp_path / "missing.json")]) == 2
    assert "Benchmark dataset not found" in capsys.readouterr().err

    assert cli.main(["benchmark", "--dataset", str(dataset), "--modes", "llm_only,bogus"]) == 2
    assert "unknown mode(s) bogus" in capsys.readouterr().err

    # A failing provider is surfaced as exit code 1 with a clear error.
    def boom(name, settings):
        raise ProviderError("provider unavailable")

    monkeypatch.setattr("repopilot.evaluation.create_provider", boom)
    assert cli.main(["benchmark", "--dataset", str(dataset), "--modes", "llm_only", "--provider", "ollama"]) == 1
    assert "Benchmark failed: provider unavailable" in capsys.readouterr().err


def test_cli_benchmark_defaults_to_checked_in_dataset(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    monkeypatch.setenv("REPOPILOT_REPORTS_DIR", str(tmp_path / "reports"))

    code = cli.main(["benchmark", "--modes", "static_only", "--quiet"])
    assert code == 0, capsys.readouterr().err
    results = json.loads((tmp_path / "reports" / "benchmark_results.json").read_text(encoding="utf-8"))
    assert results["cases_count"] == 16 and results["expected_findings"] == 16
    assert [config["config"] for config in results["configs"]] == ["static_only"]


def test_cli_github_review_dry_run_and_validation(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    fake = FakePullGitHub()
    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: fake)

    output_path = tmp_path / "review.md"
    code = cli.main(
        [
            "github-review",
            "--repo",
            "acme/demo",
            "--pr",
            "9",
            "--mode",
            "llm_rag_static",
            "--no-post",
            "--output",
            str(output_path),
        ]
    )
    assert code == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert "## RepoPilot AI review" in out and "_dry run: review not posted (--no-post)_" in out
    assert output_path.read_text(encoding="utf-8").startswith("## RepoPilot AI review")
    assert fake.review_calls == [] and fake.issue_calls == []

    # Missing repo / PR number are usage errors.
    assert cli.main(["github-review", "--no-post"]) == 2
    assert "Repository is required" in capsys.readouterr().err
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/demo")
    assert cli.main(["github-review", "--no-post"]) == 2
    assert "could not determine the pull request number" in capsys.readouterr().err

    # Posting requires a token unless --no-post is given.
    monkeypatch.setenv("PR_NUMBER", "9")
    assert cli.main(["github-review"]) == 2
    assert "requires GITHUB_TOKEN" in capsys.readouterr().err


def test_cli_github_review_posts_and_writes_step_summary(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    fake = FakePullGitHub()
    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setattr(cli, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/demo")
    monkeypatch.setenv("PR_NUMBER", "9")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    code = cli.main(["github-review", "--mode", "llm_rag_static", "--event", "REQUEST_CHANGES"])
    assert code == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert "Posted review to https://github.com/acme/demo#9" in out
    assert summary.read_text(encoding="utf-8").startswith("## RepoPilot AI review")
    assert len(fake.review_calls) == 1
    assert fake.review_calls[0]["event"] == "REQUEST_CHANGES"
    assert fake.review_calls[0]["commit_id"] == "abc123"
    inline = fake.review_calls[0]["comments"]
    assert any(item["path"] == "pkg/loader.py" and item["line"] == 2 for item in inline)


def test_cli_github_review_reports_fetch_and_post_failures(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)

    class FailingFetch(FakePullGitHub):
        def get_pull_request(self, owner, repo, number):
            raise GitHubError("not found", 404)

    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: FailingFetch())
    assert cli.main(["github-review", "--repo", "acme/demo", "--pr", "9", "--no-post"]) == 1
    assert "Review failed: not found" in capsys.readouterr().err

    fake = FakePullGitHub(post_review_error=GitHubError("cannot post", 403))
    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setattr(cli, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    assert cli.main(["github-review", "--repo", "acme/demo", "--pr", "9"]) == 1
    captured = capsys.readouterr()
    assert "Posting the review failed: cannot post" in captured.err


def test_cli_review_plain_post_and_json(monkeypatch, tmp_path, capsys):
    offline_env(monkeypatch, tmp_path)
    fake = FakePullGitHub()
    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setattr(cli, "GitHubClient", lambda **kwargs: fake)

    assert cli.main(["review", "--repo", "acme/demo", "--pr", "9", "--mode", "static_only", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["repo_full_name"] == "acme/demo" and payload["pull_number"] == 9
    assert payload["mode"] == "static_only"
    assert fake.review_calls == []

    assert cli.main(["review", "--repo", "acme/demo", "--pr", "9", "--mode", "llm_rag_static", "--post"]) == 0
    captured = capsys.readouterr()
    assert "## RepoPilot AI review" in captured.out
    assert "Posted review to https://github.com/acme/demo#9" in captured.err
    assert len(fake.review_calls) == 1

    assert cli.main(["review", "--repo", "not a repo", "--pr", "9"]) == 2
    assert "Error:" in capsys.readouterr().err


def test_default_paths_honor_env_and_fall_back_to_working_directory(monkeypatch, tmp_path):
    from repopilot.config import default_dataset_path, default_reports_dir

    monkeypatch.delenv("REPOPILOT_REPORTS_DIR", raising=False)
    monkeypatch.delenv("REPOPILOT_DATASET", raising=False)
    monkeypatch.chdir(tmp_path)
    # Source checkout: bundled dataset is found and reports sit beside it.
    bundled = default_dataset_path()
    assert bundled.is_file() and bundled.name == "dataset.json"
    assert default_reports_dir().name == "reports"

    custom_reports = tmp_path / "custom-reports"
    custom_dataset = tmp_path / "custom.json"
    monkeypatch.setenv("REPOPILOT_REPORTS_DIR", str(custom_reports))
    monkeypatch.setenv("REPOPILOT_DATASET", str(custom_dataset))
    assert default_reports_dir() == custom_reports
    assert default_dataset_path() == custom_dataset  # explicit env wins even before it exists

    # Installed-package layout: no bundled benchmarks next to the module, so
    # the current working directory is used.
    monkeypatch.delenv("REPOPILOT_DATASET", raising=False)
    monkeypatch.setattr("repopilot.config.PROJECT_ROOT", tmp_path / "site-packages" / "repo")
    (tmp_path / "benchmarks").mkdir()
    local_dataset = tmp_path / "benchmarks" / "dataset.json"
    local_dataset.write_text("{}", encoding="utf-8")
    assert default_dataset_path() == local_dataset


def test_build_parser_has_expected_subcommands_and_version():
    parser = cli.build_parser()
    for name in ["serve", "benchmark", "demo", "review", "github-review"]:
        assert name in parser._subparsers._group_actions[0].choices
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--version"])
    assert excinfo.value.code == 0
