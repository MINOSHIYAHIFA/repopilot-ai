"""Embedding backends.

The default ``HashingEmbedder`` has no model download and is deterministic,
which keeps tests and offline demos fast. Production deployments can switch to
``SentenceTransformerEmbedder`` with ``REPOPILOT_EMBEDDING_BACKEND=sentence-transformers``.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "into",
    "def",
    "class",
    "return",
    "none",
    "true",
    "false",
    "import",
}


class Embedder(Protocol):
    name: str
    dimension: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _features(text: str) -> list[tuple[str, float]]:
    features: list[tuple[str, float]] = []
    for raw_token in _TOKEN_RE.findall(text):
        token = raw_token.lower()
        if token in _STOPWORDS:
            continue
        features.append((f"w:{token}", 1.0))
        if "_" in token or any(ch.isupper() for ch in raw_token):
            pieces = [p for p in re.split(r"_|(?=[A-Z])", raw_token) if p]
            for piece in pieces:
                piece_low = piece.lower()
                if len(piece_low) >= 2 and piece_low != token and piece_low not in _STOPWORDS:
                    features.append((f"s:{piece_low}", 0.7))
        if len(token) >= 4 and token.isalnum():
            padded = f"^{token}$"
            for size in (3, 4):
                for i in range(0, max(len(padded) - size + 1, 0)):
                    features.append((f"c:{padded[i : i + size]}", 0.25))
    return features


def _hash_feature(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    sign = 1.0 if (value >> 63) & 1 else -1.0
    return value & 0x7FFFFFFFFFFFFFFF, sign


class HashingEmbedder:
    """Signed feature-hashing embedder with identifier-aware tokenisation."""

    def __init__(self, dimension: int = 384) -> None:
        if dimension < 32:
            raise ValueError("embedding dimension must be at least 32")
        self.dimension = dimension
        self.name = f"hashing-{dimension}"

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for feature, weight in _features(text):
            slot, sign = _hash_feature(feature)
            vector[slot % self.dimension] += sign * weight
        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0:
            vector = [value / norm for value in vector]
        return vector

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class SentenceTransformerEmbedder:
    """Optional semantic embedder backed by sentence-transformers."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2") -> None:
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError(
                "sentence-transformers is not installed. Install the 'rag' extra: "
                "pip install -e '.[rag]'"
            ) from exc
        self.model_name = model_name
        self.name = f"sentence-transformers:{model_name}"
        self._model = SentenceTransformer(model_name)
        dim = self._model.get_sentence_embedding_dimension()
        if dim is None:
            probe = self._model.encode(["dimension probe"], normalize_embeddings=True)
            dim = len(probe[0])
        self.dimension = int(dim)

    def _encode(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._model.encode(
            list(texts), normalize_embeddings=True, show_progress_bar=False, convert_to_numpy=True
        )
        return [[float(x) for x in row] for row in vectors]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([text])[0]


def create_embedder(
    backend: str = "hashing",
    *,
    model_name: str = "all-MiniLM-L6-v2",
    dimension: int = 384,
) -> Embedder:
    normalized = (backend or "hashing").strip().lower()
    if normalized in {"hashing", "hash", "offline"}:
        return HashingEmbedder(dimension=dimension)
    if normalized in {"sentence-transformers", "sentence_transformers", "st"}:
        return SentenceTransformerEmbedder(model_name=model_name)
    raise ValueError(f"Unknown embedding backend: {backend!r}")
