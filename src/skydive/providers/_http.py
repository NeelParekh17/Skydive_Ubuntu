"""Shared async httpx SSE streaming helper."""

from __future__ import annotations

import ipaddress
import json
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx

from ..secrets import redact
from .base import ProviderError, StreamTiming, parse_retry_after


def is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").strip().lower()
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def safe_error_text(raw: bytes, limit: int = 240) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("type") or err.get("code") or ""
                if msg:
                    text = str(msg)
            elif isinstance(err, str):
                text = err
            elif "message" in parsed:
                text = str(parsed["message"])
    except json.JSONDecodeError:
        pass
    return redact(" ".join(text.split()))[:limit]


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming,
    base_url: str,
) -> AsyncIterator[dict[str, Any]]:
    """POST JSON payload and yield parsed JSON SSE `data:` events."""
    local = is_loopback_url(base_url)
    read_timeout = 300.0 if local else 60.0
    timeout = httpx.Timeout(connect=15.0, read=read_timeout, write=30.0, pool=15.0)
    host = urlsplit(url).hostname or base_url

    async with httpx.AsyncClient(timeout=timeout, trust_env=not local) as client:
        try:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                timing.mark_headers()
                if not resp.is_success:
                    reason = safe_error_text(await resp.aread())
                    raise ProviderError(
                        f"HTTP {resp.status_code} from {host}" + (f": {reason}" if reason else ""),
                        status=resp.status_code,
                        retry_after=parse_retry_after(resp.headers.get("retry-after")),
                    )
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        return
                    try:
                        ev = json.loads(data)
                    except json.JSONDecodeError:
                        raise ProviderError(f"{host} returned invalid JSON in SSE stream") from None
                    if isinstance(ev, dict):
                        yield ev
        except httpx.TimeoutException as exc:
            hint = " (try --max-width 960 for faster local vision)" if local else ""
            raise ProviderError(f"Timed out waiting for {host}{hint}") from exc
        except httpx.ConnectError as exc:
            raise ProviderError(f"Cannot connect to {host} ({base_url})") from exc
