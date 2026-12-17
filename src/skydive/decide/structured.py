"""Structured JSON decider powered by any configured streaming provider."""

from __future__ import annotations

import asyncio
import json
import re
import time

from ..providers.base import Provider
from ..types import Frame, Message
from .base import Decision
from .local import LocalDecider

_JSON_OBJ = re.compile(r"\{.*\}", re.S)

_RISK_SYSTEM = (
    "You are a fast desktop safety classifier. Answer ONLY valid JSON: "
    '{"risky": true|false, "score": 0.0-1.0, "reason": "short reason"}. '
    "Mark risky=true ONLY for irreversible or sensitive actions: sending emails/messages, "
    "deleting files/data, financial payments/orders, submitting forms, or entering passwords/credentials. "
    "Ordinary navigation, scrolling, clicking tabs, typing search queries, or opening apps is NOT risky."
)

_DONE_SYSTEM = (
    "You verify whether a desktop task is complete based on the screenshot and summary. "
    'Answer ONLY valid JSON: {"done": true|false, "score": 0.0-1.0, "reason": "short reason"}.'
)


class StructuredDecider:
    def __init__(self, provider: Provider, timeout_s: float = 6.0):
        self.provider = provider
        self.name = f"structured:{provider.name}"
        self.timeout_s = timeout_s
        self._fallback = LocalDecider()

    async def _ask_json(self, system: str, user: str, frame: Frame | None) -> dict | None:
        msgs = [Message("system", system), Message("user", user)]
        imgs = (frame,) if (frame is not None and getattr(self.provider, "supports_images", True)) else ()
        chunks: list[str] = []

        async def _collect() -> str:
            async for delta in self.provider.stream(msgs, images=imgs, max_tokens=120):
                chunks.append(delta)
            return "".join(chunks)

        try:
            raw = await asyncio.wait_for(_collect(), timeout=self.timeout_s)
            m = _JSON_OBJ.search(raw)
            if not m:
                return None
            parsed = json.loads(m.group(0))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    async def assess_risk(
        self,
        command_desc: str,
        *,
        task: str = "",
        target_desc: str = "",
        dialog_text: str = "",
        frame: Frame | None = None,
    ) -> Decision:
        t0 = time.perf_counter()
        prompt = (
            f"User task: {task}\n"
            f"Planned command: {command_desc}\n"
            f"Target element: {target_desc or '(unknown)'}\n"
            f"Dialog context: {dialog_text or '(none)'}"
        )
        data = await self._ask_json(_RISK_SYSTEM, prompt, frame)
        if data is None:
            fb = await self._fallback.assess_risk(
                command_desc, task=task, target_desc=target_desc, dialog_text=dialog_text, frame=frame
            )
            return Decision(fb.value, fb.score, f"fallback: {fb.reason}", (time.perf_counter() - t0) * 1000)

        risky = bool(data.get("risky", False))
        try:
            score = max(0.0, min(1.0, float(data.get("score", 0.8 if risky else 0.1))))
        except (TypeError, ValueError):
            score = 0.8 if risky else 0.1
        reason = str(data.get("reason") or ("risky" if risky else "safe"))[:120]
        return Decision(risky or score >= 0.65, score, reason, (time.perf_counter() - t0) * 1000)

    async def check_done(
        self,
        task: str,
        summary: str,
        *,
        frame: Frame | None = None,
    ) -> Decision:
        t0 = time.perf_counter()
        prompt = f"User task: {task}\nAgent claimed summary: {summary}"
        data = await self._ask_json(_DONE_SYSTEM, prompt, frame)
        if data is None:
            return await self._fallback.check_done(task, summary, frame=frame)
        done = bool(data.get("done", True))
        try:
            score = max(0.0, min(1.0, float(data.get("score", 0.8 if done else 0.2))))
        except (TypeError, ValueError):
            score = 0.8 if done else 0.2
        reason = str(data.get("reason") or summary)[:120]
        return Decision(done, score, reason, (time.perf_counter() - t0) * 1000)
