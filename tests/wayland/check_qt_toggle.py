"""A Qt button that stays pressed (OBS: "Stop Recording") must really be clicked, not only change its look.

  SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \
      tests/wayland/run.sh .venv/bin/python tests/wayland/check_qt_toggle.py

Needs PyQt6 6.4.2, the Qt of Ubuntu 24.04 (later versions do report the click; they draw another title bar); QT6_PATH may name a folder that holds it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from check_qt_hidpi import APPROVE, check, wait_for

from skydive.commands import parse_line
from skydive.types import Mode
from skydive.ubuntu.agent_desktop import AgentDesktopBridge
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.atspi import AtspiBridge
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.executor import UbuntuExecutor

OUT = Path(os.environ["HOME"]) / "toggle_out.txt"

APP = """
import sys
try:
    from PyQt6 import QtWidgets  # as OBS: Qt 6
except ImportError:
    from PyQt5 import QtWidgets
app = QtWidgets.QApplication(['toggleapp'])
win = QtWidgets.QWidget(); win.setWindowTitle('Toggle Check'); win.resize(420, 220)
box = QtWidgets.QVBoxLayout(win)
for name in ('Start Streaming', 'Stop Recording'):
    b = QtWidgets.QPushButton(name); b.setCheckable(True); b.setChecked(True); b.setMinimumHeight(70)
    b.clicked.connect(lambda _on, n=name: open(sys.argv[1], 'a').write('clicked:' + n + chr(10)))
    b.toggled.connect(lambda _on, n=name: open(sys.argv[1], 'a').write('toggled:' + n + chr(10)))
    box.addWidget(b)
win.show()
app.exec_() if hasattr(app, 'exec_') else app.exec()
"""


async def main() -> int:
    OUT.write_text("")
    env = {**os.environ, "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1", "QT_QPA_PLATFORM": "wayland", "PYTHONPATH": os.environ.get("QT6_PATH", "")}
    app = subprocess.Popen([sys.executable, "-c", APP, str(OUT)], env=env)
    approve = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction", "check box|_Remember", "push button|Share"])
    try:
        check("the window is there", bool(wait_for(lambda: any("Toggle Check" in w.title for w in list_running_windows()))))
        time.sleep(1.5)
        capturer, atspi, bridge = ScreenCapturer(), AtspiBridge(), AgentDesktopBridge()
        executor = UbuntuExecutor(capturer=capturer, atspi=atspi, agent_desktop=bridge)
        frame = capturer.capture(force=True)
        for name, source in (("agent-desktop", bridge),):
            table = source.snapshot(pid=app.pid, **({"window_title": "Toggle Check"} if source is bridge else {}))
            el = next((e for e in table.elements.values() if e.display_name == "Stop Recording"), None)
            check(f"{name} lists the button", el is not None, el and (el.role, el.actions, el.x, el.y, el.width, el.height))
            if el is None:
                print("   ", [(e.role, e.display_name) for e in table.elements.values()], table.app_name if hasattr(table, "app_name") else "")
                continue
            for mode in (Mode.BACKGROUND, Mode.DRIVE):
                OUT.write_text("")
                cmd = parse_line(f"press #{el.id}", width=frame.width, height=frame.height, elements=table)
                res = await executor.execute(cmd, mode=mode, frame=frame, elements=table)
                time.sleep(0.7)
                got = OUT.read_text().split("\n")
                print(f"    {name} {mode.value}: ok={res.ok} {res.summary or res.error} -> {got}")
                if mode == Mode.DRIVE:
                    check(f"{name}: the app was told about the click", got.count("clicked:Stop Recording") == 1 and "clicked:Start Streaming" not in got)
    finally:
        approve.terminate()
        app.terminate()
    from check_qt_hidpi import failed

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
