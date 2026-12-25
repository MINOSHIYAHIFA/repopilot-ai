from __future__ import annotations

import io
import tarfile

import httpx
import pytest

from repopilot.config import Settings
from repopilot.factory import build_engine
from repopilot.github import (
    GitHubClient,
    GitHubError,
    canonical_repo_url,
    extract_python_from_tarball,
    parse_repo_url,
    pull_summary_from_api,
)
from repopilot.service import ReviewService, review_github_pull
from repopilot.storage import AppStore


def make_tarball(files: dict[str, str | bytes], *, prefix: str = "acme-demo-abc123", extra: list[tarfile.TarInfo] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            info = tarfile.TarInfo(name=f"{prefix}/{path}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extra or []:
            archive.addfile(info)
    return buffer.getvalue()


def mock_client(handler, *, token: str = "ghp_test") -> GitHubClient:
    return GitHubClient(
        token=token,
        base_url="https://api.github.test",
        timeout=5.0,
        transport=httpx.MockTransport(handler),
    )


# ---------------------------------------------------------------------------
# URL handling and payload helpers
# ---------------------------------------------------------------------------


def test_parse_repo_url_accepts_canonical_forms():
    assert parse_repo_url("https://github.com/acme/demo") == ("acme", "demo")
    assert parse_repo_url("https://www.github.com/acme/demo.git") == ("acme", "demo")
    assert parse_repo_url("http://github.com/acme/demo/") == ("acme", "demo")
    assert parse_repo_url("github.com/acme/demo") == ("acme", "demo")
    assert parse_repo_url("  https://GitHub.com/Acme-1/demo.py  ") == ("Acme-1", "demo.py")
    assert canonical_repo_url("acme", "demo") == "https://github.com/acme/demo"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "acme/demo",
        "https://gitlab.com/acme/demo",
        "https://github.com/acme",
        "https://github.com/acme/demo/tree/main",
        "https://github.com/acme/demo/pulls",
        "https://github.com/acme/bad name",
        "https://github.com/../demo",
        "ftp://github.com/acme/demo",
    ],
)
def test_parse_repo_url_rejects_non_canonical_values(value):
    with pytest.raises(ValueError):
        parse_repo_url(value)


def test_pull_summary_from_api_applies_defaults():
    summary = pull_summary_from_api(
        {
            "number": 12,
            "title": "Add feature",
            "user": {"login": "octocat"},
            "state": "open",
            "html_url": "https://github.com/acme/demo/pull/12",
            "head": {"sha": "abc", "ref": "feature"},
            "base": {"ref": "main"},
            "additions": 10,
            "deletions": 2,
            "changed_files": 3,
            "created_at": "2026-01-01T00:00:00Z",
        }
    )
    assert summary.number == 12 and summary.title == "Add feature"
    assert summary.author == "octocat" and summary.state == "open"
    assert summary.head_sha == "abc" and summary.base_ref == "main" and summary.head_ref == "feature"
    assert (summary.additions, summary.deletions, summary.changed_files) == (10, 2, 3)
    assert summary.created_at == "2026-01-01T00:00:00Z" and summary.updated_at is None

    sparse = pull_summary_from_api({})
    assert sparse.number == 0 and sparse.title == "(untitled)" and sparse.author == "unknown"
    assert sparse.state == "open" and sparse.head_sha == "" and sparse.url is None


# ---------------------------------------------------------------------------
# GitHubClient error handling
# ---------------------------------------------------------------------------


def test_request_headers_and_success_shapes():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "accept": request.headers.get("accept"),
                "user_agent": request.headers.get("user-agent"),
                "api_version": request.headers.get("x-github-api-version"),
            }
        )
        if request.url.path.endswith("/empty"):
            return httpx.Response(204)
        if request.url.path.endswith("/bad-shape"):
            return httpx.Response(200, json=[1, 2, 3])
        return httpx.Response(200, json={"id": 1, "full_name": "acme/demo"})

    client = mock_client(handler, token="secret-token")
    assert client.get_repo("acme", "demo") == {"id": 1, "full_name": "acme/demo"}
    assert seen[0]["url"] == "https://api.github.test/repos/acme/demo"
    assert seen[0]["auth"] == "Bearer secret-token"
    assert seen[0]["accept"] == "application/vnd.github+json"
    assert seen[0]["user_agent"] == "RepoPilot-AI"
    assert seen[0]["api_version"] == "2022-11-28"

    with pytest.raises(GitHubError, match="unexpected repository payload"):
        client.get_repo("acme", "bad-shape")

    # A client without a token does not send an Authorization header.
    anonymous = mock_client(handler, token="")
    assert anonymous.get_repo("acme", "demo") == {"id": 1, "full_name": "acme/demo"}
    assert seen[-1]["auth"] is None

    # Unauthenticated download is also allowed (public repositories).
    tarball = make_tarball({"pkg/a.py": "x = 1\n"})
    anon_download = mock_client(lambda request: httpx.Response(200, content=tarball), token="")
    assert anon_download.download_tarball("acme", "demo", "main") == {"pkg/a.py": "x = 1\n"}


def test_client_maps_http_errors_to_actionable_messages():
    def client_for(status: int, *, body: str | None = None, json_body=None, headers=None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if json_body is not None:
                return httpx.Response(status, json=json_body, headers=headers)
            return httpx.Response(status, text=body or "", headers=headers)

        return mock_client(handler)

    with pytest.raises(GitHubError, match="rejected the access token \\(401\\)") as exc:
        client_for(401).get_repo("acme", "demo")
    assert exc.value.status_code == 401

    with pytest.raises(GitHubError, match="rate limit exceeded") as exc:
        client_for(403, json_body={"message": "API rate limit exceeded"}, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1700000000"}).get_repo("acme", "demo")
    assert exc.value.status_code == 403
    assert "1700000000" in exc.value.message

    with pytest.raises(GitHubError, match="denied access \\(403\\).*Resource not accessible") as exc:
        client_for(403, json_body={"message": "Resource not accessible by integration"}).get_repo("acme", "demo")
    assert exc.value.status_code == 403

    with pytest.raises(GitHubError, match="not found \\(404\\)") as exc:
        client_for(404).get_repo("acme", "missing")
    assert exc.value.status_code == 404

    with pytest.raises(GitHubError, match="could not process the request \\(422\\): Unprocessable") as exc:
        client_for(422, json_body={"message": "Unprocessable Entity"}).get_repo("acme", "demo")
    assert exc.value.status_code == 422

    with pytest.raises(GitHubError, match="request failed \\(HTTP 500\\): server error") as exc:
        client_for(500, json_body={"message": "server error"}).get_repo("acme", "demo")
    assert exc.value.status_code == 500

    with pytest.raises(GitHubError, match="request failed \\(HTTP 502\\)$") as exc:
        client_for(502, body="<html>bad gateway</html>").get_repo("acme", "demo")
    assert exc.value.status_code == 502

    with pytest.raises(GitHubError, match="unexpected non-JSON response"):
        client_for(200, body="<html>not json</html>").get_repo("acme", "demo")


def test_client_maps_network_failures_to_github_error():
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(GitHubError, match="timed out"):
        mock_client(timeout).get_repo("acme", "demo")

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(GitHubError, match="Could not reach GitHub: ConnectError"):
        mock_client(unreachable).get_repo("acme", "demo")

    def bad_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(GitHubError, match="archive timed out"):
        mock_client(bad_timeout).download_tarball("acme", "demo", "main")


def test_list_pull_requests_and_files_pagination():
    requested: list[tuple[str, int | None, int | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append((request.url.path, request.url.params.get("page"), request.url.params.get("per_page")))
        if request.url.path.endswith("/pulls"):
            assert request.url.params["state"] == "open"
            return httpx.Response(200, json=[{"number": 1, "title": "A"}, "garbage", {"number": 2, "title": "B"}])
        page = request.url.params.get("page")
        if page == "1":
            return httpx.Response(200, json=[{"filename": f"f{i}.py"} for i in range(100)])
        return httpx.Response(200, json=[{"filename": f"g{i}.py"} for i in range(25)])

    client = mock_client(handler)
    pulls = client.list_pull_requests("acme", "demo", state="open", per_page=500)
    assert [pull["number"] for pull in pulls] == [1, 2]
    assert requested[0][1:] == (None, "100")  # first page has no page param; per_page is clamped

    files = client.list_pull_request_files("acme", "demo", 4, max_files=120)
    assert len(files) == 120
    assert files[0]["filename"] == "f0.py" and files[-1]["filename"] == "g19.py"
    assert [item[1] for item in requested[1:]] == ["1", "2"]


def test_list_methods_reject_unexpected_payload_shapes():
    client = mock_client(lambda request: httpx.Response(200, json={"not": "a list"}))
    with pytest.raises(GitHubError, match="unexpected pull request payload"):
        client.list_pull_requests("acme", "demo")
    with pytest.raises(GitHubError, match="unexpected pull request files payload"):
        client.list_pull_request_files("acme", "demo", 1)

    list_client = mock_client(lambda request: httpx.Response(200, json=[1, 2, 3]))
    with pytest.raises(GitHubError, match="unexpected pull request payload"):
        list_client.get_pull_request("acme", "demo", 1)


# ---------------------------------------------------------------------------
# Tarball extraction
# ---------------------------------------------------------------------------


def test_extract_python_from_tarball_filters_non_python_vendored_and_unsafe_entries():
    archive = make_tarball(
        {
            "pkg/app.py": "print('hello')\n",
            "pkg/sub/util.py": "def util():\n    return 1\n",
            "README.md": "# docs\n",
            ".venv/lib/site.py": "x = 1\n",
            "node_modules/pkg/index.py": "x = 1\n",
            "build/generated.py": "x = 1\n",
            "pkg/binary.py": b"\x00\x01\x02",
            "pkg/empty.py": "",
        }
    )
    files = extract_python_from_tarball(io.BytesIO(archive))
    assert files == {
        "pkg/app.py": "print('hello')\n",
        "pkg/sub/util.py": "def util():\n    return 1\n",
        "pkg/empty.py": "",
    }


def test_extract_python_from_tarball_enforces_size_and_file_limits():
    archive = make_tarball(
        {
            "a.py": "x = 1\n",
            "b.py": "y = 2\n",
            "big.py": "z = 0\n" * 100,
        }
    )
    files = extract_python_from_tarball(io.BytesIO(archive), max_files=1, max_file_bytes=20)
    assert files == {"a.py": "x = 1\n"}

    files = extract_python_from_tarball(io.BytesIO(archive), max_file_bytes=20)
    assert set(files) == {"a.py", "b.py"}

    with pytest.raises(GitHubError, match="No Python source files"):
        extract_python_from_tarball(io.BytesIO(make_tarball({"docs/readme.md": "hi"})))


def test_extract_python_from_tarball_ignores_root_level_files_and_traversal():
    # Files at the archive root (no top-level directory) are skipped.
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"x = 1\n"
        info = tarfile.TarInfo(name="notes.py")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    with pytest.raises(GitHubError, match="No Python source files"):
        extract_python_from_tarball(io.BytesIO(buffer.getvalue()))

    link = tarfile.TarInfo(name="acme-demo-abc123/pkg/link.py")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    archive = make_tarball({"pkg/real.py": "x = 1\n"}, extra=[link])
    assert extract_python_from_tarball(io.BytesIO(archive)) == {"pkg/real.py": "x = 1\n"}


def test_extract_python_from_tarball_rejects_traversal_member_names():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in [
            ("acme-demo-abc123/pkg/real.py", "x = 1\n"),
            ("acme-demo-abc123/pkg/../evil.py", "y = 2\n"),
        ]:
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    assert extract_python_from_tarball(io.BytesIO(buffer.getvalue())) == {"pkg/real.py": "x = 1\n"}


def test_download_tarball_reports_invalid_archives():
    with pytest.raises(GitHubError, match="invalid repository archive"):
        client = mock_client(lambda request: httpx.Response(200, content=b"not a tarball"))
        client.download_tarball("acme", "demo", "main")


def test_download_tarball_streams_archive_and_reports_api_errors():
    archive = make_tarball({"pkg/app.py": "print('hi')\n"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/tarball/refs/pull/9/head"
        # GitHub rejects application/x-gzip with HTTP 415; the archive endpoint
        # expects the same JSON media type as the rest of the REST API.
        assert request.headers["accept"] == "application/vnd.github+json"
        assert request.headers["authorization"] == "Bearer ghp_test"
        return httpx.Response(200, content=archive, headers={"content-type": "application/x-gzip"})

    files = mock_client(handler).download_tarball("acme", "demo", "refs/pull/9/head")
    assert files == {"pkg/app.py": "print('hi')\n"}

    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    with pytest.raises(GitHubError, match="not found \\(404\\)") as exc:
        mock_client(not_found).download_tarball("acme", "demo", "deadbeef")
    assert exc.value.status_code == 404

    # A streamed error response (the real network shape) must be read before
    # the shared status mapper tries to parse its JSON message.
    def streamed_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            415,
            stream=httpx.ByteStream(b'{"message": "Unsupported Accept header"}'),
            headers={"content-type": "application/json"},
        )

    with pytest.raises(GitHubError, match="HTTP 415.*Unsupported Accept header") as exc:
        mock_client(streamed_error).download_tarball("acme", "demo", "main")
    assert exc.value.status_code == 415

    def too_big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=archive)

    with pytest.raises(GitHubError, match="too large"):
        mock_client(too_big).download_tarball("acme", "demo", "main", max_total_bytes=10)

    def invalid(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"this is not gzip")

    with pytest.raises(GitHubError, match="invalid repository archive"):
        mock_client(invalid).download_tarball("acme", "demo", "main")


# ---------------------------------------------------------------------------
# review_github_pull and ReviewService
# ---------------------------------------------------------------------------

PULL_JSON = {
    "number": 9,
    "title": "Add loader",
    "body": "Adds a loader module.",
    "html_url": "https://github.com/acme/demo/pull/9",
    "head": {"sha": "abc123def", "ref": "feature"},
    "base": {"ref": "main", "repo": {"full_name": "acme/demo", "html_url": "https://github.com/acme/demo"}},
}
PATCH = """@@ -0,0 +1,4 @@
+import pickle
+
+def load(blob, items=[]):
+    return pickle.loads(blob)
"""
TARBALL = make_tarball(
    {
        "pkg/loader.py": "import pickle\n\n\ndef load(blob, items=[]):\n    return pickle.loads(blob)\n",
        "pkg/helpers.py": "def helper(value):\n    return value\n",
    }
)


def github_handler(calls: list[str], *, tarball_fail_first: bool = False):
    archive_requests = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/repos/acme/demo/pulls/9":
            return httpx.Response(200, json=PULL_JSON)
        if request.url.path == "/repos/acme/demo/pulls/9/files":
            return httpx.Response(
                200,
                json=[
                    {"filename": "pkg/loader.py", "status": "added", "patch": PATCH, "additions": 4, "deletions": 0},
                    {"filename": "README.md", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"},
                    {"filename": "scripts/old.py", "previous_filename": "tools/old.py", "status": "renamed", "patch": "@@ -1 +1 @@\n-x = 1\n+x = 2"},
                ],
            )
        if request.url.path.startswith("/repos/acme/demo/tarball/"):
            archive_requests["count"] += 1
            if tarball_fail_first and archive_requests["count"] == 1:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, content=TARBALL)
        return httpx.Response(404, json={"message": "unexpected route"})

    return handler


def test_review_github_pull_reviews_python_changes_with_offline_engine(settings):
    calls: list[str] = []
    github = mock_client(github_handler(calls))
    engine = build_engine(settings, in_memory=True)

    result = review_github_pull(
        engine,
        settings,
        owner="acme",
        repo="demo",
        pull_number=9,
        mode="llm_rag_static",
        client=github,
    )

    assert result.repo_full_name == "acme/demo"
    assert result.repository_url == "https://github.com/acme/demo"
    assert result.pull_number == 9 and result.pull_title == "Add loader"
    assert result.pull_url == "https://github.com/acme/demo/pull/9"
    assert result.review_id is None  # service does not persist
    assert [file_diff.new_path for file_diff in result.diff.files] == ["pkg/loader.py", "scripts/old.py"]
    renamed = result.diff.files[1]
    assert renamed.old_path == "tools/old.py"
    assert renamed.status == "renamed"
    # The added Python code contains a mutable default, pickle.loads and
    # retrieval context from pkg/helpers.py is available in RAG mode.
    assert any("Mutable default" in comment.title for comment in result.comments)
    assert any("pickle" in comment.title.lower() or "deserial" in comment.title.lower() for comment in result.comments)
    assert len(result.retrieved_context) >= 1
    assert calls[0] == "GET /repos/acme/demo/pulls/9"
    assert calls[1] == "GET /repos/acme/demo/pulls/9/files"
    assert "GET /repos/acme/demo/tarball/abc123def" in calls


def test_review_github_pull_falls_back_to_pull_ref_when_sha_tarball_is_404(settings):
    calls: list[str] = []
    github = mock_client(github_handler(calls, tarball_fail_first=True))
    engine = build_engine(settings, in_memory=True)

    result = review_github_pull(
        engine, settings, owner="acme", repo="demo", pull_number=9, mode="static_only", client=github
    )
    assert result.comments and all(comment.source == "static" for comment in result.comments)
    archive_calls = [call for call in calls if "/tarball/" in call]
    assert archive_calls == [
        "GET /repos/acme/demo/tarball/abc123def",
        "GET /repos/acme/demo/tarball/refs/pull/9/head",
    ]


def test_review_github_pull_validation_errors(settings):
    engine = build_engine(settings, in_memory=True)
    github = mock_client(github_handler([]))
    with pytest.raises(ValueError, match="must be positive"):
        review_github_pull(engine, settings, owner="acme", repo="demo", pull_number=0, client=github)

    def no_python(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pulls/9"):
            return httpx.Response(200, json=PULL_JSON)
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json=[{"filename": "README.md", "patch": "@@ -1 +1 @@\n-a\n+b"}])
        raise AssertionError(request.url)

    with pytest.raises(ValueError, match="no Python file changes"):
        review_github_pull(engine, settings, owner="acme", repo="demo", pull_number=9, client=mock_client(no_python))

    def no_sha(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**PULL_JSON, "head": {}})

    with pytest.raises(GitHubError, match="head commit"):
        review_github_pull(engine, settings, owner="acme", repo="demo", pull_number=9, client=mock_client(no_sha))


def test_review_github_pull_enforces_configured_file_limit_and_steps(tmp_path):
    calls: list[str] = []
    settings = Settings(
        data_dir=tmp_path / "data",
        llm_provider="offline",
        max_changed_files=1,
        max_agent_steps=99,
        github_api_url="https://api.github.test",
    )
    engine = build_engine(settings, in_memory=True)

    with pytest.raises(ValueError, match="changes 2 Python files; the configured limit is 1"):
        review_github_pull(
            engine, settings, owner="acme", repo="demo", pull_number=9, client=mock_client(github_handler(calls))
        )

    settings.max_changed_files = 50
    result = review_github_pull(
        engine,
        settings,
        owner="acme",
        repo="demo",
        pull_number=9,
        mode="llm_rag_static",
        max_steps=10,
        client=mock_client(github_handler(calls)),
    )
    assert result.agent.max_steps == 3 and len(result.agent.steps) <= 3
    assert result.provider == "offline"


def test_review_service_connect_list_review_and_demo(settings, tmp_path):
    store = AppStore(tmp_path / "service.db")
    engine = build_engine(settings, in_memory=True)
    service = ReviewService(settings, store, engine)
    try:
        user = store.create_user("alice@example.com", "hash")
        bob = store.create_user("bob@example.com", "hash")

        calls: list[str] = []

        class FakeGitHub:
            def get_repo(self, owner, repo):
                calls.append(f"get_repo {owner}/{repo}")
                return {
                    "default_branch": "trunk",
                    "private": True,
                    "description": "Demo repo",
                    "html_url": f"https://github.com/{owner}/{repo}",
                }

            def list_pull_requests(self, owner, repo, *, state="open", per_page=20):
                calls.append(f"list_pulls {owner}/{repo} {state} {per_page}")
                return [{"number": 3, "title": "First"}, {"number": 4, "title": "Second"}]

            def get_pull_request(self, owner, repo, number):
                return PULL_JSON | {"number": number}

            def list_pull_request_files(self, owner, repo, number, *, max_files=300):
                return [{"filename": "pkg/loader.py", "status": "added", "patch": PATCH, "additions": 4}]

            def download_tarball(self, owner, repo, ref, **kwargs):
                return {"pkg/loader.py": "# x\n", "pkg/helpers.py": "def helper(v):\n    return v\n"}

        fake = FakeGitHub()
        repo = service.connect_repository(user.id, "https://github.com/acme/demo.git", client=fake)
        assert repo.owner == "acme" and repo.name == "demo" and repo.full_name == "acme/demo"
        assert repo.default_branch == "trunk" and repo.private is True and repo.description == "Demo repo"
        assert repo.url == "https://github.com/acme/demo"
        assert calls[0] == "get_repo acme/demo"

        # Reconnecting updates the stored row instead of duplicating it.
        again = service.connect_repository(user.id, "github.com/acme/demo", client=fake)
        assert again.id == repo.id and len(store.list_repositories(user.id)) == 1

        with pytest.raises(ValueError):
            service.connect_repository(user.id, "https://gitlab.com/acme/demo", client=fake)

        pulls = service.list_pull_requests(repo, state="open", client=fake)
        assert [pull.number for pull in pulls] == [3, 4]
        assert calls[-1] == "list_pulls acme/demo open 20"
        # Unknown state falls back to "all".
        service.list_pull_requests(repo, state="weird", client=fake)  # type: ignore[arg-type]
        assert calls[-1] == "list_pulls acme/demo all 20"

        reviewed = service.review_pull_request(user.id, repo, 9, mode="llm_rag_static", client=fake, max_steps=9)
        assert reviewed.review_id is not None and reviewed.review_id.startswith("rev_")
        assert store.count_reviews(user.id) == 1
        assert store.get_review(user.id, reviewed.review_id or "") is not None
        assert store.count_reviews(bob.id) == 0

        demo = service.demo_review(bob.id, mode="static_only")
        assert demo.review_id is not None and demo.mode == "static_only"
        assert demo.repo_full_name == "repopilot/demo-notes"
        assert store.count_reviews(bob.id) == 1
        assert store.count_reviews(user.id) == 1
    finally:
        store.close()
