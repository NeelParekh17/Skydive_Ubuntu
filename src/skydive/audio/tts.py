"""Optional Ubuntu spoken replies (TTS): offline `spd-say` / `espeak-ng`, immediately interruptible."""

from __future__ import annotations

import shutil
import subprocess
import threading


class LocalSpeaker:
    """Non-blocking local Ubuntu speech synthesizer with instant stop on Esc or Push-to-Talk."""

    def __init__(self, enabled: bool = False):
        self.enabled = enabled
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        if not self.enabled or not text.strip():
            return
        self.stop()
        clean = " ".join(text.split())[:400]
        cmd: list[str] | None = None
        if shutil.which("spd-say"):
            cmd = ["spd-say", "--wait", clean]
        elif shutil.which("espeak-ng"):
            cmd = ["espeak-ng", clean]
        elif shutil.which("espeak"):
            cmd = ["espeak", clean]
        if not cmd:
            return
        with self._lock:
            try:
                self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                self._proc = None

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if shutil.which("spd-say"):
            try:
                subprocess.run(["spd-say", "--cancel"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1)
            except Exception:
                pass
