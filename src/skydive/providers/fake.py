"""Offline scripted Fake provider for zero-key demos, onboarding, and tests."""

from __future__ import annotations

import asyncio
from typing import AsyncIterator, Sequence

from ..commands import PIXELS
from ..types import Frame, Message
from .base import StreamTiming


class FakeProvider:
    supports_images = True
    coordinate_space = PIXELS

    def __init__(self, model: str = "demo", script: list[str] | None = None):
        self.model = model or "demo"
        self.name = f"fake:{self.model}"
        self.script = list(script) if script else []
        self._turn = 0
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        self.timing.mark_headers()

        if self.script:
            idx = min(self._turn, len(self.script) - 1)
            self._turn += 1
            text = self.script[idx]
        else:
            w = images[0].width if images else 1280
            h = images[0].height if images else 720
            cx, cy = w // 2, h // 2
            sys_text = " ".join(m.content for m in messages if m.role == "system").lower()
            user_text = " ".join(m.content for m in messages if m.role == "user").lower()

            if "guide mode" in sys_text:
                text = (
                    'answer "## Skydive Ubuntu Guide Demo\\n1. Look at the highlighted center area.\\n'
                    '2. In Guide mode, Skydive explains and draws on screen without ever clicking."\n'
                    f'box {max(10, cx - 140)} {max(10, cy - 60)} 280 120 "Target area"\n'
                    f'step 1 {cx} {cy} "Start here"\n'
                    f'point {cx} {cy} "Demo pointer"\n'
                    'done "Shown the interactive Guide overlay demo."\n'
                )
            elif "scroll" in user_text:
                text = f"scroll {cx} {cy} 0 360\ndone \"Scrolled down cleanly.\"\n"
            else:
                text = (
                    f'say "Running offline demo on Ubuntu ({w}x{h})."\n'
                    f'box {max(10, cx - 100)} {max(10, cy - 40)} 200 80 "Demo target"\n'
                    f"move {cx} {cy}\n"
                    f"click {cx} {cy} left\n"
                    'done "Offline demo finished — pick any model in Settings to run live."\n'
                )

        for line in text.splitlines(keepends=True):
            await asyncio.sleep(0.015)
            self.timing.mark_token()
            yield line
        self.timing.mark_done()


def create(model: str, config) -> FakeProvider:
    return FakeProvider(model or "demo")
