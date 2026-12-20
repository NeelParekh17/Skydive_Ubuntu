"""Wayland screen capture and input for TuxDive, through one shared desktop portal session.

The portal itself is spoken by `portal_helper.py` in a separate process. The user approves screen sharing
once in GNOME's own window; a restore token (mode 0600) then avoids asking again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from ..config import config_dir
from .keys import to_x11_keysym_name

SYSTEM_PYTHON = "/usr/bin/python3"
RETRY_AFTER_S = 20.0  # after a refusal, do not put the question on screen again at once
WAITING = "TuxDive is waiting: allow screen sharing and remote interaction in the window GNOME has opened."


class PortalUnavailable(RuntimeError):
    pass


def keysym_of_char(ch: str) -> int:
    """X11 keysym of a character: Latin-1 maps to itself, everything else to the Unicode range."""
    special = {"\n": 0xFF0D, "\r": 0xFF0D, "\t": 0xFF09, "\b": 0xFF08}
    if ch in special:
        return special[ch]
    cp = ord(ch)
    return cp if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF else 0x01000000 | cp


def keysym_of_key(canonical: str) -> int:
    """X11 keysym of one of TuxDive's own key names, such as 'control' or 'page_up'."""
    from Xlib import XK

    name = to_x11_keysym_name(canonical)
    if name == "ISO_Left_Tab":
        return 0xFE20
    return int(XK.string_to_keysym(name))


def _own_identity() -> list[str]:
    """GNOME remembers the screen permission per app and names the app after the systemd unit it runs in. Without a
    unit of its own the helper counts as whatever started TuxDive (a terminal, a browser), and each one asks again."""
    runtime = f"/run/user/{os.getuid()}"
    if os.environ.get("XDG_RUNTIME_DIR", runtime) != runtime or not os.path.exists(f"{runtime}/systemd/private"):
        return []
    if not shutil.which("systemd-run"):
        return []
    unit = f"app-skydive\\x2dubuntu-{uuid.uuid4().hex[:12]}.scope"
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}"]


class PortalSession:
    """Starts the helper on first use and talks to it. Safe to use from several threads."""

    def __init__(self, *, command: list[str] | None = None, start_timeout_s: float = 130.0):
        self._command = command
        self._start_timeout_s = start_timeout_s
        self._proc: subprocess.Popen[bytes] | None = None
        self._starting_proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._failed_at = float("-inf")
        self._error = ""
        self.origin = (0, 0)
        self.size = (0, 0)  # in the desktop's logical pixels, which AT-SPI and GNOME Shell use
        self.stream_size = (0, 0)  # PipeWire buffer pixels, which RemoteDesktop NotifyPointerMotionAbsolute uses
        self.session_gen = 0  # increments each time a fresh portal session is started

    def is_connected(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def _ensure(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if time.monotonic() - self._failed_at < RETRY_AFTER_S:
            raise PortalUnavailable(self._error)
        cmd = self._command or [
            *_own_identity(),
            SYSTEM_PYTHON,
            str(Path(__file__).with_name("portal_helper.py")),
            "--token-file",
            str(config_dir() / "portal-token"),
        ]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise self._fail(f"could not start the screen helper: {exc}") from exc
        self._starting_proc = proc
        gave_up = threading.Event()

        def give_up() -> None:
            gave_up.set()
            proc.kill()

        watchdog = threading.Timer(self._start_timeout_s, give_up)  # the user may take a while to answer
        notice = threading.Timer(3.0, lambda: print(WAITING, file=sys.stderr, flush=True))
        watchdog.daemon = notice.daemon = True
        watchdog.start()
        notice.start()
        try:
            hello = self._read(proc)[0]
        finally:
            watchdog.cancel()
            notice.cancel()
            self._starting_proc = None
        if not hello.get("ok"):
            proc.kill()
            proc.wait()
            if gave_up.is_set():
                raise self._fail("nobody answered the desktop's screen sharing question")
            raise self._fail(
                str(hello.get("error") or "Screen sharing did not start. Install python3-gi, gir1.2-gstreamer-1.0 and gstreamer1.0-pipewire")
            )
        self.origin = tuple(hello["position"])  # type: ignore[assignment]
        self.size = tuple(hello["size"])  # type: ignore[assignment]
        ss = hello.get("stream_size")
        self.stream_size = (int(ss[0]), int(ss[1])) if ss and len(ss) == 2 else self.size
        self.session_gen += 1
        self._proc = proc
        return proc

    def _ensure_started(self) -> None:
        """Open the session if needed, so that `origin` and `size` are known."""
        with self._lock:
            self._ensure()

    def _fail(self, message: str) -> PortalUnavailable:
        self._failed_at, self._error = time.monotonic(), f"Wayland screen access: {message}"
        return PortalUnavailable(self._error)

    @staticmethod
    def _read(proc: subprocess.Popen[bytes]) -> tuple[dict[str, Any], bytes]:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        if not line:
            return {"ok": False}, b""
        reply = json.loads(line)
        return reply, proc.stdout.read(reply["bytes"]) if reply.get("bytes") else b""

    def request(self, op: str, **fields: Any) -> tuple[dict[str, Any], bytes]:
        with self._lock:
            proc = self._ensure()
            assert proc.stdin is not None
            try:
                proc.stdin.write(json.dumps({"op": op, **fields}).encode() + b"\n")
                proc.stdin.flush()
                reply, raw = self._read(proc)
            except (OSError, ValueError) as exc:
                proc.kill()
                proc.wait()
                self._proc = None
                raise PortalUnavailable(f"Wayland screen access ended: {exc}") from exc
            if not reply.get("ok"):
                raise PortalUnavailable(str(reply.get("error") or "screen sharing was stopped"))
            return reply, raw

    def grab(self) -> tuple[Image.Image, int, int, int, int]:
        """Picture plus the logical screen area it shows (they differ on scaled displays)."""
        reply, raw = self.request("frame")
        img = Image.frombytes("RGB", (reply["width"], reply["height"]), raw)
        self.stream_size = img.size
        w, h = self.size if all(self.size) else img.size
        return img, *self.origin, w, h

    def close(self) -> None:
        # Unblock any thread waiting for an unapproved portal dialog before acquiring _lock
        starting = self._starting_proc
        if starting is not None and starting.poll() is None:
            try:
                starting.kill()
            except OSError:
                pass
        proc = None
        if self._lock.acquire(timeout=1.5):
            try:
                proc, self._proc = self._proc, None
            finally:
                self._lock.release()
        else:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


_shared: PortalSession | None = None
_shared_lock = threading.Lock()


def shared_session() -> PortalSession:
    """Screen and input use the same session, so the user is asked only once."""
    global _shared
    with _shared_lock:
        if _shared is None:
            import atexit

            _shared = PortalSession()
            atexit.register(_shared.close)
        return _shared


class PortalInput:
    """Mouse and keyboard with the same methods as the X11 XTest backend."""

    available = True

    def __init__(self, session: PortalSession | None = None) -> None:
        self._session = session or shared_session()
        self._pos = (640, 360)
        self._warmed_gen = 0
        self._keys_gen = 0

    def screen_size(self) -> tuple[int, int]:
        w, h = self._session.size
        ox, oy = self._session.origin
        return (ox + w, oy + h) if w and h else (1280, 720)

    def pointer_position(self) -> tuple[int, int]:
        from . import shell_ext

        return shell_ext.pointer_position() or self._pos

    def move(self, x: int, y: int) -> None:
        self._session._ensure_started()
        ox, oy = self._session.origin
        lw, lh = self._session.size
        bw, bh = self._session.stream_size
        # On scaled GNOME Wayland displays (e.g. 125% / 150%), NotifyPointerMotionAbsolute
        # expects coordinates in PipeWire stream buffer pixels, not logical pixels.
        sx = (x - ox) * (bw / lw) if (lw > 0 and bw > 0) else float(x - ox)
        sy = (y - oy) * (bh / lh) if (lh > 0 and bh > 0) else float(y - oy)
        fresh = self._warmed_gen != self._session.session_gen
        if fresh:
            # First pointer event on a newly opened RemoteDesktop session wakes Mutter's virtual
            # pointer seat; sending an initial motion + brief settle ensures the first click lands.
            self._session.request("move", x=max(0.0, sx - 2.0), y=max(0.0, sy - 2.0))
            time.sleep(0.06)
            self._warmed_gen = self._session.session_gen
        self._session.request("move", x=sx, y=sy)
        time.sleep(0.025)  # apps must notice the pointer arriving before a button goes down
        self._pos = (x, y)

    def button_down(self, button: str = "left") -> None:
        self._session.request("button", button=button, down=True)
        time.sleep(0.02)

    def button_up(self, button: str = "left") -> None:
        self._session.request("button", button=button, down=False)

    def scroll(self, dx: int, dy: int) -> None:
        from ..commands import NOTCH_UNIT

        for axis, amount, most in ((0, dy, 40), (1, dx, 12)):
            if amount:
                steps = max(1, min(most, abs(amount) // NOTCH_UNIT))
                for _ in range(steps):
                    self._session.request("scroll", axis=axis, steps=1 if amount > 0 else -1)

    def key_down(self, canonical_key: str) -> bool:
        return self._key(canonical_key, True)

    def key_up(self, canonical_key: str) -> bool:
        return self._key(canonical_key, False)

    def _key(self, canonical_key: str, down: bool) -> bool:
        if not (sym := keysym_of_key(canonical_key)):
            return False
        self._wake_keyboard()
        self._session.request("key", keysym=sym, down=down)
        return True

    def _wake_keyboard(self) -> None:
        """Without a real keyboard (remote or virtual machines) apps miss the first key while they notice ours."""
        self._session._ensure_started()
        if self._keys_gen == self._session.session_gen:
            return
        self._keys_gen = self._session.session_gen
        shift = keysym_of_key("shift")
        self._session.request("key", keysym=shift, down=True)
        self._session.request("key", keysym=shift, down=False)
        time.sleep(0.15)

    def type_text(self, text: str, *, delay_ms: int = 6) -> None:
        self._wake_keyboard()
        self._session.request("text", keysyms=[keysym_of_char(c) for c in text], delay_ms=delay_ms)

    def close(self) -> None:
        pass  # the session is shared with screen capture
