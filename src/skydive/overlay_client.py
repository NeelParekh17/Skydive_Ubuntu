"""Guide drawings for programs without a window of their own (`tuxdive mcp`, the command line).

The overlay needs a Qt main loop, so it runs as a small separate process that is started by the first
drawing and ends together with the program that started it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from importlib.util import find_spec

from .types import OverlayShape


class OverlayClient:
    """Callable like the GUI's overlay callback. `problem` says why nothing can be drawn, if so."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self.problem = "" if find_spec("PyQt5") or find_spec("PyQt6") else "drawing needs the GUI package (PyQt5)"

    def __call__(self, shape: OverlayShape) -> None:
        if shape.kind == "answer" or (shape.kind == "clear" and self._proc is None):
            return
        self._send({"op": "shape", "shape": asdict(shape)})

    def hide(self, hidden: bool) -> bool:
        """Keep the drawings out of a screenshot that is about to be taken. True if there were any."""
        return self._proc is not None and self._send({"op": "hide", "hidden": hidden}) == "ok"

    def _send(self, msg: dict) -> str:
        """The answer of the overlay process: "ok", "empty" (nothing is drawn), or "" if it failed."""
        if self.problem:
            return ""
        with self._lock:
            try:
                if self._proc is None or self._proc.poll() is not None:
                    self._proc = subprocess.Popen(
                        [sys.executable, "-m", "skydive.overlay_client"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                    )
                    if self._read() != "ready":
                        raise OSError("the overlay did not start")
                assert self._proc.stdin is not None
                self._proc.stdin.write(json.dumps(msg) + "\n")
                self._proc.stdin.flush()
                if (reply := self._read()) not in {"ok", "empty"}:
                    raise OSError("the overlay ended")
                return reply
            except OSError as exc:
                self.problem = f"cannot draw on the screen: {exc}"
                if self._proc is not None:
                    self._proc.kill()
                    self._proc.wait()
                    self._proc = None
                return ""

    def _read(self) -> str:
        assert self._proc is not None and self._proc.stdout is not None
        watchdog = threading.Timer(10.0, self._proc.kill)
        watchdog.start()
        try:
            return self._proc.stdout.readline().strip()
        finally:
            watchdog.cancel()

    def close(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is None or proc.stdin is None:
                return
            try:
                proc.stdin.close()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()


def _main() -> int:
    from .gui.app import choose_qt_platform

    choose_qt_platform()
    from .gui.overlay import CompanionOverlay
    from .gui.qt_compat import QtCore, QtWidgets, exec_app
    from .ubuntu.apps import focus_window_x11, list_running_windows

    Signal = getattr(QtCore, "pyqtSignal", None) or QtCore.Signal

    app = QtWidgets.QApplication(["skydive-ubuntu"])
    app.setDesktopFileName("skydive-ubuntu")  # otherwise Wayland calls this window "python3"
    app.setQuitOnLastWindowClosed(False)
    overlay = CompanionOverlay()

    class Bridge(QtCore.QObject):
        line = Signal(str)
        ended = Signal()

    def handle(line: str) -> None:
        msg = json.loads(line)
        drawn = True
        if msg["op"] == "hide":
            drawn = overlay.set_capture_hidden(bool(msg["hidden"]))
            app.processEvents()
        elif overlay.isVisible() or "wayland" not in app.platformName():
            overlay.add_shape(OverlayShape(**msg["shape"]))
        else:
            # Without XWayland, GNOME gives every new window the keyboard: hand it back
            front = next((w.xid for w in list_running_windows() if w.active), 0)
            overlay.add_shape(OverlayShape(**msg["shape"]))
            until = time.monotonic() + 1
            while front and time.monotonic() < until:
                app.processEvents()
                time.sleep(0.1)  # listing the windows starts a program each time
                if any(w.active and w.xid != front for w in list_running_windows()):
                    focus_window_x11(front)
                    break
        print("ok" if drawn else "empty", flush=True)

    bridge = Bridge()
    bridge.line.connect(handle)
    bridge.ended.connect(app.quit)

    def read() -> None:
        for line in sys.stdin:
            bridge.line.emit(line)
        bridge.ended.emit()

    threading.Thread(target=read, daemon=True).start()
    print("ready", flush=True)
    return exec_app(app)


if __name__ == "__main__":
    code = _main()
    sys.stdout.flush()
    os._exit(code)  # the reading thread may still hold stdin
