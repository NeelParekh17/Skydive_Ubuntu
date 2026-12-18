"""Live GNOME Shell 46 Wayland verification for Qt overlays, self-exclusion, click-through,
target-anchored confirmation pill, PrivacyShield, and fractional HiDPI scaling (1.25x / 1.5x).

Run via:
  SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \
      tests/wayland/run.sh .venv/bin/python tests/wayland/check_qt_hidpi.py
"""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

from skydive.commands import parse_line
from skydive.gui.app import choose_qt_platform
from skydive.gui.overlay import CompanionOverlay, ConfirmationPillWindow
from skydive.gui.qt_compat import QtWidgets
from skydive.gui.sandbox import PracticeSandboxWindow
from skydive.safety.shield import PrivacyShield
from skydive.types import CompanionState, Mode, OverlayShape
from skydive.ubuntu import shell_ext
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.atspi import AtspiBridge
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.executor import UbuntuExecutor
from skydive.ubuntu.portal import shared_session
from skydive.ubuntu.windows import close_window

OUT = Path(os.environ["HOME"]) / "qt_out.txt"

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
                    if acts and acts.get_n_actions():
                        acts.do_action(0)
                time.sleep(0.4); return True
        time.sleep(0.25)
for want in sys.argv[1:]:
    press(*want.split('|'))
"""

GTK_BTN = """
import sys, gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk
title, out, color = sys.argv[1], sys.argv[2], sys.argv[3]
def start(app):
    win = Gtk.ApplicationWindow(application=app, title=title, default_width=380, default_height=220)
    css = Gtk.CssProvider()
    css.load_from_data(f'window {{ background: {color}; }} button {{ min-height: 80px; }}'.encode())
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    btn = Gtk.Button(label='Target Button')
    btn.connect('clicked', lambda _b: open(out, 'a').write('clicked:' + title + '\\n'))
    win.set_child(btn)
    win.present()
app = Gtk.Application(application_id='org.example.QtCheck' + str(abs(hash(title)) % 10000))
app.connect('activate', start)
app.run([])
"""

GTK_SHIFT = """
import signal, sys, gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GLib
title, out = sys.argv[1], sys.argv[2]
def start(app):
    win = Gtk.ApplicationWindow(application=app, title=title, default_width=520, default_height=320)
    css = Gtk.CssProvider()
    css.load_from_data(b'button.blue { background: #1a73e8; color: white; font-size: 24px; } button.red { background: #ff0000; color: yellow; font-size: 24px; }')
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    btn = Gtk.Button(label='Original Button')
    btn.add_css_class('blue')
    btn.connect('clicked', lambda _b: open(out, 'a').write('clicked:' + title + '\\n'))
    def flip():
        btn.set_label('SHIFTED POPUP!')
        btn.remove_css_class('blue')
        btn.add_css_class('red')
        open(out, 'a').write('shifted:' + title + '\\n')
        return False
    signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(flip))
    win.set_child(btn)
    win.present()
app = Gtk.Application(application_id='org.example.StaleShiftCheck')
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


def pump_qt(app: QtWidgets.QApplication, seconds: float = 0.25) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def count_orange_pixels(img: Image.Image, box: tuple[int, int, int, int]) -> int:
    crop = img.crop(box).convert("RGB")
    px = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
    return sum(1 for r, g, b in px if r > 200 and 70 < g < 180 and b < 90)


def set_mutter_scale(scale: float) -> tuple[bool, str]:
    """Apply fractional scaling (e.g. 1.25 or 1.5) via GNOME Mutter DisplayConfig D-Bus."""
    script = f"""
import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
proxy = Gio.DBusProxy.new_sync(
    bus, Gio.DBusProxyFlags.NONE, None,
    'org.gnome.Mutter.DisplayConfig',
    '/org/gnome/Mutter/DisplayConfig',
    'org.gnome.Mutter.DisplayConfig', None,
)
state = proxy.call_sync('GetCurrentState', None, Gio.DBusCallFlags.NONE, 5000, None)
serial, monitors, logical_monitors, props = state.unpack()
connector = monitors[0][0][0]
cur_mode = next((m for m in monitors[0][1] if m[6].get('is-current')), monitors[0][1][0])
mode_id = cur_mode[0]
supported = list(cur_mode[5])
target = min(supported, key=lambda s: abs(s - {scale}))
# logical_monitors format: a(iiduba(ssa{{sv}}))
lm = [(0, 0, float(target), 0, True, [(connector, mode_id, {{}})])]
proxy.call_sync(
    'ApplyMonitorsConfig',
    GLib.Variant('(uua(iiduba(ssa{{sv}}))a{{sv}})', (serial, 1, lm, {{}})),
    Gio.DBusCallFlags.NONE, 5000, None,
)
print(f'applied={{target:.3f}} supported={{[round(s,3) for s in supported]}} mode={{mode_id}}')
"""
    res = subprocess.run(["/usr/bin/python3", "-c", script], capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout).strip()[:220]
    return True, res.stdout.strip()


async def main() -> int:
    choose_qt_platform()  # as the app does; a session without a monitor has no usable XWayland
    print(f"QT_QPA_PLATFORM={os.environ.get('QT_QPA_PLATFORM')} DISPLAY={os.environ.get('DISPLAY')} WAYLAND={os.environ.get('WAYLAND_DISPLAY')}", flush=True)
    check("GNOME extension active", shell_ext.available(recheck=True))

    asker = subprocess.Popen(
        [
            "/usr/bin/python3", "-c", APPROVE,
            "toggle button|MetaVendor", "check box|Allow Remote Interaction",
            "check box|_Remember", "push button|Share",
        ]
    )
    cap = ScreenCapturer()
    cap.capture()
    asker.kill()  # its job is done, but its last accessibility call may never be answered

    qt_app = QtWidgets.QApplication(["skydive-wayland-check"])
    overlay = CompanionOverlay()

    def _hide_overlay(hidden: bool) -> bool:
        drawn = overlay.set_capture_hidden(hidden)
        qt_app.processEvents()
        return drawn  # the waiting is ScreenCapturer's job: a sleep here would hide it missing in the app

    cap.hide_own_windows = _hide_overlay

    # 1. Qt Overlay visibility + self-exclusion on GNOME Wayland
    overlay.set_companion_state(CompanionState.WORKING, "Testing Wayland Overlay")
    overlay.add_shape(OverlayShape(kind="box", x=220, y=180, w=260, h=120, label="Wayland Box", keep=True))
    overlay.add_shape(OverlayShape(kind="number", x=220, y=180, w=80, h=36, step_num=1, keep=True))
    pump_qt(qt_app, 0.45)

    raw_with_overlay = cap.grab()
    orange_raw = count_orange_pixels(raw_with_overlay, (200, 150, 500, 320))
    check("Qt overlay renders on GNOME Wayland", orange_raw > 200, f"orange_px={orange_raw}")

    clean_frame = cap.capture(force=True, clean=True)
    assert clean_frame is not None
    clean_img = Image.open(io.BytesIO(clean_frame.jpeg))
    orange_clean = count_orange_pixels(clean_img, (200, 150, 500, 320))
    check("Overlay self-exclusion removes ink from model frame", orange_clean < 25, f"orange_clean={orange_clean}")
    pump_qt(qt_app, 0.15)
    check("Overlay restored visible after clean capture", overlay.isVisible())

    # 2. Click-through verification with real GTK4 button underneath visible Qt overlay
    ex = UbuntuExecutor(capturer=cap, atspi=AtspiBridge())
    ex._press_combo_drive(["shift"])
    btn_proc = subprocess.Popen(["/usr/bin/python3", "-c", GTK_BTN, "ClickThrough", str(OUT), "#224466"])
    try:
        win = wait_for(lambda: next((w for w in list_running_windows() if w.title == "ClickThrough"), None))
        check("ClickThrough GTK4 window listed", win is not None, win or "")
        if win:
            ex.pin_window(win.xid)
            ex.focus_work_window()
            pump_qt(qt_app, 0.4)
            # Keep overlay visible on top while clicking through to button
            overlay.raise_()
            pump_qt(qt_app, 0.2)
            els = AtspiBridge().snapshot(pid=btn_proc.pid)
            btn = next((e for e in els.elements.values() if e.title == "Target Button"), None)
            check("ClickThrough button discovered via AT-SPI", btn is not None, btn and btn.center)
            if btn:
                frame = cap.capture(force=True, clean=True)
                fx, fy = frame.from_screen_coords(*btn.center)
                cmd = parse_line(f'click {fx} {fy} "Target Button"', width=frame.width, height=frame.height)
                res = await ex.execute(cmd, mode=Mode.DRIVE, frame=frame)
                time.sleep(0.4)
                got = OUT.read_text() if OUT.exists() else ""
                check("Click passed through Qt overlay to GTK4 button", res.ok and "clicked:ClickThrough" in got, repr(got))
            close_window(win)
    finally:
        btn_proc.terminate()
        OUT.unlink(missing_ok=True)

    # 3. Target-anchored ConfirmationPillWindow + preview crop + hover-to-pause
    frame = cap.capture(force=True, clean=True)
    preview = cap.preview_crop(frame, 320, 220)
    pill = ConfirmationPillWindow()
    got_ans: list[bool] = []
    pill.ask("click Delete", "deletes item", got_ans.append, timeout_s=15, anchor=(320, 220, 80, 32), preview=preview)
    pump_qt(qt_app, 0.25)
    check(
        "Confirm pill anchored on Wayland within screen",
        pill.isVisible() and not pill.lbl_preview.isHidden() and 0 <= pill.x() < 1280 and 0 <= pill.y() < 720,
        f"pos=({pill.x()},{pill.y()}) size=({pill.width()},{pill.height()})",
    )
    pill.answer(True)
    pump_qt(qt_app, 0.1)
    check("Confirm pill resolved Allow", got_ans == [True])

    # 4. PracticeSandboxWindow on Wayland
    emitted: list[OverlayShape] = []
    sb = PracticeSandboxWindow(on_emit_overlay=lambda s: (emitted.append(s), overlay.add_shape(s)))
    sb.show()
    pump_qt(qt_app, 0.3)
    sb.preview_guide_ink()
    pump_qt(qt_app, 0.2)
    check("PracticeSandboxWindow renders and emits Guide ink", sb.isVisible() and len(emitted) >= 4, f"shapes={len(emitted)}")
    sb.close()
    overlay.clear_shapes()
    overlay.hide()
    pump_qt(qt_app, 0.2)

    # 5. Live PrivacyShield blackout + input refusal on Wayland
    shield = PrivacyShield(enabled=True, extra="SecretVault")
    cap.shield = shield
    ex.shield = shield
    vault_proc = subprocess.Popen(["/usr/bin/python3", "-c", GTK_BTN, "SecretVault", str(OUT), "#00cc66"])
    try:
        vwin = wait_for(lambda: next((w for w in list_running_windows() if w.title == "SecretVault"), None))
        check("PrivacyShield test window listed", vwin is not None, vwin or "")
        if vwin:
            ex.pin_window(vwin.xid)
            ex.focus_work_window()
            time.sleep(0.5)
            sframe = cap.capture(force=True, clean=True)
            simg = Image.open(io.BytesIO(sframe.jpeg))
            cx, cy = sframe.from_screen_coords(vwin.x + vwin.width // 2, vwin.y + vwin.height // 2)
            r, g, b = simg.getpixel((cx, cy))
            check("PrivacyShield blacks out protected Wayland window", r < 8 and g < 8 and b < 8, f"center_rgb={(r,g,b)}")
            cmd_blocked = parse_line(f'click {cx} {cy} "Target Button"', width=sframe.width, height=sframe.height)
            res_b = await ex.execute(cmd_blocked, mode=Mode.DRIVE, frame=sframe)
            check("PrivacyShield blocks Drive click on protected window", not res_b.ok and "Privacy shield" in res_b.error, res_b.error)
            close_window(vwin)
    finally:
        vault_proc.terminate()
        cap.shield = None
        ex.shield = None

    # 5b. Live Pre-Click Stale-Patch Guard on shifting GTK4 window
    OUT.unlink(missing_ok=True)
    sproc = subprocess.Popen(["/usr/bin/python3", "-c", GTK_SHIFT, "StaleShift", str(OUT)])
    try:
        swin = wait_for(lambda: next((w for w in list_running_windows() if w.title == "StaleShift"), None))
        check("StaleShift GTK4 window listed", swin is not None, swin or "")
        if swin:
            ex.pin_window(swin.xid)
            ex.focus_work_window()
            time.sleep(0.5)
            before = cap.capture(force=True, clean=True)
            cx = swin.x + swin.width // 2
            cy = swin.y + swin.height // 2
            fx, fy = before.from_screen_coords(cx, cy)
            cur_img, rx, ry, rw, rh = cap._capture_raw()
            check("Static window: patch_changed is False", cap.patch_changed(before, cx, cy, cur_img, (rx, ry, rw, rh)) is False)
            sproc.send_signal(10)  # SIGUSR1 -> turns bright red
            shifted = wait_for(lambda: OUT.exists() and "shifted:StaleShift" in OUT.read_text(), 5.0)
            time.sleep(0.5)
            cur_img2, rx2, ry2, rw2, rh2 = cap._capture_raw()
            check(
                "Shifted window: patch_changed detects change",
                bool(shifted) and cap.patch_changed(before, cx, cy, cur_img2, (rx2, ry2, rw2, rh2)) is True,
            )
            cmd_stale = parse_line(f'click {fx} {fy} "Original Button"', width=before.width, height=before.height)
            res_stale = await ex.execute(cmd_stale, mode=Mode.DRIVE, frame=before)
            time.sleep(0.3)
            got_stale = OUT.read_text() if OUT.exists() else ""
            check(
                "Stale-patch guard blocks click on shifted Wayland window",
                (not res_stale.ok) and res_stale.stale_target and res_stale.needs_vision and ("clicked:StaleShift" not in got_stale),
                f"ok={res_stale.ok} stale={res_stale.stale_target} needs_vision={res_stale.needs_vision} err={res_stale.error!r} out={got_stale!r}",
            )
            close_window(swin)
    finally:
        sproc.terminate()
        OUT.unlink(missing_ok=True)

    # 6. Fractional HiDPI Scaling (125% = 1.25x and 150% = 1.5x)
    subprocess.run(
        ["gsettings", "set", "org.gnome.mutter", "experimental-features", "['scale-monitor-framebuffer']"],
        check=False,
    )
    time.sleep(0.5)
    for target_scale in (1.25, 1.5):
        ok_sc, detail_sc = set_mutter_scale(target_scale)
        check(f"Mutter fractional scale {target_scale}x applied", ok_sc, detail_sc)
        if not ok_sc:
            continue
        time.sleep(0.8)
        shared_session().close()
        time.sleep(0.4)
        sc_frame = cap.capture(force=True, clean=True)
        raw_img, sx, sy, sw, sh = shared_session().grab()
        check(
            f"Scale {target_scale}x capture logical vs buffer",
            sc_frame is not None and raw_img.width > 0 and sw > 0,
            f"raw={raw_img.size} logical=({sw},{sh}) frame=({sc_frame.width},{sc_frame.height})",
        )
        hproc = subprocess.Popen(["/usr/bin/python3", "-c", GTK_BTN, f"HiDPI-{target_scale}", str(OUT), "#335577"])
        try:
            hwin = wait_for(
                lambda ts=target_scale: next((w for w in list_running_windows() if w.title == f"HiDPI-{ts}"), None)
            )
            check(f"Scale {target_scale}x GTK4 window listed", hwin is not None, hwin or "")
            if hwin:
                ex.pin_window(hwin.xid)
                ex.focus_work_window()
                time.sleep(0.5)
                els = AtspiBridge().snapshot(pid=hproc.pid)
                btn = next((e for e in els.elements.values() if e.title == "Target Button"), None)
                sc_frame = cap.capture(force=True, clean=True)
                if btn:
                    fx, fy = sc_frame.from_screen_coords(*btn.center)
                    cmd = parse_line(f'click {fx} {fy} "Target Button"', width=sc_frame.width, height=sc_frame.height)
                    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=sc_frame)
                    time.sleep(0.4)
                    got = OUT.read_text() if OUT.exists() else ""
                    check(
                        f"Scale {target_scale}x click lands on GTK4 button",
                        res.ok and f"clicked:HiDPI-{target_scale}" in got,
                        f"btn={btn.center} frame_pt=({fx},{fy}) got={got!r} err={res.error}",
                    )
                else:
                    check(f"Scale {target_scale}x button found", False, "not in AT-SPI")
                close_window(hwin)
        finally:
            hproc.terminate()
            OUT.unlink(missing_ok=True)

    overlay.close()
    pill.close()
    shared_session().close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
