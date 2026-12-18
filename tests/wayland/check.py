"""End-to-end check of screen, input, windows, shortcuts and element positions on GNOME Wayland.

Run through run.sh, which starts a separate GNOME session without a monitor:
    SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/check.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from skydive.commands import parse_line
from skydive.safety.killswitch import KillSwitch
from skydive.types import Mode
from skydive.ubuntu import shell_ext
from skydive.ubuntu.agent_desktop import AgentDesktopBridge
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.atspi import AtspiBridge
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.env import is_wayland
from skydive.ubuntu.executor import UbuntuExecutor
from skydive.ubuntu.hotkeys import GlobalInputMonitor
from skydive.ubuntu.portal import shared_session
from skydive.ubuntu.windows import close_window

OUT = Path(os.environ["HOME"]) / "out.txt"

# Answers GNOME's screen sharing question the way a user would, through the accessibility tree
APPROVE = """
import gi, sys, time
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi
def find(n, role, name):
    if n is None: return None
    if n.get_role_name() == role and name in (n.get_name() or ''): return n
    for i in range(n.get_child_count()):
        if hit := find(n.get_child_at_index(i), role, name): return hit
def press(role, name):
    for _ in range(60):
        d = Atspi.get_desktop(0)
        for i in range(d.get_child_count()):
            a = d.get_child_at_index(i)
            if a and 'portal-gnome' in (a.get_name() or '') and (n := find(a, role, name)):
                states = n.get_state_set()
                on = states.contains(Atspi.StateType.CHECKED) or states.contains(Atspi.StateType.PRESSED)
                if role == 'push button' or not on:
                    acts = n.get_action_iface()
                    if acts is None or not acts.get_n_actions():
                        print('cannot press', name); return False
                    acts.do_action(0)
                time.sleep(0.4); return True
        time.sleep(0.25)
for want in sys.argv[1:]:
    press(*want.split('|'))
"""

WINDOW = """
import sys, gi
gi.require_version('Gtk', sys.argv[1])
from gi.repository import Gtk
out = sys.argv[2]
def note(text):
    with open(out, 'a') as f: f.write(text + '\\n')
def build(win):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
    entry, button = Gtk.Entry(), Gtk.Button(label='Save it')
    entry.connect('activate', lambda e: note('entry:' + e.get_text()))
    button.connect('clicked', lambda b: note('clicked'))
    for w in (entry, button):
        (box.append if sys.argv[1] == '4.0' else box.add)(w)
    (win.set_child if sys.argv[1] == '4.0' else win.add)(box)
def start(app):
    win = Gtk.ApplicationWindow(application=app, title='Check ' + sys.argv[1], default_width=420, default_height=260)
    build(win)
    win.present() if sys.argv[1] == '4.0' else win.show_all()
app = Gtk.Application(application_id='org.example.Check' + sys.argv[1][0])
app.connect('activate', start)
app.run([])
"""

failed = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global failed
    failed += not ok
    print(f"  [{'OK' if ok else 'FAIL'}] {name} {detail if detail != '' else ''}", flush=True)


def wait_for(cond, timeout_s: float = 8.0):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if got := cond():
            return got
        time.sleep(0.1)
    return None


async def drive(ex: UbuntuExecutor, line: str, frame, elements=None):
    cmd = parse_line(line, width=frame.width, height=frame.height, elements=elements)
    return await ex.execute(cmd, mode=Mode.DRIVE, frame=frame, elements=elements)


async def use_window(ex: UbuntuExecutor, cap: ScreenCapturer, gtk: str) -> None:
    title = f"Check {gtk}"
    proc = subprocess.Popen(["/usr/bin/python3", "-c", WINDOW, gtk, str(OUT)])
    try:
        win = wait_for(lambda: next((w for w in list_running_windows() if w.title == title), None))
        check(f"GTK {gtk}: window listed", win is not None, win or "")
        if win is None:
            return
        ex.pin_window(win.xid)
        ex.focus_work_window()
        time.sleep(0.8)
        els = AtspiBridge().snapshot(pid=proc.pid)
        button = next((e for e in els.elements.values() if e.title == "Save it"), None)
        entry = next((e for e in els.elements.values() if e.role in ("text", "entry")), None)
        # The button is as wide as the window, so their centers must agree. GTK 4 reports every control shifted by its
        # own padding (17 px for this button), which always keeps the center inside the control
        off = button.center[0] - (win.x + win.width // 2) if button else 999
        right = abs(off) <= (5 if gtk == "3.0" else 18)
        check(f"GTK {gtk}: button position", right, button and (button.center, (win.x, win.y)))
        bridge = AgentDesktopBridge()
        if bridge.available:
            found = [e.center for e in bridge.snapshot(pid=proc.pid).elements.values() if e.title == "Save it"]
            near = button and found and all(abs(a - b) <= 2 for a, b in zip(found[0], button.center, strict=True))
            # GTK 4 gives this tool no positions at all; its actions work without them
            check(f"GTK {gtk}: agent-desktop position", bool(near) or (gtk == "4.0" and found == [(0, 0)]), found)
        if not button or not entry:
            return
        frame = cap.capture()
        for el, line in ((entry, "click {} {}"), (button, "click {} {}")):
            x, y = frame.from_screen_coords(*el.center)
            res = await drive(ex, line.format(x, y) + ' "it"', frame)
            check(f"GTK {gtk}: click", res.ok, res.summary or res.error)
            if el is entry:
                res = await drive(ex, 'type "héllo Wörld ₹5"', frame)
                check(f"GTK {gtk}: type", res.ok, res.summary or res.error)
                await drive(ex, "press return", frame)
        time.sleep(0.5)
        got = OUT.read_text() if OUT.exists() else ""
        check(f"GTK {gtk}: text arrived", "entry:héllo Wörld ₹5" in got, repr(got))
        check(f"GTK {gtk}: button clicked", "clicked" in got)
        OUT.unlink(missing_ok=True)
        ok, msg = close_window(win)
        check(f"GTK {gtk}: close window", ok, msg)
    finally:
        proc.terminate()


async def main() -> int:
    check("session is Wayland", is_wayland())
    check("extension answers", shell_ext.available(recheck=True))
    asker = subprocess.Popen(
        ["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
         "check box|_Remember", "push button|Share"]
    )  # fmt: skip
    cap = ScreenCapturer()
    cap.capture()
    asker.kill()  # its job is done, but its last accessibility call may never be answered
    img = cap.grab()
    check("screen capture", img.size == (1280, 720) and len(img.resize((64, 36)).getcolors(4096) or []) > 1, img.size)
    token = Path(os.environ["XDG_CONFIG_HOME"]) / "skydive/portal-token"
    check("restore token is private", token.exists() and token.stat().st_mode & 0o777 == 0o600)

    ex = UbuntuExecutor(capturer=cap, atspi=AtspiBridge())
    ex._press_combo_drive(["shift"])  # this session has no real keyboard, so apps first have to notice one appear
    ex._xtest.move(300, 200)
    time.sleep(0.2)
    check("pointer moved", ex.pointer_position() == (300, 200), ex.pointer_position())
    for gtk in ("3.0", "4.0"):
        await use_window(ex, cap, gtk)

    pressed, released, mouse = threading.Event(), threading.Event(), threading.Event()
    kill = KillSwitch()
    mon = GlobalInputMonitor(
        killswitch=kill, on_ptt_press=pressed.set, on_ptt_release=released.set, on_user_mouse=lambda _c: mouse.set()
    )
    check("shortcuts start", mon.start())
    time.sleep(0.8)
    ex._press_combo_drive(["control", "space"])
    check("talk shortcut pressed and released", pressed.wait(2) and released.wait(2))
    mon.watch_takeover = True
    time.sleep(0.4)
    for x in (400, 500, 600):
        ex._xtest.move(x, 300)
        time.sleep(0.15)
    check("mouse use is noticed", mouse.wait(2))
    ex._press_combo_drive(["control", "shift", "escape"])
    time.sleep(0.5)
    check("stop shortcut", kill.stopped)
    mon.stop()

    shared_session().close()
    time.sleep(0.5)
    t0 = time.monotonic()
    again = cap.capture()
    check("second start does not ask again", again is not None and time.monotonic() - t0 < 8, f"{time.monotonic() - t0:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
