"""Thread-safe and asyncio-friendly emergency KillSwitch (Esc x2, user takeover, Stop)."""

from __future__ import annotations

import threading
import time
from typing import Callable


class KillSwitch:
    """Emergency stop & pause latch shared across hotkeys, GUI, planner, and executor."""

    DOUBLE_ESC_WINDOW_S = 1.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._paused = False
        self._reason = ""
        self._last_esc_ts = 0.0
        self._callbacks: list[Callable[[str], None]] = []

    def on_stop(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            self._callbacks.append(cb)

    def reset(self) -> None:
        with self._lock:
            self._stopped = False
            self._paused = False
            self._reason = ""

    def trigger(self, reason: str = "Stopped by user") -> None:
        with self._lock:
            self._stopped = True
            self._reason = reason
            cbs = list(self._callbacks)
        # Also when already stopped: the task may be over, but Skydive still be talking
        for cb in cbs:
            try:
                cb(reason)
            except Exception:
                pass

    def pause(self, reason: str = "Paused — user took control") -> None:
        with self._lock:
            self._paused = True
            if not self._reason:
                self._reason = reason

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def record_escape(self, now: float | None = None) -> bool:
        """Record an Escape press; returns True and triggers kill switch on double-Esc within 1s."""
        t = time.monotonic() if now is None else now
        with self._lock:
            delta = t - self._last_esc_ts
            self._last_esc_ts = t
            triggered = 0.0 < delta <= self.DOUBLE_ESC_WINDOW_S
        if triggered:
            self.trigger("Emergency stop (Esc pressed twice)")
            return True
        return False

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason
