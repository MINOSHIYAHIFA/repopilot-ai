from __future__ import annotations

import math

import pytest

from repopilot.diff_parser import parse_unified_diff
from repopilot.embeddings import HashingEmbedder, create_embedder
from repopilot.indexing import chunk_python_source
from repopilot.rag import Retriever, build_retrieval_query
from repopilot.vector_store import SQLiteVectorStore, create_vector_store

REPO_FILES = {
    "tasklite/storage.py": '''import json


class TaskStore:
    def __init__(self, path):
        self.path = path

    def add_task(self, title, priority=2, tags=None):
        """Persist a new task."""
        record = {"title": title, "priority": priority, "tags": list(tags or [])}
        return record

    def list_tasks(self, include_done=True):
        """List stored tasks."""
        return []
''',
    "tasklite/services.py": '''from .storage import TaskStore


def create_task(store: TaskStore, title: str, priority: int = 2):
    """Create a task in storage."""
    return store.add_task(title, priority=priority)
''',
    "tasklite/formatting.py": '''def render_price(cents):
    """Format a price as dollars."""
    return f"${cents / 100:.2f}"
''',
    "README.md": "# not python",
}


def test_hashing_embedder_is_deterministic_and_normalized():
    embedder = HashingEmbedder(dimension=128)
    a = embedder.embed_query("complete task id store")
    b = embedder.embed_query("complete task id store")
    assert a == b
    assert len(a) == 128
    assert math.isclose(math.sqrt(sum(v * v for v in a)), 1.0, rel_tol=1e-9)
    assert embedder.name == "hashing-128"
    docs = embedder.embed_documents(["alpha beta", "gamma delta"])
    assert len(docs) == 2
    assert embedder.embed_documents([]) == []
    with pytest.raises(ValueError):
        HashingEmbedder(dimension=8)


def test_hashing_embedder_semantic_similarity_prefers_related_text():
    embedder = HashingEmbedder()
    query = embedder.embed_query("send an http request with a timeout")
    related = embedder.embed_documents([
        "def fetch(url): response = requests.get(url, timeout=5)",
        "def sort_numbers(values): return sorted(values, reverse=True)",
    ])
    def cosine(x, y):
        return sum(a * b for a, b in zip(x, y, strict=True))
    assert cosine(query, related[0]) > cosine(query, related[1])


def test_factories_validate_backends():
    assert isinstance(create_embedder("hashing", dimension=64), HashingEmbedder)
    assert create_embedder("offline").dimension == 384
    with pytest.raises(ValueError):
        create_embedder("does-not-exist")
    assert create_vector_store("sqlite").name == "sqlite"
    with pytest.raises(ValueError):
        create_vector_store("does-not-exist")


def test_sqlite_vector_store_crud_filters_and_persistence(tmp_path):
    path = tmp_path / "vectors.db"
    store = SQLiteVectorStore(path)
    chunks = chunk_python_source("mod.py", "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n")
    assert len(chunks) == 2
    vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    store.upsert("snap1", chunks, vectors)
    assert store.has_snapshot("snap1") is True
    assert store.count("snap1") == 2
    assert store.count("other") == 0

    results = store.search("snap1", [0.9, 0.1, 0.0], top_k=2)
    assert [chunk.name for chunk, _ in results] == ["alpha", "beta"]
    assert results[0][1] > results[1][1]
    assert store.search("snap1", [1.0, 0.0, 0.0], top_k=2, exclude_ids={chunks[0].id})[0][0].name == "beta"
    assert store.search("snap1", [1.0, 0.0, 0.0], top_k=2, allowed_files=["mod.py"])[0][0].name == "alpha"
    assert store.search("snap1", [1.0, 0.0, 0.0], top_k=2, allowed_files=["other.py"]) == []
    assert store.search("snap1", [1.0, 0.0, 0.0], top_k=0) == []
    assert store.search("missing", [1.0, 0.0, 0.0], top_k=2) == []

    with pytest.raises(ValueError):
        store.upsert("snap1", chunks, vectors[:1])

    # Upsert replaces existing row for the same chunk id.
    store.upsert("snap1", chunks[:1], [[0.0, 0.0, 1.0]])
    assert store.count("snap1") == 2
    # Vector length mismatch yields a zero similarity rather than an exception.
    mismatched = store.search("snap1", [1.0, 0.0], top_k=1)
    assert mismatched and mismatched[0][1] == 0.0

    store.delete_snapshot("snap1")
    assert store.count("snap1") == 0
    assert store.has_snapshot("snap1") is False
    store.close()

    # Data persists across reconnects.
    reopened = SQLiteVectorStore(path)
    reopened.upsert("snap2", chunks, vectors)
    reopened.close()
    again = SQLiteVectorStore(path)
    assert again.count("snap2") == 2
    again.close()


def test_retriever_indexes_caches_and_retrieves_relevant_chunks():
    store = SQLiteVectorStore(":memory:")
    retriever = Retriever(HashingEmbedder(dimension=256), store)
    assert retriever.has_snapshot("snap") is False
    assert retriever.search("snap", "anything") == []

    first = retriever.index_repository("snap", REPO_FILES)
    assert first["cached"] is False
    assert first["chunks"] >= 5
    assert first["files_indexed"] == 3
    assert first["embedding_backend"] == "hashing-256"
    assert retriever.has_snapshot("snap") is True
    count = retriever.chunk_count("snap")

    second = retriever.index_repository("snap", REPO_FILES)
    assert second["cached"] is True
    assert second["chunks"] == count

    results = retriever.search("snap", "format price as dollars", top_k=2)
    assert results
    assert results[0].file_path == "tasklite/formatting.py"
    assert results[0].rank == 1
    assert 0.0 <= results[0].score <= 1.0

    results = retriever.search("snap", "persist new task with priority and tags", top_k=3)
    assert results[0].file_path == "tasklite/storage.py"
    assert results[0].qualname in {"TaskStore.add_task", "add_task"}

    # Following the initial index, changed chunks can be excluded.
    formatting_ids = {c.id for c in chunk_python_source("tasklite/formatting.py", REPO_FILES["tasklite/formatting.py"])}
    filtered = retriever.search("snap", "format price as dollars", top_k=3, exclude_ids=formatting_ids)
    assert all(chunk.id not in formatting_ids for chunk in filtered)

    # Empty query and empty repo are handled.
    assert retriever.search("snap", "   ") == []
    empty = Retriever(HashingEmbedder(), SQLiteVectorStore(":memory:"))
    stats = empty.index_repository("empty-snap", {"notes.txt": "hello"})
    assert stats["chunks"] == 0
    assert empty.has_snapshot("empty-snap") is True
    assert empty.search("empty-snap", "hello") == []

    # force=True re-indexes instead of reusing the cache.
    forced = retriever.index_repository("snap", REPO_FILES, force=True)
    assert forced["cached"] is False
    store.close()


def test_build_retrieval_query_collects_title_description_and_added_code():
    diff = parse_unified_diff(
        "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,3 @@\n def f():\n+    return g(1)\n     pass\n"
    )
    query = build_retrieval_query(diff, title="Add helper call", description="Uses g")
    assert "Add helper call" in query
    assert "Uses g" in query
    assert "file app.py" in query
    assert "return g(1)" in query
    assert "pass" not in query
    assert build_retrieval_query(parse_unified_diff(""), title="  ") == ""
