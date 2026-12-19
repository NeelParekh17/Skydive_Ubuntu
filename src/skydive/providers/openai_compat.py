"""OpenAI-compatible Chat Completions SSE streaming adapter.

Powers: OpenRouter, DeepSeek, Groq, Ollama, LM Studio, vLLM, llama.cpp, LiteLLM,
or any self-hosted server exposing /v1/chat/completions.
"""

from __future__ import annotations

from typing import Any, AsyncIterator, Sequence

from ..commands import model_coordinate_space
from ..secrets import KEYLESS_VENDORS
from ..types import Frame, Message
from ._http import is_loopback_url, sse_json
from .base import THINKING_HEADROOM, ProviderError, StreamTiming, thinks_by_default


def build_payload(
    model: str,
    messages: list[Message],
    images: Sequence[Frame],
    max_tokens: int,
    *,
    think_off: bool = False,
    low_effort: bool = False,
) -> dict[str, Any]:
    out: list[dict[str, Any]] = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not out or out[-1]["role"] != "user":
            out.append({"role": "user", "content": ""})
        text = out[-1]["content"]
        parts: list[dict[str, Any]] = [{"type": "image_url", "image_url": {"url": f.data_url()}} for f in images]
        if text:
            parts.append({"type": "text", "text": text})
        out[-1]["content"] = parts

    payload: dict[str, Any] = {
        "model": model,
        "messages": out,
        "stream": True,
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if think_off:
        payload["think"] = False
        payload["reasoning_effort"] = "none"
    if low_effort:
        payload["reasoning"] = {"effort": "low"}
        payload["max_tokens"] = max_tokens + THINKING_HEADROOM
        del payload["temperature"]  # these models do not take one
    return payload


class OpenAICompatibleProvider:
    supports_images = True

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str,
        *,
        vendor: str = "openai-compatible",
        think_off: bool = False,
        extra_headers: dict[str, str] | None = None,
    ):
        self.vendor = vendor
        self.model = model
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.think_off = think_off
        self.extra_headers = extra_headers or {}
        self.coordinate_space = model_coordinate_space(model)
        self.timing = StreamTiming()

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", **self.extra_headers}
        if self._key:
            h["Authorization"] = f"Bearer {self._key}"
        return h

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        if not self.base_url:
            raise ProviderError(f"No base URL configured for {self.vendor}")
        if not self._key and self.vendor not in KEYLESS_VENDORS and not is_loopback_url(self.base_url):
            raise ProviderError(f"No API key configured for {self.vendor} (save in Settings or set env var).")

        self.timing = StreamTiming()
        low_effort = self.vendor == "openrouter" and thinks_by_default(self.model)
        payload = build_payload(
            self.model, messages, images, max_tokens, think_off=self.think_off, low_effort=low_effort
        )
        async for ev in sse_json(
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
        ):
            if "error" in ev:
                err = ev["error"]
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
                raise ProviderError(f"{self.vendor} error: {msg[:200]}")
            for choice in ev.get("choices") or []:
                delta = choice.get("delta") or {}
                text = delta.get("content")
                if isinstance(text, str) and text:
                    self.timing.mark_token()
                    yield text
                if choice.get("finish_reason") == "length":
                    self.timing.truncated = True
            usage = ev.get("usage")
            if isinstance(usage, dict):
                self.timing.input_tokens = usage.get("prompt_tokens")
                self.timing.output_tokens = usage.get("completion_tokens")
        self.timing.mark_done()


def create(model: str, config, vendor: str = "openai-compatible") -> OpenAICompatibleProvider:
    base_url = config.base_url(vendor)
    api_key = config.api_key(vendor)
    think_off = vendor == "ollama"
    extra: dict[str, str] = {}
    if vendor == "openrouter":
        extra = {
            "HTTP-Referer": "https://github.com/skydive-ubuntu/skydive-ubuntu",
            "X-Title": "Skydive Ubuntu",
        }
    return OpenAICompatibleProvider(
        model,
        api_key=api_key,
        base_url=base_url,
        vendor=vendor,
        think_off=think_off,
        extra_headers=extra,
    )
