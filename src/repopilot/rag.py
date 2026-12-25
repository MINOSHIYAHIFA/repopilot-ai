"""Repository indexing and semantic retrieval (RAG) orchestration."""

from __future__ import annotations

import hashlib
from typing import Any, Mapping, Sequence

from .embeddings import Embedder
from .indexing import build_chunk_text, chunk_repository, iter_python_files
from .models import ContextChunk, PullRequestDiff
from .vector_store import VectorStore

_EMBED_BATCH_SIZE = 64


def _namespace(snapshot_id: str, embedder: Embedder) -> str:
    raw = f"{snapshot_id}|{embedder.name}|{embedder.dimension}"
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:24]


class Retriever:
    def __init__(self, embedder: Embedder, vector_store: VectorStore) -> None:
        self.embedder = embedder
        self.vector_store = vector_store
        self._empty_namespaces: set[str] = set()

    def namespace(self, snapshot_id: str) -> str:
        return _namespace(snapshot_id, self.embedder)

    def has_snapshot(self, snapshot_id: str) -> bool:
        key = self.namespace(snapshot_id)
        if key in self._empty_namespaces:
            return True
        return self.vector_store.has_snapshot(key)

    def chunk_count(self, snapshot_id: str) -> int:
        return self.vector_store.count(self.namespace(snapshot_id))

    def index_repository(
        self,
        snapshot_id: str,
        files: Mapping[str, str],
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        key = self.namespace(snapshot_id)
        if not force and (self.vector_store.has_snapshot(key) or key in self._empty_namespaces):
            count = self.vector_store.count(key)
            return {
                "snapshot_id": snapshot_id,
                "namespace": key,
                "chunks": count,
                "files_indexed": len({}) if count == 0 else None,
                "skipped": [],
                "cached": True,
                "embedding_backend": self.embedder.name,
            }
        if force:
            self.vector_store.delete_snapshot(key)
            self._empty_namespaces.discard(key)

        python_files = iter_python_files(files)
        chunks, stats = chunk_repository(python_files)
        if chunks:
            texts = [build_chunk_text(chunk) for chunk in chunks]
            embeddings: list[list[float]] = []
            for start in range(0, len(texts), _EMBED_BATCH_SIZE):
                embeddings.extend(self.embedder.embed_documents(texts[start : start + _EMBED_BATCH_SIZE]))
            self.vector_store.delete_snapshot(key)
            self.vector_store.upsert(key, chunks, embeddings)
        else:
            self._empty_namespaces.add(key)
        return {
            "snapshot_id": snapshot_id,
            "namespace": key,
            "files_indexed": stats["files_indexed"],
            "chunks": stats["chunks"],
            "skipped": stats["skipped"],
            "cached": False,
            "embedding_backend": self.embedder.name,
        }

    def search(
        self,
        snapshot_id: str,
        query: str,
        *,
        top_k: int = 5,
        exclude_ids: set[str] | None = None,
        allowed_files: Sequence[str] | None = None,
    ) -> list[ContextChunk]:
        text = (query or "").strip()
        if not text or top_k <= 0:
            return []
        key = self.namespace(snapshot_id)
        if not self.vector_store.has_snapshot(key):
            return []
        embedding = self.embedder.embed_query(text[:8000])
        rows = self.vector_store.search(
            key,
            embedding,
            top_k,
            exclude_ids=exclude_ids,
            allowed_files=allowed_files,
        )
        return [
            ContextChunk(**chunk.model_dump(), score=round(float(score), 6), rank=rank)
            for rank, (chunk, score) in enumerate(rows, start=1)
        ]


def build_retrieval_query(
    diff: PullRequestDiff,
    *,
    title: str = "",
    description: str = "",
    max_chars: int = 5000,
) -> str:
    """Turn modified Python code into a semantic search query."""

    pieces: list[str] = []
    if title.strip():
        pieces.append(title.strip())
    if description.strip():
        pieces.append(description.strip()[:600])
    for file_diff in diff.python_files:
        path = file_diff.new_path or ""
        added = file_diff.added_lines()
        if not added:
            continue
        pieces.append(f"file {path}")
        for line in added[:120]:
            content = line.content.strip()
            if content:
                pieces.append(content[:300])
            if len("\n".join(pieces)) >= max_chars:
                break
        if len("\n".join(pieces)) >= max_chars:
            break
    return "\n".join(pieces)[:max_chars]
