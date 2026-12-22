"""Provider protocol, streaming telemetry, error redaction, and retry helpers."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import AsyncIterator, Protocol, Sequence, runtime_checkable

import httpx

from ..secrets import redact
from ..types import Frame, Message

BLIP_STATUS = frozenset({429, 500, 502, 503, 504})
BLIP_WAIT_S = 1.0
BLIP_MAX_WAIT_S = 5.0
_USAGE_LIMIT = re.compile(
    r"resource_exhausted|resource has been exhausted|insufficient_quota|usage limit|credits? balance"
    r"|insufficient credits|exceeded your current quota|model quota|quota (?:reached|exhausted)",
    re.I,
)


THINKING_HEADROOM = 1024  # thinking counts towards the reply limit, which would otherwise cut the reply off
_THINKS = re.compile(r"claude-(?:opus|sonnet|haiku|fable|mythos)-[5-9]|(?:^|/)(?:gpt-(?:[5-9]|\d\d)|o\d)(?![a-z])")


def thinks_by_default(model: str) -> bool:
    """Claude 5 and GPT-5 or later think unless told otherwise; TuxDive asks them for low effort."""
    m = model.lower()
    return bool(_THINKS.search(m)) and "-pro" not in m and "-chat" not in m


@dataclass
class StreamTiming:
    started: float = 0.0
    headers_at: float | None = None
    first_token_at: float | None = None
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    truncated: bool = False

    def __post_init__(self) -> None:
        if not self.started:
            self.started = time.perf_counter()

    def mark_headers(self) -> None:
        if self.headers_at is None:
            self.headers_at = time.perf_counter()

    def mark_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.perf_counter()

    def mark_done(self) -> None:
        self.done_at = time.perf_counter()

    @property
    def transport_ms(self) -> float:
        end = self.headers_at or self.first_token_at or self.started
        return max(0.0, (end - self.started) * 1000.0)

    @property
    def inference_ms(self) -> float:
        start = self.headers_at or self.started
        end = self.first_token_at or self.done_at or start
        return max(0.0, (end - start) * 1000.0)


class ProviderError(RuntimeError):
    """HTTP or protocol error from a model provider, always scrubbed of secrets."""

    def __init__(self, message: str, *, status: int | None = None, retry_after: float | None = None):
        super().__init__(redact(message))
        self.status = status
        self.retry_after = retry_after


def parse_retry_after(value: str | None) -> float | None:
    try:
        v = float((value or "").strip())
        return v if v >= 0 and math.isfinite(v) else None
    except ValueError:
        return None


def blip_delay(exc: BaseException) -> float | None:
    if isinstance(exc, ProviderError) and exc.status in BLIP_STATUS:
        return min(BLIP_MAX_WAIT_S, exc.retry_after) if exc.retry_after is not None else BLIP_WAIT_S
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)):
        return BLIP_WAIT_S
    return None


def is_self_tool_abort(exc: BaseException) -> bool:
    """True when a CLI provider was stopped for trying to use a tool of its own."""
    return isinstance(exc, ProviderError) and "tried to use a tool of its own" in str(exc).lower()


def is_usage_limit(exc: BaseException) -> bool:
    """True if the account has used up what the model's provider allows."""
    return isinstance(exc, ProviderError) and (exc.status == 429 or bool(_USAGE_LIMIT.search(str(exc))))


def error_message(exc: BaseException, model: str) -> str:
    """What the user is told. A used-up limit comes first, in plain words, then the provider's own text."""
    if is_usage_limit(exc):
        return (
            f"Usage limit reached for {model}. Wait until it resets, or pick another model in Settings > Models. "
            f"({exc})"
        )
    return str(exc)


def next_step_hint(exc: BaseException) -> str | None:
    if isinstance(exc, ProviderError):
        if exc.status in (401, 403):
            return "Check or re-enter your API key in Settings > Models (or export the env variable)."
        if exc.status == 402:
            return "Add credit to your account with this provider, or pick another model."
        if exc.status == 429:
            return "Rate limit reached — wait a moment or pick another model."
        if exc.status in BLIP_STATUS:
            return "Provider temporarily unavailable — retry or pick another model."
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
        return "Check your network connection (or verify your local Ollama/LM Studio server is running)."
    return None


@runtime_checkable
class Provider(Protocol):
    name: str
    model: str
    supports_images: bool
    coordinate_space: str
    timing: StreamTiming

    def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]: ...
