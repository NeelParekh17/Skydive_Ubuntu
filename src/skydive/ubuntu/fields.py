"""Which text field has the keyboard, and what is in it. See field_helper.py.

Many apps cannot be read (Chrome started without its accessibility switch, for example). Every method then says that
it does not know, and the caller goes by the picture instead.
"""

from __future__ import annotations

import json
import select
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SYSTEM_PYTHON = "/usr/bin/python3"
ANSWER_S = 0.7
FIRST_ANSWER_S = 2.5  # it may still be starting
RETRY_AFTER_S = 30.0


@dataclass
class Field:
    number: int  # another number means that something else has the focus
    lost: int  # how often a window has lost the keyboard so far
    known: bool = False  # the rest is only filled in for a text field that can be read
    text: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # counted from the app's own window
    pid: int = 0
    frame: tuple[str, int, int] = ("", 0, 0)  # title and size of that window


class FieldReader:
    def __init__(self, *, command: list[str] | None = None, off: bool = False):
        self._command = command or [SYSTEM_PYTHON, str(Path(__file__).with_name("field_helper.py"))]
        self._proc: subprocess.Popen[bytes] | None = None
        self._answered = False
        self._lock = threading.Lock()
        self._failed_at = float("inf") if off else float("-inf")

    def start(self) -> None:
        """Start following the focus. It only sees changes from then on, so this belongs before the first click."""
        with self._lock:
            self._start()

    def _start(self) -> subprocess.Popen[bytes] | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if time.monotonic() - self._failed_at < RETRY_AFTER_S:
            return None
        self._answered = False
        try:
            self._proc = subprocess.Popen(
                self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError:
            self._failed_at = time.monotonic()
        return self._proc

    def _ask(self, op: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            proc = self._start()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return {}
            try:
                proc.stdin.write(json.dumps({"op": op, **fields}).encode() + b"\n")
                proc.stdin.flush()
                if select.select([proc.stdout], [], [], ANSWER_S if self._answered else FIRST_ANSWER_S)[0]:
                    reply = json.loads(proc.stdout.readline())
                    self._answered = True
                    return {} if "error" in reply else reply
            except (OSError, ValueError):
                pass
            proc.kill()  # a late answer would be taken for the next one
            proc.wait()
            self._proc, self._failed_at = None, time.monotonic()
            return {}

    def field(self) -> Field | None:
        r = self._ask("field")
        if not r:
            return None
        if not r["known"]:
            return Field(r["number"], r["lost"])
        return Field(r["number"], r["lost"], True, r["text"], tuple(r["rect"]), r["pid"], tuple(r["frame"]))

    def other_field_at(self, x: int, y: int, *, on_screen: bool) -> bool:
        return bool(self._ask("at", x=x, y=y, on_screen=on_screen).get("other"))

    def focus_it(self) -> bool:
        """Give the keyboard to the field that `other_field_at` found."""
        return bool(self._ask("focus").get("done"))

    def it_has_focus(self, timeout_s: float) -> bool:
        until = time.monotonic() + timeout_s
        while not self._ask("on_target").get("there"):
            if time.monotonic() >= until:
                return False
            time.sleep(0.015)
        return True

    def close(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()
            proc.wait()


def _plain(text: str) -> str:
    """Letters and digits only: a field may add spaces, commas or brackets of its own, or use capitals."""
    return "".join(c for c in text.casefold() if c.isalnum())


def missing_end(before: str, after: str, text: str) -> str | None:
    """What of `text` is still missing in a field that held `before` and now holds `after`.

    "" = nothing, `text` = all of it, None = something else is wrong, such as a gap in the middle.
    """
    if text in after and (after != before or after == text):
        return ""
    if after == before:
        return text
    plain = _plain(text)
    if plain and plain in _plain(after):
        return ""
    for n in range(len(text) - 1, 0, -1):
        if after.endswith(text[:n]):
            return text[n:]
    return text if not after else None  # typing over a selection may have removed it and then stopped
