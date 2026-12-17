"""Fast decision model protocol for bounded safety and completion judgments."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..types import Frame


@dataclass
class Decision:
    value: bool
    score: float  # 0.0 .. 1.0
    reason: str = ""
    latency_ms: float = 0.0


@runtime_checkable
class Decider(Protocol):
    name: str

    async def assess_risk(
        self,
        command_desc: str,
        *,
        task: str = "",
        target_desc: str = "",
        dialog_text: str = "",
        frame: Frame | None = None,
    ) -> Decision: ...

    async def check_done(
        self,
        task: str,
        summary: str,
        *,
        frame: Frame | None = None,
    ) -> Decision: ...
