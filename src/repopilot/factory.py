"""Application wiring helpers shared by the web app and the CLI."""

from __future__ import annotations

from .config import Settings
from .embeddings import create_embedder
from .llm import create_provider
from .reviewer import ReviewEngine
from .static_analysis import StaticAnalyzer
from .vector_store import create_vector_store


def build_engine(settings: Settings, *, in_memory: bool = False) -> ReviewEngine:
    """Create a review engine from runtime settings.

    Persistent storage lives under ``settings.data_dir`` so indexed snapshots
    are reused across reviews served by the same deployment. One-shot CLI
    commands pass ``in_memory=True`` to avoid leaving files behind.
    """

    settings.ensure_directories()
    embedder = create_embedder(
        settings.embedding_backend,
        model_name=settings.embedding_model,
        dimension=settings.embedding_dimension,
    )
    if in_memory:
        vector_store = create_vector_store("sqlite", ":memory:")
    elif settings.vector_backend == "chroma":
        vector_store = create_vector_store("chroma", settings.vector_path / "chroma")
    else:
        vector_store = create_vector_store("sqlite", settings.vector_path / "vectors.db")
    provider = create_provider(settings.llm_provider, settings)
    return ReviewEngine(
        provider=provider,
        embedder=embedder,
        vector_store=vector_store,
        static_analyzer=StaticAnalyzer(),
    )
