"""Client for TuxDive's small GNOME Shell extension, which Wayland needs for windows and shortcuts.

It is installed by `tuxdive setup wayland`. Without it TuxDive still sees the screen and can click and type,
but cannot tell windows apart, and the talk shortcut works only while a TuxDive window is in front.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

UUID = "skydive@skydive-ubuntu"
_DEST = ["--session", "--dest", "org.skydive.Shell", "--object-path", "/org/skydive/Shell"]
_KEYS = {"control": "<Control>", "alt": "<Alt>", "shift": "<Shift>", "super": "<Super>"}

_available: bool | None = None
_checked_at = 0.0


def source_dir() -> Path:
    return Path(__file__).with_name("gnome_extension") / UUID


def install() -> tuple[bool, str]:
    """Copy the extension into the user's folder and switch it on (GNOME loads it at the next login)."""
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    target = base / "gnome-shell" / "extensions" / UUID
    if not shutil.which("gnome-extensions"):
        return False, "GNOME Shell was not found; the extension is only for GNOME"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source_dir(), target)
    if subprocess.run(["gnome-extensions", "enable", UUID], capture_output=True, timeout=10).returncode == 0:
        return True, f"installed and switched on: {target}"
    # GNOME has not seen the new folder yet, so note it in the settings it reads at login
    res = subprocess.run(
        ["gsettings", "get", "org.gnome.shell", "enabled-extensions"], capture_output=True, text=True, timeout=10
    )
    names = re.findall(r"'([^']+)'", res.stdout)
    if UUID not in names:
        value = "[" + ", ".join(f"'{n}'" for n in [*names, UUID]) + "]"
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", value], check=True, timeout=10)
    return True, f"installed: {target}. Log out and in again to start it"


def _call(method: str, *args: str, timeout_s: float = 2.0) -> str | None:
    try:
        res = subprocess.run(
            ["gdbus", "call", *_DEST, "--method", f"org.skydive.Shell.{method}", "--", *args],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def available(*, recheck: bool = False) -> bool:
    global _available, _checked_at
    now = time.monotonic()
    if recheck or _available is None or (not _available and now - _checked_at > 15.0):
        _available, _checked_at = _call("Pointer") is not None, now
    return _available


def _unquote_gvariant(out: str) -> str:
    """The string inside gdbus output such as ('...',)."""
    import ast

    return str(ast.literal_eval(out)[0])


def list_windows() -> list[dict[str, Any]]:
    out = _call("ListWindows")
    try:
        return json.loads(_unquote_gvariant(out)) if out else []
    except (ValueError, SyntaxError):
        return []


def activate(window: int) -> bool:
    return _call("Activate", str(window)) == "(true,)"


def close(window: int) -> bool:
    return _call("Close", str(window)) == "(true,)"


def pointer_position() -> tuple[int, int] | None:
    if not available():
        return None
    nums = re.findall(r"-?\d+", _call("Pointer") or "")
    return (int(nums[0]), int(nums[1])) if len(nums) == 2 else None


def lend_clipboard(text: str, ms: int = 900) -> bool:
    """Put text on the clipboard for a moment; the extension then puts the user's own text back."""
    return available() and _call("LendClipboard", text, str(ms)) is not None


def accelerator(keys: list[str]) -> str:
    """['control', 'space'] -> '<Control>space'"""
    from .keys import to_x11_keysym_name

    mods = "".join(_KEYS[k] for k in keys if k in _KEYS)
    return mods + "".join(to_x11_keysym_name(k) for k in keys if k not in _KEYS)


class KeyGrabs:
    """Global shortcuts through the extension. A helper process holds the keys, so the extension gives them
    back when TuxDive ends for any reason."""

    def __init__(self, on_key: Callable[[str, bool], None], on_mouse: Callable[[int, int], None]):
        self._on_key = on_key  # (name, pressed)
        self._on_mouse = on_mouse  # where the pointer went, while watch_mouse(True)
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def start(self) -> bool:
        if not available(recheck=True):
            return False
        helper = Path(__file__).with_name("keys_helper.py")
        self._proc = subprocess.Popen(
            ["/usr/bin/python3", str(helper)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._read, args=(self._proc,), name="skydive-keys", daemon=True).start()
        return True

    def _read(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            name, *rest = line.split()
            try:
                if name == "mouse":
                    self._on_mouse(int(rest[0]), int(rest[1]))
                else:
                    self._on_key(name, rest[0] == "down")
            except Exception:
                pass

    def _send(self, line: str) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._proc.stdin is not None:
                try:
                    self._proc.stdin.write(line + "\n")
                except OSError:
                    pass

    def grab(self, name: str, keys: list[str]) -> None:
        self._send(f"grab {name} {accelerator(keys)}")

    def watch_mouse(self, on: bool) -> None:
        self._send("watch " + ("on" if on else "off"))

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None:
            proc.terminate()
