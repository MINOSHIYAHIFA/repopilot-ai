"""Swappable LLM provider factory."""

from __future__ import annotations

from ..config import Settings
from .base import (
    AgentDecision,
    ChatMessage,
    DecisionParseError,
    LLMProvider,
    ProviderError,
    ReviewTask,
    extract_json_object,
    parse_decision,
)
from .offline import OfflineProvider
from .ollama import OllamaProvider
from .openai_compat import OpenAICompatibleProvider

__all__ = [
    "AgentDecision",
    "ChatMessage",
    "DecisionParseError",
    "LLMProvider",
    "OfflineProvider",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "ProviderError",
    "ReviewTask",
    "create_provider",
    "extract_json_object",
    "parse_decision",
]


def create_provider(name: str, settings: Settings) -> LLMProvider:
    normalized = (name or settings.llm_provider or "offline").strip().lower()
    if normalized in {"offline", "heuristic", "none"}:
        return OfflineProvider()
    if normalized == "ollama":
        return OllamaProvider(
            base_url=settings.ollama_base_url,
            model=settings.llm_model,
            timeout=settings.llm_timeout_seconds,
        )
    if normalized in {"openai", "openai_compatible", "hosted"}:
        model = settings.llm_model
        # Ollama-style default model names are not valid hosted identifiers.
        if model == "qwen2.5-coder:7b":
            model = "gpt-4o-mini"
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key,
            model=model,
            base_url=settings.openai_base_url,
            timeout=settings.llm_timeout_seconds,
        )
    raise ValueError(f"Unknown LLM provider: {name!r} (expected offline, ollama or openai)")
