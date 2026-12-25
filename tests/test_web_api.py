from __future__ import annotations

import json

import pytest

import repopilot.service as service_module
from repopilot.github import GitHubError
from repopilot.llm import ProviderError

PATCH = """@@ -0,0 +1,4 @@
+import pickle
+
+def load(blob, items=[]):
+    return pickle.loads(blob)
"""
PULL = {
    "number": 9,
    "title": "Add loader",
    "body": "Adds a loader module.",
    "html_url": "https://github.com/acme/demo/pull/9",
    "head": {"sha": "abc123", "ref": "feature"},
    "base": {"ref": "main", "repo": {"full_name": "acme/demo", "html_url": "https://github.com/acme/demo"}},
}


class FakeGitHub:
    def __init__(self):
        self.calls: list[tuple] = []
        self.error: GitHubError | None = None
        self.error_on: str | None = None
        self.pull: dict = dict(PULL)

    def _maybe_fail(self, name: str) -> None:
        if self.error is not None and self.error_on == name:
            raise self.error

    def get_repo(self, owner, repo):
        self.calls.append(("get_repo", owner, repo))
        self._maybe_fail("get_repo")
        return {"default_branch": "main", "private": False, "description": "Demo", "html_url": f"https://github.com/{owner}/{repo}"}

    def list_pull_requests(self, owner, repo, *, state="open", per_page=20):
        self.calls.append(("list_pulls", owner, repo, state))
        self._maybe_fail("list_pulls")
        return [self.pull, {**self.pull, "number": 10, "title": "Second"}]

    def get_pull_request(self, owner, repo, number):
        self.calls.append(("get_pull", owner, repo, number))
        self._maybe_fail("get_pull")
        return {**self.pull, "number": number}

    def list_pull_request_files(self, owner, repo, number, *, max_files=300):
        self.calls.append(("list_files", owner, repo, number))
        self._maybe_fail("list_files")
        return [{"filename": "pkg/loader.py", "status": "added", "patch": PATCH, "additions": 4}]

    def download_tarball(self, owner, repo, ref, **kwargs):
        self.calls.append(("tarball", owner, repo, ref))
        self._maybe_fail("tarball")
        return {
            "pkg/loader.py": "import pickle\n\n\ndef load(blob, items=[]):\n    return pickle.loads(blob)\n",
            "pkg/helpers.py": "def helper(value):\n    return value\n",
        }


@pytest.fixture
def fake_github(monkeypatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(service_module, "GitHubClient", lambda **kwargs: fake)
    return fake


@pytest.fixture
def alice(auth) -> dict[str, str]:
    return {"Authorization": auth["Authorization"]}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Public endpoints and auth
# ---------------------------------------------------------------------------


def test_health_config_and_dashboard_assets(client):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok" and health.json()["provider"] == "offline"

    config = client.get("/api/config").json()
    assert config["provider"] == "offline" and config["model"] is None
    assert config["max_steps"] == 3
    assert [mode["id"] for mode in config["modes"]] == ["static_only", "llm_only", "llm_rag", "llm_rag_static"]
    assert config["allow_local_demo"] is True

    page = client.get("/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "<html" in page.text.lower()

    script = client.get("/static/app.js")
    assert script.status_code == 200 and "javascript" in script.headers["content-type"]

    api_docs = client.get("/openapi.json")
    assert api_docs.status_code == 200 and "/api/reviews" in api_docs.json()["paths"]


def test_register_login_me_and_input_validation(client):
    # Validation errors
    assert client.post("/api/auth/register", json={"email": "bad", "password": "password123"}).status_code == 422
    assert client.post("/api/auth/register", json={"email": "a@example.com", "password": "short"}).status_code == 422
    assert client.post("/api/auth/register", json={"email": "a@example.com"}).status_code == 422

    created = client.post("/api/auth/register", json={"email": "  Mixed@Example.COM ", "password": "password123"})
    assert created.status_code == 201
    payload = created.json()
    assert payload["user"]["email"] == "mixed@example.com"
    assert payload["token_type"] == "bearer" and payload["access_token"]
    assert "password_hash" not in payload["user"]

    duplicate = client.post("/api/auth/register", json={"email": "mixed@example.com", "password": "another-pass"})
    assert duplicate.status_code == 409

    # Login accepts mixed case email and is case-insensitive.
    login = client.post("/api/auth/login", json={"email": "MIXED@example.com", "password": "password123"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    assert client.post("/api/auth/login", json={"email": "mixed@example.com", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "password123"}).status_code == 401

    me = client.get("/api/auth/me", headers=bearer(token))
    assert me.status_code == 200 and me.json()["email"] == "mixed@example.com"

    # Missing, malformed, forged and unsigned tokens are all 401.
    assert client.get("/api/auth/me").status_code == 401
    missing_scheme = client.get("/api/auth/me", headers={"Authorization": token})
    assert missing_scheme.status_code == 401
    assert missing_scheme.headers.get("www-authenticate") == "Bearer"
    assert client.get("/api/auth/me", headers=bearer("not-a-token")).status_code == 401
    assert client.get("/api/auth/me", headers=bearer(token + "x")).status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_token_for_deleted_user_is_rejected(app, client, auth, alice):
    store = app.state.service.store
    store.close()
    # Reopen a fresh connection to delete the user out from under the token.
    from repopilot.storage import AppStore

    store = AppStore(app.state.settings.db_path)
    app.state.service.store = store
    with store._lock:
        store._connection.execute("DELETE FROM users WHERE id = ?", (auth["user"]["id"],))
        store._connection.commit()

    response = client.get("/api/auth/me", headers=alice)
    assert response.status_code == 401
    assert "no longer exists" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Repository endpoints
# ---------------------------------------------------------------------------


def test_repository_connect_list_pulls_and_delete(client, alice, fake_github):
    assert client.get("/api/repositories", headers=alice).json() == []

    invalid = client.post("/api/repositories", json={"url": "https://gitlab.com/acme/demo"}, headers=alice)
    assert invalid.status_code == 422

    created = client.post("/api/repositories", json={"url": "https://github.com/acme/demo"}, headers=alice)
    assert created.status_code == 201
    repo = created.json()
    assert repo["full_name"] == "acme/demo" and repo["default_branch"] == "main"

    # Reconnecting the same repo updates in place.
    again = client.post("/api/repositories", json={"url": "github.com/acme/demo"}, headers=alice)
    assert again.status_code == 201 and again.json()["id"] == repo["id"]
    assert len(client.get("/api/repositories", headers=alice).json()) == 1

    # Per-request GitHub token header is forwarded to the service.
    forced = client.post(
        "/api/repositories", json={"url": "https://github.com/acme/tokenrepo"}, headers={**alice, "X-GitHub-Token": "ghp_x"}
    )
    assert forced.status_code == 201

    pulls = client.get(f"/api/repositories/{repo['id']}/pulls?state=closed", headers=alice)
    assert pulls.status_code == 200
    assert [item["number"] for item in pulls.json()] == [9, 10]
    assert fake_github.calls[-1] == ("list_pulls", "acme", "demo", "closed")
    assert client.get(f"/api/repositories/{repo['id']}/pulls?state=bogus", headers=alice).status_code == 422

    assert client.get("/api/repositories/9999/pulls", headers=alice).status_code == 404

    deleted = client.delete(f"/api/repositories/{repo['id']}", headers=alice)
    assert deleted.status_code == 204 and deleted.content == b""
    assert client.delete(f"/api/repositories/{repo['id']}", headers=alice).status_code == 404


def test_repository_github_errors_are_mapped(client, alice, fake_github):
    cases = [
        (GitHubError("bad credentials", 401), 401),
        (GitHubError("rate limit exceeded", 403), 429),
        (GitHubError("denied access", 403), 403),
        (GitHubError("not found", 404), 404),
        (GitHubError("unexpected", 500), 502),
    ]
    for error, expected_status in cases:
        fake_github.error = error
        fake_github.error_on = "get_repo"
        response = client.post("/api/repositories", json={"url": "https://github.com/acme/demo"}, headers=alice)
        assert response.status_code == expected_status, error
        assert response.json()["detail"] == error.message

    fake_github.error_on = None
    repo = client.post("/api/repositories", json={"url": "https://github.com/acme/demo"}, headers=alice).json()

    fake_github.error_on = "list_pulls"
    fake_github.error = GitHubError("not found", 404)
    response = client.get(f"/api/repositories/{repo['id']}/pulls", headers=alice)
    assert response.status_code == 404

    fake_github.error_on = "get_pull"
    fake_github.error = GitHubError("upstream unavailable", 502)
    response = client.post(f"/api/repositories/{repo['id']}/reviews", json={"pull_number": 9}, headers=alice)
    assert response.status_code == 502


# ---------------------------------------------------------------------------
# Reviews, history and exports
# ---------------------------------------------------------------------------


def test_review_endpoint_demo_history_exports_and_isolation(client, alice, fake_github):
    bob = client.post("/api/auth/register", json={"email": "bob@example.com", "password": "password123"}).json()
    bob_headers = bearer(bob["access_token"])

    # Reviewing a connected repository PR persists the result.
    repo = client.post("/api/repositories", json={"url": "https://github.com/acme/demo"}, headers=alice).json()
    bad_mode = client.post(
        f"/api/repositories/{repo['id']}/reviews", json={"pull_number": 9, "mode": "nope"}, headers=alice
    )
    assert bad_mode.status_code == 422 and "Unknown review mode" in bad_mode.json()["detail"]
    bad_number = client.post(f"/api/repositories/{repo['id']}/reviews", json={"pull_number": 0}, headers=alice)
    assert bad_number.status_code == 422
    too_many_steps = client.post(
        f"/api/repositories/{repo['id']}/reviews", json={"pull_number": 9, "max_steps": 99}, headers=alice
    )
    assert too_many_steps.status_code == 422

    reviewed = client.post(
        f"/api/repositories/{repo['id']}/reviews",
        json={"pull_number": 9, "mode": "llm_rag_static", "max_steps": 3},
        headers=alice,
    )
    assert reviewed.status_code == 201, reviewed.text
    review = reviewed.json()
    assert review["review_id"].startswith("rev_")
    assert review["mode"] == "llm_rag_static" and review["pull_number"] == 9
    assert review["repo_full_name"] == "acme/demo"
    assert len(review["comments"]) >= 2
    assert len(review["agent"]["steps"]) <= 3
    review_id = review["review_id"]

    # Demo reviews are also persisted and respect the allow_local_demo flag.
    demo = client.post("/api/demo/reviews", json={"mode": "static_only"}, headers=alice)
    assert demo.status_code == 201
    demo_review = demo.json()
    assert demo_review["repo_full_name"] == "repopilot/demo-notes" and demo_review["mode"] == "static_only"
    assert len(demo_review["comments"]) > 0

    bad_demo_mode = client.post("/api/demo/reviews", json={"mode": "bogus"}, headers=alice)
    assert bad_demo_mode.status_code == 422
    assert client.post("/api/demo/reviews", json={"mode": "static_only"}).status_code == 401

    history = client.get("/api/reviews", headers=alice).json()
    assert history["total"] == 2 and len(history["items"]) == 2
    ids = {item["review_id"] for item in history["items"]}
    assert ids == {review_id, demo_review["review_id"]}
    row = next(item for item in history["items"] if item["review_id"] == review_id)
    assert row["comments_count"] == len(review["comments"])
    assert row["mode"] == "llm_rag_static" and row["pull_number"] == 9

    # Pagination parameters are validated and applied.
    assert client.get("/api/reviews?limit=1", headers=alice).json()["total"] == 2
    assert len(client.get("/api/reviews?limit=1", headers=alice).json()["items"]) == 1
    assert client.get("/api/reviews?limit=0", headers=alice).status_code == 422
    assert client.get("/api/reviews?offset=-1", headers=alice).status_code == 422

    # Bob cannot see or export Alice's reviews.
    assert client.get("/api/reviews", headers=bob_headers).json() == {"total": 0, "items": []}
    assert client.get(f"/api/reviews/{review_id}", headers=bob_headers).status_code == 404
    assert client.get(f"/api/reviews/{review_id}/export?format=md", headers=bob_headers).status_code == 404

    fetched = client.get(f"/api/reviews/{review_id}", headers=alice)
    assert fetched.status_code == 200 and fetched.json()["review_id"] == review_id

    markdown = client.get(f"/api/reviews/{review_id}/export?format=md", headers=alice)
    assert markdown.status_code == 200
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert f'filename="repopilot-review-{review_id}.md"' in markdown.headers["content-disposition"]
    assert "## RepoPilot AI review" in markdown.text and "acme/demo" in markdown.text

    exported_json = client.get(f"/api/reviews/{review_id}/export?format=json", headers=alice)
    assert exported_json.status_code == 200
    assert exported_json.headers["content-type"].startswith("application/json")
    assert json.loads(exported_json.text)["review_id"] == review_id

    assert client.get("/api/reviews/rev_missing", headers=alice).status_code == 404
    assert client.get("/api/reviews/rev_missing/export", headers=alice).status_code == 404
    assert client.get(f"/api/reviews/{review_id}/export?format=pdf", headers=alice).status_code == 422


def test_demo_review_disabled_returns_403(app, client, alice):
    app.state.settings.allow_local_demo = False
    try:
        response = client.post("/api/demo/reviews", json={"mode": "static_only"}, headers=alice)
        assert response.status_code == 403
        assert "disabled" in response.json()["detail"]
        assert client.get("/api/config").json()["allow_local_demo"] is False
    finally:
        app.state.settings.allow_local_demo = True

    assert client.post("/api/demo/reviews", json={"mode": "static_only"}, headers=alice).status_code == 201


def test_review_provider_error_maps_to_502(app, client, alice, monkeypatch):
    def boom(*args, **kwargs):
        raise ProviderError("provider exploded")

    monkeypatch.setattr(app.state.service.engine, "review", boom)
    response = client.post("/api/demo/reviews", json={"mode": "llm_only"}, headers=alice)
    assert response.status_code == 502
    assert "provider exploded" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Evaluation endpoints
# ---------------------------------------------------------------------------


def test_evaluation_endpoints_require_report_and_serve_charts(app, client, alice, settings):
    assert client.get("/api/evaluation/latest").status_code == 401
    missing = client.get("/api/evaluation/latest", headers=alice)
    assert missing.status_code == 404 and "repopilot benchmark" in missing.json()["detail"]

    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    (settings.reports_dir / "benchmark_results.json").write_text(
        json.dumps({"provider": "offline", "configs": [{"config": "static_only"}]}), encoding="utf-8"
    )
    charts_dir = settings.reports_dir / "charts"
    charts_dir.mkdir(exist_ok=True)
    (charts_dir / "precision_recall.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    (charts_dir / "latency.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    # A file outside the allow-list must never be served.
    (charts_dir / "secret.txt").write_text("top secret", encoding="utf-8")

    latest = client.get("/api/evaluation/latest", headers=alice)
    assert latest.status_code == 200
    payload = latest.json()
    assert payload["results"]["provider"] == "offline"
    assert set(payload["charts"]) == {"precision_recall.svg", "latency.svg"}
    assert payload["charts"]["latency.svg"] == "/api/evaluation/charts/latency.svg"

    chart = client.get("/api/evaluation/charts/latency.svg", headers=alice)
    assert chart.status_code == 200
    assert chart.headers["content-type"].startswith("image/svg+xml")
    assert chart.text.startswith("<svg")

    assert client.get("/api/evaluation/charts/latency.svg").status_code == 401
    # Missing (false_positives_per_pr.svg) and unlisted files are both 404.
    assert client.get("/api/evaluation/charts/false_positives_per_pr.svg", headers=alice).status_code == 404
    assert client.get("/api/evaluation/charts/secret.txt", headers=alice).status_code == 404
    assert client.get("/api/evaluation/charts/..%2Fbenchmark_results.json", headers=alice).status_code == 404


def test_evaluation_latest_reports_corrupt_json(app, client, alice, settings):
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    (settings.reports_dir / "benchmark_results.json").write_text("{broken", encoding="utf-8")
    response = client.get("/api/evaluation/latest", headers=alice)
    assert response.status_code == 500
    assert "unreadable" in response.json()["detail"]
