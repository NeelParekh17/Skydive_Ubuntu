"""A window opened by a click must come to the front, also when the clicked window closes first (Chrome's profiles).

  SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \
      tests/wayland/run.sh .venv/bin/python tests/wayland/check_opened_window.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time

from check_qt_hidpi import APPROVE, check, wait_for

from skydive.commands import parse_line
from skydive.types import Mode
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.atspi import AtspiBridge
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.executor import UbuntuExecutor

GTK = """
import sys, gi
gi.require_version('Gtk', '3.0')
gi.require_version('GdkX11', '3.0')
from gi.repository import Gtk, GLib, GdkX11
def window(title, w, h):
    win = Gtk.Window(title=title); win.set_default_size(w, h); return win
def used_at(win, ms):  # GNOME keeps a window behind if the one in front was used later
    win.realize(); win.get_window().set_user_time(ms)
"""
BEHIND = GTK + "win = window('Work Behind', 900, 600); win.maximize(); win.realize(); used_at(win, GdkX11.x11_get_server_time(win.get_window())); win.show_all(); Gtk.main()"
PICKER = GTK + """
win = window('Pick Profile', 400, 300)
b = Gtk.Button(label='Neel'); win.add(b)
def opened():
    new = window('Profile Window', 500, 400); used_at(new, 1); new.show_all()
def picked(_b):
    win.destroy(); GLib.timeout_add(600, opened)
b.connect('clicked', picked); win.show_all(); Gtk.main()
"""


def titles() -> list[tuple[str, bool]]:
    return [(w.title, w.active) for w in list_running_windows()]


def shown(title: str) -> bool:
    return bool(wait_for(lambda: any(t == title for t, _ in titles())))


async def main() -> int:
    env = {**os.environ, "GDK_BACKEND": "x11"}  # as Chrome
    procs = [subprocess.Popen(["/usr/bin/python3", "-c", BEHIND], env=env)]
    try:
        check("the window behind is there", shown("Work Behind"))
        procs.append(subprocess.Popen(["/usr/bin/python3", "-c", PICKER], env=env))
        check("the picker is there", shown("Pick Profile"))
        procs.append(subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction", "check box|_Remember", "push button|Share"]))
        capturer = ScreenCapturer()
        executor = UbuntuExecutor(capturer=capturer, atspi=AtspiBridge())
        executor.pin_window(next(w.xid for w in list_running_windows() if w.title == "Pick Profile"))
        executor.focus_work_window()
        time.sleep(1)
        frame = capturer.capture(force=True)
        win = next(w for w in list_running_windows() if w.title == "Pick Profile")
        x, y = frame.from_screen_coords(win.x + win.width // 2, win.y + win.height // 2)
        res = await executor.execute(parse_line(f"click {x} {y}", width=frame.width, height=frame.height), mode=Mode.DRIVE, frame=frame)
        check("the click was made", res.ok, res.summary or res.error)
        if "--without" in sys.argv:  # shows what GNOME does by itself
            time.sleep(2)
            print("    without raising:", titles())
            return 0
        raised = await asyncio.to_thread(executor.raise_opened_window, settle_s=0.4)
        check("the new window is in front", titles()[:1] == [("Profile Window", True)], (raised, titles()))
    finally:
        for p in procs:
            p.terminate()
    from check_qt_hidpi import failed

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
