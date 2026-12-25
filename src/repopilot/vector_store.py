"""Vector stores for repository chunks.

Two implementations share a small interface:

* ``SQLiteVectorStore`` (default): a dependency-free exact cosine index that is
  deterministic and works everywhere, including offline tests.
* ``ChromaVectorStore`` (optional): persistent ChromaDB storage for semantic
  deployments. Enable it with ``REPOPILOT_VECTOR_BACKEND=chroma``.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from array import array
from pathlib import Path
from typing import Any, Protocol, Sequence

from .models import CodeChunk


def _normalize(vector: Sequence[float]) -> list[float]:
    return [float(value) for value in vector]


class VectorStore(Protocol):
    name: str

    def has_snapshot(self, snapshot_key: str) -> bool: ...

    def count(self, snapshot_key: str) -> int: ...

    def upsert(
        self,
        snapshot_key: str,
        chunks: Sequence[CodeChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> None: ...

    def search(
        self,
        snapshot_key: str,
        query_embedding: Sequence[float],
        top_k: int,
        *,
        exclude_ids: set[str] | None = None,
        allowed_files: Sequence[str] | None = None,
    ) -> list[tuple[CodeChunk, float]]: ...

    def delete_snapshot(self, snapshot_key: str) -> None: ...


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right, strict=True):
        dot += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return dot / ((left_norm**0.5) * (right_norm**0.5))


class SQLiteVectorStore:
    name = "sqlite"

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    snapshot_key TEXT NOT NULL,
                    id TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    qualname TEXT NOT NULL,
                    chunk_type TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    docstring TEXT NOT NULL,
                    language TEXT NOT NULL,
                    embedding BLOB NOT NULL,
                    PRIMARY KEY (snapshot_key, id)
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunks_snapshot ON chunks(snapshot_key)"
            )
            self._connection.commit()

    def has_snapshot(self, snapshot_key: str) -> bool:
        return self.count(snapshot_key) > 0

    def count(self, snapshot_key: str) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE snapshot_key = ?", (snapshot_key,)
            ).fetchone()
        return int(row["n"]) if row else 0

    def upsert(
        self,
        snapshot_key: str,
        chunks: Sequence[CodeChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        rows = []
        for chunk, embedding in zip(chunks, embeddings, strict=True):
            blob = array("f", _normalize(embedding)).tobytes()
            rows.append(
                (
                    snapshot_key,
                    chunk.id,
                    chunk.file_path,
                    chunk.name,
                    chunk.qualname,
                    chunk.chunk_type,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.source,
                    chunk.docstring,
                    chunk.language,
                    blob,
                )
            )
        with self._lock:
            self._connection.executemany(
                """
                INSERT INTO chunks (
                    snapshot_key, id, file_path, name, qualname, chunk_type,
                    start_line, end_line, source, docstring, language, embedding
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_key, id) DO UPDATE SET
                    file_path=excluded.file_path, name=excluded.name,
                    qualname=excluded.qualname, chunk_type=excluded.chunk_type,
                    start_line=excluded.start_line, end_line=excluded.end_line,
                    source=excluded.source, docstring=excluded.docstring,
                    language=excluded.language, embedding=excluded.embedding
                """,
                rows,
            )
            self._connection.commit()

    @staticmethod
    def _row_to_chunk(row: sqlite3.Row) -> CodeChunk:
        return CodeChunk(
            id=row["id"],
            file_path=row["file_path"],
            name=row["name"],
            qualname=row["qualname"],
            chunk_type=row["chunk_type"],
            start_line=int(row["start_line"]),
            end_line=int(row["end_line"]),
            source=row["source"],
            docstring=row["docstring"],
            language=row["language"],
        )

    def search(
        self,
        snapshot_key: str,
        query_embedding: Sequence[float],
        top_k: int,
        *,
        exclude_ids: set[str] | None = None,
        allowed_files: Sequence[str] | None = None,
    ) -> list[tuple[CodeChunk, float]]:
        if top_k <= 0:
            return []
        excluded = exclude_ids or set()
        query = _normalize(query_embedding)
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM chunks WHERE snapshot_key = ?", (snapshot_key,)
            ).fetchall()
        allowed = set(allowed_files) if allowed_files is not None else None
        scored: list[tuple[CodeChunk, float]] = []
        for row in rows:
            if row["id"] in excluded:
                continue
            if allowed is not None and row["file_path"] not in allowed:
                continue
            embedding = array("f")
            embedding.frombytes(row["embedding"])
            score = _cosine(query, embedding)
            scored.append((self._row_to_chunk(row), score))
        scored.sort(key=lambda item: (-item[1], item[0].file_path, item[0].start_line, item[0].id))
        return scored[:top_k]

    def delete_snapshot(self, snapshot_key: str) -> None:
        with self._lock:
            self._connection.execute("DELETE FROM chunks WHERE snapshot_key = ?", (snapshot_key,))
            self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()


class ChromaVectorStore:
    """ChromaDB adapter. Requires the optional ``rag`` dependencies."""

    name = "chroma"

    def __init__(self, path: str | Path) -> None:
        try:
            import chromadb  # type: ignore[import-not-found]
            from chromadb.config import Settings as ChromaSettings  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "chromadb is not installed. Install the 'rag' extra: pip install -e '.[rag]'"
            ) from exc
        Path(path).mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(
            path=str(path), settings=ChromaSettings(anonymized_telemetry=False)
        )

    @staticmethod
    def _collection_name(snapshot_key: str) -> str:
        digest = hashlib.sha1(snapshot_key.encode("utf-8"), usedforsecurity=False).hexdigest()[:28]
        return f"repopilot_{digest}"

    def _collection(self, snapshot_key: str, create: bool = True) -> Any:
        name = self._collection_name(snapshot_key)
        if create:
            return self._client.get_or_create_collection(
                name=name, metadata={"hnsw:space": "cosine"}
            )
        try:
            return self._client.get_collection(name=name)
        except Exception:  # pragma: no cover - depends on chroma version
            return None

    def has_snapshot(self, snapshot_key: str) -> bool:
        return self.count(snapshot_key) > 0

    def count(self, snapshot_key: str) -> int:
        collection = self._collection(snapshot_key, create=False)
        if collection is None:
            return 0
        try:
            return int(collection.count())
        except Exception:  # pragma: no cover
            return 0

    def upsert(
        self,
        snapshot_key: str,
        chunks: Sequence[CodeChunk],
        embeddings: Sequence[Sequence[float]],
    ) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        if not chunks:
            return
        collection = self._collection(snapshot_key)
        collection.upsert(
            ids=[chunk.id for chunk in chunks],
            embeddings=[_normalize(vector) for vector in embeddings],
            documents=[chunk.source for chunk in chunks],
            metadatas=[
                {
                    "file_path": chunk.file_path,
                    "name": chunk.name,
                    "qualname": chunk.qualname,
                    "chunk_type": chunk.chunk_type,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "docstring": chunk.docstring,
                    "language": chunk.language,
                }
                for chunk in chunks
            ],
        )

    def search(
        self,
        snapshot_key: str,
        query_embedding: Sequence[float],
        top_k: int,
        *,
        exclude_ids: set[str] | None = None,
        allowed_files: Sequence[str] | None = None,
    ) -> list[tuple[CodeChunk, float]]:
        if top_k <= 0:
            return []
        collection = self._collection(snapshot_key, create=False)
        if collection is None:
            return []
        excluded = exclude_ids or set()
        allowed = set(allowed_files) if allowed_files is not None else None
        if allowed is not None and not allowed:
            return []
        total = int(collection.count())
        if total == 0:
            return []
        n_results = min(total, max(top_k * 3, top_k + len(excluded), 10))
        where: dict[str, Any] | None = None
        if allowed is not None:
            where = {"file_path": {"$in": sorted(allowed)}}
        result = collection.query(
            query_embeddings=[_normalize(query_embedding)],
            n_results=n_results,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        ids = (result.get("ids") or [[]])[0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        scored: list[tuple[CodeChunk, float]] = []
        for chunk_id, document, metadata, distance in zip(ids, documents, metadatas, distances, strict=False):
            if chunk_id in excluded:
                continue
            meta = metadata or {}
            chunk = CodeChunk(
                id=chunk_id,
                file_path=str(meta.get("file_path", "")),
                name=str(meta.get("name", "")),
                qualname=str(meta.get("qualname", "")),
                chunk_type=str(meta.get("chunk_type", "function")),  # type: ignore[arg-type]
                start_line=int(meta.get("start_line", 1)),
                end_line=int(meta.get("end_line", 1)),
                source=str(document or ""),
                docstring=str(meta.get("docstring", "")),
                language=str(meta.get("language", "python")),
            )
            scored.append((chunk, 1.0 - float(distance)))
            if len(scored) >= top_k:
                break
        return scored

    def delete_snapshot(self, snapshot_key: str) -> None:  # pragma: no cover - optional backend
        try:
            self._client.delete_collection(name=self._collection_name(snapshot_key))
        except Exception:
            pass


def create_vector_store(backend: str = "sqlite", path: str | Path = ":memory:") -> VectorStore:
    normalized = (backend or "sqlite").strip().lower()
    if normalized == "sqlite":
        return SQLiteVectorStore(path)
    if normalized == "chroma":
        return ChromaVectorStore(path)
    raise ValueError(f"Unknown vector backend: {backend!r}")
