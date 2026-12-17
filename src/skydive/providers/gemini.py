"""Google Gemini streaming SSE adapter with automatic 0-1000 coordinate space."""

from __future__ import annotations

import re
from typing import Any, AsyncIterator, Sequence

from ..commands import NORM1000
from ..types import Frame, Message
from ._http import sse_json
from .base import ProviderError, StreamTiming

THINKING_HEADROOM = 1024


def default_thinking(model: str) -> dict[str, Any] | None:
    """Minimize thinking latency for interactive desktop control loops."""
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", model.lower())
    if not m:
        return None
    major = int(m.group(1))
    minor = int(m.group(2)) if m.group(2) is not None else 0
    if major >= 4:
        return {"thinkingLevel": "low"}
    if "flash" not in model.lower():
        return None
    if major < 3:
        return {"thinkingBudget": 0}
    if major == 3 and minor >= 8:
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


def build_payload(
    messages: list[Message],
    images: Sequence[Frame],
    max_tokens: int,
    thinking: dict[str, Any] | None,
) -> dict[str, Any]:
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    contents: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "model" if m.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.content}]})
    if images:
        if not contents or contents[-1]["role"] != "user":
            contents.append({"role": "user", "parts": []})
        img_parts = [{"inline_data": {"mime_type": f.mime, "data": f.b64()}} for f in images]
        contents[-1]["parts"] = img_parts + contents[-1]["parts"]

    budget = max_tokens
    if thinking and thinking.get("thinkingBudget") != 0 and thinking.get("thinkingLevel") != "minimal":
        budget = max_tokens + THINKING_HEADROOM
    gen: dict[str, Any] = {"maxOutputTokens": budget, "temperature": 0.2}
    if thinking:
        gen["thinkingConfig"] = dict(thinking)
    payload: dict[str, Any] = {"contents": contents, "generationConfig": gen}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return payload


class GeminiProvider:
    supports_images = True
    coordinate_space = NORM1000

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    ):
        self.model = model.removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.thinking = default_thinking(self.model)
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("No Gemini API key configured (set GEMINI_API_KEY or save in Settings).")
        url = f"{self.base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}
        payload = build_payload(messages, images, max_tokens, self.thinking)

        retried = False
        while True:
            self.timing = StreamTiming()
            yielded = False
            try:
                async for ev in sse_json(
                    url,
                    headers=headers,
                    payload=payload,
                    timing=self.timing,
                    base_url=self.base_url,
                ):
                    if "error" in ev:
                        err = ev["error"] if isinstance(ev["error"], dict) else {}
                        raise ProviderError(
                            f"Gemini error: {err.get('message') or err.get('status') or 'unknown'}"
                        )
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            text = part.get("text")
                            if text and not part.get("thought"):
                                self.timing.mark_token()
                                yielded = True
                                yield text
                        if cand.get("finishReason") == "MAX_TOKENS":
                            self.timing.truncated = True
                    usage = ev.get("usageMetadata") or {}
                    if usage:
                        self.timing.input_tokens = usage.get("promptTokenCount")
                        self.timing.output_tokens = usage.get("candidatesTokenCount")
                self.timing.mark_done()
                return
            except ProviderError as exc:
                # Some Gemini models reject thinkingConfig with HTTP 400; retry cleanly once without it
                if not retried and not yielded and exc.status == 400:
                    if payload["generationConfig"].pop("thinkingConfig", None) is not None:
                        retried = True
                        continue
                raise


def create(model: str, config) -> GeminiProvider:
    return GeminiProvider(
        model,
        api_key=config.api_key("gemini"),
        base_url=config.base_url("gemini") or "https://generativelanguage.googleapis.com/v1beta",
    )
