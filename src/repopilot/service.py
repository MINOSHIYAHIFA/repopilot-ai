"""Application service layer shared by the API, CLI and benchmark."""

from __future__ import annotations

from .config import Settings
from .demo import build_demo_case
from .diff_parser import diff_from_patch
from .github import (
    GitHubClient,
    GitHubError,
    canonical_repo_url,
    parse_repo_url,
    pull_summary_from_api,
)
from .models import (
    FileDiff,
    PullRequestDiff,
    PullSummary,
    RepoRecord,
    ReviewResult,
)
from .reviewer import ReviewEngine, snapshot_id_for
from .storage import AppStore


def review_github_pull(
    engine: ReviewEngine,
    settings: Settings,
    *,
    owner: str,
    repo: str,
    pull_number: int,
    mode: str = "llm_rag_static",
    token: str | None = None,
    client: GitHubClient | None = None,
    max_steps: int = 3,
) -> ReviewResult:
    """Fetch a pull request, its diff and a repository snapshot, then review it.

    Nothing is persisted here, so the CLI and the GitHub Action can reuse this
    without an application database. The returned ``ReviewResult`` carries
    ``review_id=None`` unless the caller assigns one.
    """

    if pull_number <= 0:
        raise ValueError("Pull request number must be positive")
    github = client or GitHubClient(
        token=token or settings.github_token,
        base_url=settings.github_api_url,
        timeout=settings.github_timeout_seconds,
    )
    pull = github.get_pull_request(owner, repo, pull_number)
    head = pull.get("head") or {}
    head_sha = str(head.get("sha") or "")
    if not head_sha:
        raise GitHubError("GitHub did not return a head commit for this pull request.")
    full_name = str((pull.get("base") or {}).get("repo", {}).get("full_name") or "") or f"{owner}/{repo}"
    base_repo = (pull.get("base") or {}).get("repo") or {}
    repository_url = base_repo.get("html_url") or canonical_repo_url(owner, repo)

    fetch_limit = max(int(settings.max_changed_files) * 2, 100)
    raw_files = github.list_pull_request_files(owner, repo, pull_number, max_files=fetch_limit)
    python_files: list[FileDiff] = []
    for item in raw_files:
        filename = str(item.get("filename") or "")
        previous = item.get("previous_filename")
        if not (filename.lower().endswith(".py") or str(previous or "").lower().endswith(".py")):
            continue
        python_files.append(
            diff_from_patch(
                filename or str(previous),
                str(item.get("status") or "modified"),
                item.get("patch"),
                previous_filename=str(previous) if previous else None,
                additions=int(item.get("additions") or 0),
                deletions=int(item.get("deletions") or 0),
            )
        )
    if not python_files:
        raise ValueError("This pull request has no Python file changes to review.")
    if len(python_files) > settings.max_changed_files:
        raise ValueError(
            f"This pull request changes {len(python_files)} Python files; the configured "
            f"limit is {settings.max_changed_files}."
        )

    try:
        snapshot = github.download_tarball(
            owner,
            repo,
            head_sha,
            max_files=settings.max_repo_files,
            max_file_bytes=settings.max_file_bytes,
        )
    except GitHubError as exc:
        if exc.status_code != 404:
            raise
        # Fork pull requests occasionally need the pull ref instead of the raw sha.
        snapshot = github.download_tarball(
            owner,
            repo,
            f"refs/pull/{pull_number}/head",
            max_files=settings.max_repo_files,
            max_file_bytes=settings.max_file_bytes,
        )

    diff = PullRequestDiff(files=python_files)
    bounded_steps = max(1, min(int(max_steps), min(int(settings.max_agent_steps), 3)))
    return engine.review(
        repo_full_name=full_name,
        repository_url=repository_url,
        diff=diff,
        files=snapshot,
        mode=mode,
        title=str(pull.get("title") or ""),
        description=str(pull.get("body") or ""),
        pull_number=pull_number,
        pull_title=str(pull.get("title") or ""),
        pull_url=pull.get("html_url"),
        snapshot_id=f"{full_name}@{head_sha}",
        max_steps=bounded_steps,
        initial_top_k=settings.rag_top_k,
        followup_top_k=settings.rag_followup_top_k,
    )


class ReviewService:
    def __init__(self, settings: Settings, store: AppStore, engine: ReviewEngine) -> None:
        self.settings = settings
        self.store = store
        self.engine = engine

    def github_client(self, token: str | None = None) -> GitHubClient:
        return GitHubClient(
            token=token or self.settings.github_token,
            base_url=self.settings.github_api_url,
            timeout=self.settings.github_timeout_seconds,
        )

    # ----------------------------------------------------------- repositories
    def connect_repository(
        self,
        user_id: int,
        url: str,
        *,
        token: str | None = None,
        client: GitHubClient | None = None,
    ) -> RepoRecord:
        owner, repo = parse_repo_url(url)
        github = client or self.github_client(token)
        data = github.get_repo(owner, repo)
        return self.store.save_repository(
            user_id,
            {
                "url": canonical_repo_url(owner, repo),
                "owner": owner,
                "name": repo,
                "full_name": f"{owner}/{repo}",
                "default_branch": data.get("default_branch") or "main",
                "private": bool(data.get("private")),
                "description": data.get("description"),
                "html_url": data.get("html_url") or canonical_repo_url(owner, repo),
                "source": "github",
            },
        )

    def list_pull_requests(
        self,
        repo: RepoRecord,
        *,
        state: str = "all",
        token: str | None = None,
        client: GitHubClient | None = None,
    ) -> list[PullSummary]:
        if state not in {"open", "closed", "all"}:
            state = "all"
        github = client or self.github_client(token)
        raw_pulls = github.list_pull_requests(repo.owner, repo.name, state=state, per_page=20)
        return [pull_summary_from_api(item) for item in raw_pulls]

    # ---------------------------------------------------------------- reviews
    def review_pull_request(
        self,
        user_id: int,
        repo: RepoRecord,
        pull_number: int,
        *,
        mode: str = "llm_rag_static",
        token: str | None = None,
        client: GitHubClient | None = None,
        max_steps: int = 3,
    ) -> ReviewResult:
        result = review_github_pull(
            self.engine,
            self.settings,
            owner=repo.owner,
            repo=repo.name,
            pull_number=pull_number,
            mode=mode,
            token=token,
            client=client,
            max_steps=max_steps,
        )
        return self.store.save_review(user_id, result, repository_id=repo.id)

    def demo_review(
        self,
        user_id: int,
        *,
        mode: str = "llm_rag_static",
        max_steps: int = 3,
    ) -> ReviewResult:
        case = build_demo_case()
        head_files: dict[str, str] = case["head_files"]
        result = self.engine.review(
            repo_full_name=case["repo_full_name"],
            repository_url=None,
            diff=case["diff"],
            files=head_files,
            mode=mode,
            title=case["title"],
            description=case["description"],
            pull_number=7,
            pull_title=case["title"],
            pull_url=None,
            snapshot_id=snapshot_id_for(head_files, salt="demo-notes"),
            max_steps=max(1, min(max_steps, self.settings.max_agent_steps, 3)),
            initial_top_k=self.settings.rag_top_k,
            followup_top_k=self.settings.rag_followup_top_k,
        )
        return self.store.save_review(user_id, result, repository_id=None)
