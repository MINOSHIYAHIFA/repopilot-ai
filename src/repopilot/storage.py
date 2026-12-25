"""SQLite persistence for users, repositories and review history."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import RepoRecord, ReviewRecord, ReviewResult, UserRecord, utc_now


class DuplicateUserError(ValueError):
    pass


@dataclass
class UserWithSecret:
    user: UserRecord
    password_hash: str


class AppStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._connection.execute("PRAGMA foreign_keys = ON")
            if self.db_path != ":memory:":
                self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS repositories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    url TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    name TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    default_branch TEXT NOT NULL DEFAULT 'main',
                    private INTEGER NOT NULL DEFAULT 0,
                    description TEXT,
                    html_url TEXT,
                    source TEXT NOT NULL DEFAULT 'github',
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, url)
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    review_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    repository_id INTEGER REFERENCES repositories(id) ON DELETE SET NULL,
                    repo_full_name TEXT NOT NULL,
                    repository_url TEXT,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reviews_user_created
                    ON reviews(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_repos_user
                    ON repositories(user_id, created_at DESC);
                """
            )
            self._connection.commit()

    # ------------------------------------------------------------------ users
    def create_user(self, email: str, password_hash: str) -> UserRecord:
        created_at = utc_now()
        with self._lock:
            try:
                cursor = self._connection.execute(
                    "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                    (email, password_hash, created_at),
                )
                self._connection.commit()
            except sqlite3.IntegrityError as exc:
                raise DuplicateUserError("An account with this email already exists") from exc
        return UserRecord(id=int(cursor.lastrowid), email=email, created_at=created_at)

    def get_user_by_email(self, email: str) -> UserWithSecret | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT id, email, password_hash, created_at FROM users WHERE email = ?", (email,)
            ).fetchone()
        if row is None:
            return None
        return UserWithSecret(
            user=UserRecord(id=int(row["id"]), email=row["email"], created_at=row["created_at"]),
            password_hash=row["password_hash"],
        )

    def get_user(self, user_id: int) -> UserRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT id, email, created_at FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        if row is None:
            return None
        return UserRecord(id=int(row["id"]), email=row["email"], created_at=row["created_at"])

    # ----------------------------------------------------------- repositories
    @staticmethod
    def _row_to_repo(row: sqlite3.Row) -> RepoRecord:
        return RepoRecord(
            id=int(row["id"]),
            url=row["url"],
            owner=row["owner"],
            name=row["name"],
            full_name=row["full_name"],
            default_branch=row["default_branch"],
            private=bool(row["private"]),
            description=row["description"],
            html_url=row["html_url"],
            source=row["source"],
            created_at=row["created_at"],
        )

    def save_repository(self, user_id: int, data: dict[str, Any]) -> RepoRecord:
        now = utc_now()
        values = (
            data["url"],
            data["owner"],
            data["name"],
            data["full_name"],
            data.get("default_branch") or "main",
            1 if data.get("private") else 0,
            data.get("description"),
            data.get("html_url"),
            data.get("source", "github"),
        )
        with self._lock:
            existing = self._connection.execute(
                "SELECT id, created_at FROM repositories WHERE user_id = ? AND url = ?",
                (user_id, data["url"]),
            ).fetchone()
            if existing is None:
                cursor = self._connection.execute(
                    """
                    INSERT INTO repositories (
                        user_id, url, owner, name, full_name, default_branch,
                        private, description, html_url, source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, *values, now),
                )
                repo_id = int(cursor.lastrowid)
            else:
                repo_id = int(existing["id"])
                self._connection.execute(
                    """
                    UPDATE repositories SET owner=?, name=?, full_name=?, default_branch=?,
                        private=?, description=?, html_url=?, source=? WHERE id=?
                    """,
                    (*values[1:], repo_id),
                )
            self._connection.commit()
            row = self._connection.execute(
                "SELECT * FROM repositories WHERE id = ?", (repo_id,)
            ).fetchone()
        return self._row_to_repo(row)

    def list_repositories(self, user_id: int) -> list[RepoRecord]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM repositories WHERE user_id = ? ORDER BY created_at DESC, id DESC",
                (user_id,),
            ).fetchall()
        return [self._row_to_repo(row) for row in rows]

    def get_repository(self, user_id: int, repository_id: int) -> RepoRecord | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM repositories WHERE id = ? AND user_id = ?", (repository_id, user_id)
            ).fetchone()
        return self._row_to_repo(row) if row is not None else None

    def delete_repository(self, user_id: int, repository_id: int) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM repositories WHERE id = ? AND user_id = ?", (repository_id, user_id)
            )
            self._connection.commit()
        return cursor.rowcount > 0

    # ---------------------------------------------------------------- reviews
    def save_review(
        self,
        user_id: int,
        result: ReviewResult,
        *,
        repository_id: int | None = None,
    ) -> ReviewResult:
        review_id = result.review_id or f"rev_{uuid.uuid4().hex[:16]}"
        result = result.model_copy(update={"review_id": review_id})
        payload = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO reviews (
                    review_id, user_id, repository_id, repo_full_name,
                    repository_url, result_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_id,
                    user_id,
                    repository_id,
                    result.repo_full_name,
                    result.repository_url,
                    payload,
                    result.created_at,
                ),
            )
            self._connection.commit()
        return result

    def get_review(self, user_id: int, review_id: str) -> ReviewResult | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT result_json FROM reviews WHERE review_id = ? AND user_id = ?",
                (review_id, user_id),
            ).fetchone()
        if row is None:
            return None
        result = ReviewResult.model_validate_json(row["result_json"])
        result.review_id = review_id
        return result

    def list_reviews(self, user_id: int, *, limit: int = 50, offset: int = 0) -> list[ReviewRecord]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT review_id, result_json FROM reviews
                WHERE user_id = ? ORDER BY created_at DESC, review_id DESC LIMIT ? OFFSET ?
                """,
                (user_id, limit, offset),
            ).fetchall()
        records: list[ReviewRecord] = []
        for row in rows:
            try:
                result = ReviewResult.model_validate_json(row["result_json"])
            except Exception:
                continue
            by_severity = result.summary.by_severity
            records.append(
                ReviewRecord(
                    review_id=row["review_id"],
                    repo_full_name=result.repo_full_name,
                    pull_number=result.pull_number,
                    pull_title=result.pull_title,
                    mode=result.mode,
                    provider=result.provider,
                    created_at=result.created_at,
                    comments_count=len(result.comments),
                    latency_ms=result.metrics.latency_ms,
                    critical=by_severity.get("critical", 0),
                    high=by_severity.get("high", 0),
                    medium=by_severity.get("medium", 0),
                    low=by_severity.get("low", 0),
                    info=by_severity.get("info", 0),
                )
            )
        return records

    def count_reviews(self, user_id: int) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) AS n FROM reviews WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row["n"]) if row else 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()
