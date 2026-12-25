"""Local Ollama provider."""

from __future__ import annotations

from typing import Any

import httpx

from .base import ChatMessage, LLMProvider, ProviderError, ReviewTask


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5-coder:7b",
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._transport = transport

    def complete(
        self,
        messages: list[ChatMessage],
        task: ReviewTask,
        *,
        step: int,
        must_final: bool,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.1, "num_ctx": 8192},
        }
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                response = client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Ollama timed out after {self.timeout:.0f}s") from exc
        except httpx.RequestError as exc:
            raise ProviderError(
                f"Could not reach Ollama at {self.base_url}. Is `ollama serve` running? ({exc})"
            ) from exc
        if response.status_code >= 400:
            detail = response.text.strip().replace("\n", " ")[:300]
            raise ProviderError(f"Ollama returned HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("Ollama returned a non-JSON response") from exc
        content = (data.get("message") or {}).get("content") or data.get("response")
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("Ollama returned an empty response")
        return content
