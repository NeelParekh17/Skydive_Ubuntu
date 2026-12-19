"""OpenAI streaming provider (Responses API primary with Chat Completions fallback)."""

from __future__ import annotations

from typing import Any, AsyncIterator, Sequence

from ..commands import PIXELS
from ..types import Frame, Message
from ._http import sse_json
from .base import THINKING_HEADROOM, ProviderError, StreamTiming, thinks_by_default


def build_responses_payload(
    model: str, messages: list[Message], images: Sequence[Frame], max_tokens: int
) -> dict[str, Any]:
    items: list[dict[str, Any]] = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts: list[dict[str, Any]] = [{"type": "input_text", "text": text}] if text else []
        for f in images:
            parts.append({"type": "input_image", "image_url": f.data_url()})
        items[-1]["content"] = parts
    payload: dict[str, Any] = {
        "model": model,
        "input": items,
        "stream": True,
        "store": False,
        "max_output_tokens": max_tokens,
    }
    if thinks_by_default(model):
        payload["reasoning"] = {"effort": "low"}
        payload["max_output_tokens"] = max_tokens + THINKING_HEADROOM
    return payload


def _hit_limit(ev: dict[str, Any]) -> bool:
    details = (ev.get("response") or {}).get("incomplete_details") or {}
    return details.get("reason") == "max_output_tokens"


class OpenAIProvider:
    supports_images = True
    coordinate_space = PIXELS

    def __init__(self, model: str, api_key: str | None, base_url: str = "https://api.openai.com/v1"):
        self.model = model
        self.name = f"openai:{model}"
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
            raise ProviderError("No OpenAI API key configured (set OPENAI_API_KEY or save in Settings).")
        self.timing = StreamTiming()
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        payload = build_responses_payload(self.model, messages, images, max_tokens)

        saw_any = False
        async for ev in sse_json(
            f"{self.base_url}/responses",
            headers=headers,
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
        ):
            saw_any = True
            kind = ev.get("type")
            if kind == "response.output_text.delta":
                delta = ev.get("delta")
                if isinstance(delta, str) and delta:
                    self.timing.mark_token()
                    yield delta
            elif kind == "response.completed" or (kind == "response.incomplete" and _hit_limit(ev)):
                self.timing.truncated = kind == "response.incomplete"  # what has arrived still counts
                usage = (ev.get("response") or {}).get("usage") or {}
                self.timing.input_tokens = usage.get("input_tokens")
                self.timing.output_tokens = usage.get("output_tokens")
                self.timing.mark_done()
                return
            elif kind in ("error", "response.failed", "response.incomplete", "response.refusal.done"):
                err = ev.get("error") or (ev.get("response") or {}).get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise ProviderError(f"OpenAI {kind}: {msg or 'request failed'}")
        if not saw_any:
            raise ProviderError("OpenAI Responses stream returned no events")
        self.timing.mark_done()


def create(model: str, config) -> OpenAIProvider:
    return OpenAIProvider(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
