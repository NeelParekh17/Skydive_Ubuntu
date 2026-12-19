"""Anthropic Messages API streaming adapter over httpx."""

from __future__ import annotations

from typing import Any, AsyncIterator, Sequence

from ..commands import PIXELS
from ..types import Frame, Message
from ._http import sse_json
from .base import THINKING_HEADROOM, ProviderError, StreamTiming, thinks_by_default

ANTHROPIC_VERSION = "2023-06-01"


def build_payload(
    model: str, messages: list[Message], images: Sequence[Frame], max_tokens: int
) -> dict[str, Any]:
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    convo: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue
        convo.append({"role": m.role, "content": [{"type": "text", "text": m.content}]})
    if images:
        if not convo or convo[-1]["role"] != "user":
            convo.append({"role": "user", "content": []})
        img_blocks = [
            {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}}
            for f in images
        ]
        convo[-1]["content"] = img_blocks + convo[-1]["content"]
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": convo,
        "stream": True,
    }
    if system:
        payload["system"] = system
    if model.startswith("claude-haiku-5-5"):
        payload["thinking"] = {"type": "disabled"}  # on by default, and it would use up the small max_tokens
    elif thinks_by_default(model):
        payload["output_config"] = {"effort": "low"}
        payload["max_tokens"] = max_tokens + THINKING_HEADROOM
    return payload


class AnthropicProvider:
    supports_images = True
    coordinate_space = PIXELS

    def __init__(self, model: str, api_key: str | None, base_url: str = "https://api.anthropic.com/v1"):
        self.model = model
        self.name = f"anthropic:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("No Anthropic API key configured (set ANTHROPIC_API_KEY or save in Settings).")
        self.timing = StreamTiming()
        headers = {
            "x-api-key": self._key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        payload = build_payload(self.model, messages, images, max_tokens)

        async for ev in sse_json(
            f"{self.base_url}/messages",
            headers=headers,
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
        ):
            kind = ev.get("type")
            if kind == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta":
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        self.timing.mark_token()
                        yield text
            elif kind == "message_start":
                usage = (ev.get("message") or {}).get("usage") or {}
                self.timing.input_tokens = usage.get("input_tokens")
            elif kind == "message_delta":
                usage = ev.get("usage") or {}
                self.timing.output_tokens = usage.get("output_tokens")
                stop = (ev.get("delta") or {}).get("stop_reason")
                if stop == "max_tokens":
                    self.timing.truncated = True
                elif stop == "refusal":
                    raise ProviderError(f"{self.model} declined this request. Rephrase it, or pick another model.")
            elif kind == "error":
                err = ev.get("error") or {}
                raise ProviderError(f"Anthropic error: {err.get('message') or err.get('type') or 'unknown'}")
            elif kind == "message_stop":
                self.timing.mark_done()
                return
        self.timing.mark_done()


def create(model: str, config) -> AnthropicProvider:
    return AnthropicProvider(
        model,
        api_key=config.api_key("anthropic"),
        base_url=config.base_url("anthropic") or "https://api.anthropic.com/v1",
    )
