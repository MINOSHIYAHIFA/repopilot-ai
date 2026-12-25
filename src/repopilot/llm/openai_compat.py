"""OpenAI-compatible hosted provider (works with many free-tier endpoints)."""

from __future__ import annotations

import httpx

from .base import ChatMessage, LLMProvider, ProviderError, ReviewTask


class OpenAICompatibleProvider(LLMProvider):
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if not api_key:
            raise ValueError(
                "Hosted LLM provider requires REPOPILOT_OPENAI_API_KEY (or use provider 'ollama'/'offline')"
            )
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._extra_headers = extra_headers or {}

    def _post(self, client: httpx.Client, payload: dict) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self._extra_headers,
        }
        return client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)

    def complete(
        self,
        messages: list[ChatMessage],
        task: ReviewTask,
        *,
        step: int,
        must_final: bool,
    ) -> str:
        base_payload = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": 0.1,
        }
        payload = {**base_payload, "response_format": {"type": "json_object"}}
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                response = self._post(client, payload)
                if response.status_code in {400, 404, 422} and "response_format" in response.text:
                    # Some OpenAI-compatible gateways reject response_format; retry once.
                    response = self._post(client, base_payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"Hosted LLM timed out after {self.timeout:.0f}s") from exc
        except httpx.RequestError as exc:
            raise ProviderError(f"Could not reach hosted LLM at {self.base_url}: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text.strip().replace("\n", " ")[:300]
            raise ProviderError(f"Hosted LLM returned HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError("Hosted LLM returned a non-JSON response") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("Hosted LLM response is missing choices[0].message.content") from exc
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("Hosted LLM returned an empty response")
        return content
