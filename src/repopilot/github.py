"""GitHub REST API client and repository URL handling."""

from __future__ import annotations

import io
import re
import tarfile
from pathlib import PurePosixPath
from typing import Any, BinaryIO
from urllib.parse import urlparse

import httpx

from .models import PullSummary

_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SKIP_PARTS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    "site-packages",
    ".tox",
    "build",
    "dist",
}


class GitHubError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def parse_repo_url(url: str) -> tuple[str, str]:
    """Parse a GitHub repository URL into ``(owner, repo)``.

    Only canonical ``https://github.com/owner/repo`` URLs are accepted.
    """

    raw = (url or "").strip()
    if raw.startswith("github.com/"):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {
        "github.com",
        "www.github.com",
    }:
        raise ValueError("Enter a GitHub repository URL like https://github.com/owner/repo")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        raise ValueError("Repository URL must point to the repository root: https://github.com/owner/repo")
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _GITHUB_REPO_RE.match(owner) or not _GITHUB_REPO_RE.match(repo):
        raise ValueError("Repository owner or name contains unsupported characters")
    if owner.startswith(".") or repo.startswith("."):
        raise ValueError("Repository owner or name is invalid")
    return owner, repo


def canonical_repo_url(owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}"


def pull_summary_from_api(raw: dict[str, Any]) -> PullSummary:
    user = raw.get("user") or {}
    head = raw.get("head") or {}
    base = raw.get("base") or {}
    return PullSummary(
        number=int(raw.get("number") or 0),
        title=str(raw.get("title") or "(untitled)"),
        author=str(user.get("login") or "unknown"),
        state=str(raw.get("state") or "open"),
        url=raw.get("html_url"),
        head_sha=str(head.get("sha") or ""),
        base_ref=str(base.get("ref") or ""),
        head_ref=str(head.get("ref") or ""),
        additions=int(raw.get("additions") or 0),
        deletions=int(raw.get("deletions") or 0),
        changed_files=int(raw.get("changed_files") or 0),
        created_at=raw.get("created_at"),
        updated_at=raw.get("updated_at"),
    )


class GitHubClient:
    def __init__(
        self,
        *,
        token: str | None = None,
        base_url: str = "https://api.github.com",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.token = (token or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RepoPilot-AI",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _raise_for_status(self, response: httpx.Response) -> None:
        status = response.status_code
        if status < 400:
            return
        if status == 401:
            raise GitHubError(
                "GitHub rejected the access token (401). Check that it is valid and not expired.",
                status_code=status,
            )
        if status == 403:
            remaining = response.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                reset = response.headers.get("x-ratelimit-reset", "")
                suffix = f" Reset at Unix time {reset}." if reset else ""
                raise GitHubError(
                    "GitHub API rate limit exceeded. Wait for the reset or configure a token." + suffix,
                    status_code=status,
                )
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("message"):
                    detail = f" ({str(payload['message'])[:160]})"
            except ValueError:
                pass
            raise GitHubError(
                "GitHub denied access (403). For private repositories, provide a token with repository "
                f"read access{detail}.",
                status_code=status,
            )
        if status == 404:
            raise GitHubError(
                "GitHub resource not found (404). Check the repository, pull request number and token access.",
                status_code=status,
            )
        if status == 422:
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = f": {str(payload.get('message') or '')[:200]}"
            except ValueError:
                pass
            raise GitHubError(f"GitHub could not process the request (422){detail}", status_code=status)
        detail = ""
        try:
            payload = response.json()
            if isinstance(payload, dict) and payload.get("message"):
                detail = f": {str(payload['message'])[:200]}"
        except ValueError:
            pass
        raise GitHubError(f"GitHub API request failed (HTTP {status}){detail}", status_code=status)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
        try:
            with httpx.Client(
                timeout=self.timeout, transport=self._transport, follow_redirects=True
            ) as client:
                response = client.request(
                    method, url, params=params, json=json_body, headers=self._headers()
                )
        except httpx.TimeoutException as exc:
            raise GitHubError("GitHub request timed out. Try again in a moment.") from exc
        except httpx.RequestError as exc:
            raise GitHubError(f"Could not reach GitHub: {exc.__class__.__name__}") from exc
        self._raise_for_status(response)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GitHubError("GitHub returned an unexpected non-JSON response") from exc

    def get_repo(self, owner: str, repo: str) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{owner}/{repo}")
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned an unexpected repository payload")
        return data

    def list_pull_requests(
        self,
        owner: str,
        repo: str,
        *,
        state: str = "open",
        per_page: int = 20,
    ) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            params={"state": state, "per_page": min(max(per_page, 1), 100), "sort": "updated", "direction": "desc"},
        )
        if not isinstance(data, list):
            raise GitHubError("GitHub returned an unexpected pull request payload")
        return [item for item in data if isinstance(item, dict)]

    def get_pull_request(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}")
        if not isinstance(data, dict):
            raise GitHubError("GitHub returned an unexpected pull request payload")
        return data

    def list_pull_request_files(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        max_files: int = 300,
    ) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page = 1
        while len(files) < max_files:
            data = self._request(
                "GET",
                f"/repos/{owner}/{repo}/pulls/{number}/files",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(data, list):
                raise GitHubError("GitHub returned an unexpected pull request files payload")
            files.extend(item for item in data if isinstance(item, dict))
            if len(data) < 100:
                break
            page += 1
            if page > 30:
                break
        return files[:max_files]

    def download_tarball(
        self,
        owner: str,
        repo: str,
        ref: str,
        *,
        max_files: int = 1500,
        max_file_bytes: int = 512_000,
        max_total_bytes: int = 50_000_000,
    ) -> dict[str, str]:
        """Download a repository snapshot and return ``{path: text}`` for Python files."""

        url = f"{self.base_url}/repos/{owner}/{repo}/tarball/{ref}"
        buffer = io.BytesIO()
        total = 0
        try:
            with httpx.Client(
                timeout=max(self.timeout, 60.0), transport=self._transport, follow_redirects=True
            ) as client:
                with client.stream(
                    "GET", url, headers=self._headers()
                ) as response:
                    if response.status_code >= 400:
                        # Streaming error bodies are unread; load the JSON payload
                        # so the status mapper can include GitHub's error detail.
                        response.read()
                        self._raise_for_status(response)
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > max_total_bytes:
                            raise GitHubError(
                                "Repository archive is too large for in-browser review "
                                f"(limit {max_total_bytes // 1_000_000} MB)."
                            )
                        buffer.write(chunk)
        except GitHubError:
            raise
        except httpx.TimeoutException as exc:
            raise GitHubError("Downloading the repository archive timed out.") from exc
        except httpx.RequestError as exc:
            raise GitHubError(f"Could not download the repository archive: {exc.__class__.__name__}") from exc
        buffer.seek(0)
        try:
            return extract_python_from_tarball(
                buffer,
                max_files=max_files,
                max_file_bytes=max_file_bytes,
                max_total_bytes=max_total_bytes,
            )
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise GitHubError("GitHub returned an invalid repository archive") from exc

    def post_review(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        commit_id: str,
        body: str,
        comments: list[dict[str, Any]],
        event: str = "COMMENT",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "commit_id": commit_id,
            "body": body[:65_000],
            "event": event,
        }
        if comments:
            payload["comments"] = comments[:50]
        data = self._request("POST", f"/repos/{owner}/{repo}/pulls/{number}/reviews", json_body=payload)
        return data if isinstance(data, dict) else {}

    def post_issue_comment(self, owner: str, repo: str, number: int, body: str) -> dict[str, Any]:
        data = self._request(
            "POST",
            f"/repos/{owner}/{repo}/issues/{number}/comments",
            json_body={"body": body[:65_000]},
        )
        return data if isinstance(data, dict) else {}


def _normalize_member_path(name: str) -> str | None:
    raw = name.replace("\\", "/")
    parts = [part for part in PurePosixPath(raw).parts if part not in {"", "."}]
    if len(parts) <= 1:
        return None
    # Drop the archive's top-level directory (owner-repo-sha).
    parts = parts[1:]
    if any(part == ".." for part in parts):
        return None
    if any(part in _SKIP_PARTS or part.endswith(".egg-info") for part in parts[:-1]):
        return None
    return "/".join(parts)


def extract_python_from_tarball(
    fileobj: BinaryIO,
    *,
    max_files: int = 1500,
    max_file_bytes: int = 512_000,
    max_total_bytes: int = 50_000_000,
) -> dict[str, str]:
    files: dict[str, str] = {}
    skipped_large = 0
    with tarfile.open(fileobj=fileobj, mode="r:gz") as archive:
        for member in archive:
            if len(files) >= max_files:
                break
            if not member.isfile() or member.size > max_file_bytes:
                if member.isfile() and member.size > max_file_bytes:
                    skipped_large += 1
                continue
            path = _normalize_member_path(member.name)
            if path is None or not path.lower().endswith(".py"):
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            data = handle.read(max_file_bytes + 1)
            if len(data) > max_file_bytes or b"\x00" in data:
                skipped_large += 1
                continue
            files[path] = data.decode("utf-8", errors="replace")
    if not files:
        raise GitHubError("No Python source files were found in the repository snapshot.")
    return files
