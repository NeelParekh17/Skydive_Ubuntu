"""Share the mouse with the user: while they are moving it, Skydive's input waits instead of stopping."""

from __future__ import annotations

import threading
import time


class UserMouse:
    """Written by the input monitor thread, read by the executor."""

    IDLE_S = 1.0  # still for this long = the user is done

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = float("-inf")
        self._clicked = False

    def used(self, *, clicked: bool = False) -> None:
        """The user moved the mouse, scrolled or clicked."""
        now = time.monotonic()
        with self._lock:
            if now - self._last >= self.IDLE_S:
                self._clicked = False  # a new burst of use
            self._last = now
            self._clicked = self._clicked or clicked

    def reset(self) -> None:
        with self._lock:
            self._last, self._clicked = float("-inf"), False

    @property
    def busy(self) -> bool:
        with self._lock:
            return time.monotonic() - self._last < self.IDLE_S

    def take_clicked(self) -> bool:
        """Did the user click or scroll in the latest burst? Each burst is reported once."""
        with self._lock:
            clicked, self._clicked = self._clicked, False
            return clicked
