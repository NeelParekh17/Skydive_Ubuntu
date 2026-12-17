"""Unified Ubuntu desktop executor supporting Dry-run, Background, Drive, and Guide modes.

- Dry-run: Animates companion preview & returns exact planned OS events; injects ZERO input.
- Guide: Strictly refuses all acting commands; sends shapes/cards to the transparent overlay.
- Background: Uses AT-SPI2 accessibility actions (`press #N`, `type #N`, `focus #N`) without
  moving the user's physical mouse pointer.
- Drive: Real Ubuntu desktop control via X11 XTest (`python-xlib`) + `xdotool` Unicode fallback,
  with synthetic-input timestamping so the global input monitor distinguishes agent input from
  human takeover, plus guaranteed `release_all()` cleanup.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from typing import Callable

from ..commands import GUIDE_VERBS, MUTATING, NOTCH_UNIT, Command
from ..instant import is_browser
from ..types import ElementTable, ExecResult, Frame, Mode, OverlayShape
from .agent_desktop import AgentDesktopBridge
from .apps import RunningWindow, focus_window_x11, is_skydive_window, list_running_windows, open_target, work_window
from .atspi import AtspiBridge
from .capture import ScreenCapturer
from .keys import combo_to_xdotool, to_x11_keysym_name

BUTTON_MAP = {"left": 1, "middle": 2, "right": 3}


class _XTestBackend:
    """Fast native X11 XTest input injector via python-xlib."""

    def __init__(self) -> None:
        self._display = None
        self._xtest = None
        self._X = None
        self._XK = None
        self._available = False
        if os.environ.get("DISPLAY"):
            try:
                from Xlib import X, XK, display as xdisplay
                from Xlib.ext import xtest

                d = xdisplay.Display()
                if d.has_extension("XTEST"):
                    self._display = d
                    self._xtest = xtest
                    self._X = X
                    self._XK = XK
                    self._available = True
                else:
                    d.close()
            except Exception:
                pass

    @property
    def available(self) -> bool:
        return self._available

    def pointer_position(self) -> tuple[int, int]:
        if not self._available or self._display is None:
            return (640, 360)
        try:
            ptr = self._display.screen().root.query_pointer()
            return int(ptr.root_x), int(ptr.root_y)
        except Exception:
            return (640, 360)

    def move(self, x: int, y: int) -> None:
        assert self._display and self._xtest and self._X
        self._xtest.fake_input(self._display, self._X.MotionNotify, x=x, y=y)
        self._display.sync()

    def button_down(self, button: str = "left") -> None:
        assert self._display and self._xtest and self._X
        code = BUTTON_MAP.get(button, 1)
        self._xtest.fake_input(self._display, self._X.ButtonPress, detail=code)
        self._display.sync()

    def button_up(self, button: str = "left") -> None:
        assert self._display and self._xtest and self._X
        code = BUTTON_MAP.get(button, 1)
        self._xtest.fake_input(self._display, self._X.ButtonRelease, detail=code)
        self._display.sync()

    def scroll(self, dx: int, dy: int) -> None:
        assert self._display and self._xtest and self._X
        # X11 scroll buttons: 4=up, 5=down, 6=left, 7=right
        if dy != 0:
            btn = 5 if dy > 0 else 4
            steps = max(1, min(40, abs(dy) // NOTCH_UNIT))
            for _ in range(steps):
                self._xtest.fake_input(self._display, self._X.ButtonPress, detail=btn)
                self._xtest.fake_input(self._display, self._X.ButtonRelease, detail=btn)
                self._display.sync()
        if dx != 0:
            btn = 7 if dx > 0 else 6
            steps = max(1, min(12, abs(dx) // NOTCH_UNIT))
            for _ in range(steps):
                self._xtest.fake_input(self._display, self._X.ButtonPress, detail=btn)
                self._xtest.fake_input(self._display, self._X.ButtonRelease, detail=btn)
                self._display.sync()

    def _keycode(self, canonical_key: str) -> int | None:
        assert self._display and self._XK
        sym_name = to_x11_keysym_name(canonical_key)
        keysym = self._XK.string_to_keysym(sym_name)
        if not keysym:
            return None
        code = self._display.keysym_to_keycode(keysym)
        return int(code) if code else None

    def key_down(self, canonical_key: str) -> bool:
        assert self._display and self._xtest and self._X
        code = self._keycode(canonical_key)
        if not code:
            return False
        self._xtest.fake_input(self._display, self._X.KeyPress, detail=code)
        self._display.sync()
        return True

    def key_up(self, canonical_key: str) -> bool:
        assert self._display and self._xtest and self._X
        code = self._keycode(canonical_key)
        if not code:
            return False
        self._xtest.fake_input(self._display, self._X.KeyRelease, detail=code)
        self._display.sync()
        return True

    def close(self) -> None:
        if self._display is not None:
            try:
                self._display.close()
            except Exception:
                pass
            self._display = None
            self._available = False


class UbuntuExecutor:
    """Executes parsed commands cleanly across Dry-run, Background, Drive, and Guide modes."""

    def __init__(
        self,
        *,
        capturer: ScreenCapturer,
        atspi: AtspiBridge,
        agent_desktop: AgentDesktopBridge | None = None,
        fake: bool = False,
        on_overlay: Callable[[OverlayShape], None] | None = None,
        on_say: Callable[[str], None] | None = None,
        on_move_companion: Callable[[int, int, str], None] | None = None,
    ):
        self.capturer = capturer
        self.atspi = atspi
        self.agent_desktop = agent_desktop or AgentDesktopBridge(fake=fake)
        self.fake = fake
        self.on_overlay = on_overlay
        self.on_say = on_say
        self.on_move_companion = on_move_companion
        self._xtest = _XTestBackend() if not fake else None
        self.held_keys: set[str] = set()
        self.held_buttons: set[str] = set()
        self.last_synthetic_ts: float = 0.0
        self.last_synthetic_escape_ts: float = 0.0
        self.should_stop: Callable[[], bool] = lambda: False
        # Window the model looked at; the first input of a turn must land there (see pin_window)
        self._pinned_xid = 0
        self._acting = False
        self._acted_ts = 0.0
        self.last_scroll: tuple[float, int, int] | None = None

    def _mark_synthetic(self) -> None:
        self.last_synthetic_ts = time.monotonic()

    def pointer_position(self) -> tuple[int, int]:
        if self._xtest and self._xtest.available:
            return self._xtest.pointer_position()
        return (640, 360)

    def _emit_overlay(self, shape: OverlayShape) -> None:
        if self.on_overlay:
            try:
                self.on_overlay(shape)
            except Exception:
                pass

    def _move_companion(self, sx: int, sy: int, label: str = "") -> None:
        if self.on_move_companion:
            try:
                self.on_move_companion(sx, sy, label)
            except Exception:
                pass

    def release_all(self) -> None:
        """Guarantee no keyboard modifier or mouse button remains held after stop/error."""
        if self.fake or not (self._xtest and self._xtest.available):
            self.held_keys.clear()
            self.held_buttons.clear()
            return
        self._mark_synthetic()
        for btn in list(self.held_buttons):
            try:
                self._xtest.button_up(btn)
            except Exception:
                pass
        self.held_buttons.clear()
        for key in list(self.held_keys):
            try:
                self._xtest.key_up(key)
            except Exception:
                pass
        self.held_keys.clear()

    def _copy_image_to_clipboard(self, frame: Frame, x: int, y: int, w: int, h: int) -> tuple[bool, str]:
        crop = self.capturer.crop_region(frame, x, y, w, h)
        if self.fake:
            return True, f"simulated clipboard copy ({crop.width}x{crop.height})"
        if shutil.which("xclip") and os.environ.get("DISPLAY"):
            res = subprocess.run(
                ["xclip", "-selection", "clipboard", "-t", "image/jpeg", "-i"],
                input=crop.jpeg,
                capture_output=True,
                timeout=3,
            )
            return res.returncode == 0, "copied region to X11 clipboard"
        if shutil.which("wl-copy") and os.environ.get("WAYLAND_DISPLAY"):
            res = subprocess.run(
                ["wl-copy", "--type", "image/jpeg"],
                input=crop.jpeg,
                capture_output=True,
                timeout=3,
            )
            return res.returncode == 0, "copied region to Wayland clipboard"
        return False, "install xclip (X11) or wl-copy (Wayland) for image copy"

    def screen_size(self) -> tuple[int, int]:
        if self._xtest and self._xtest.available and self._xtest._display is not None:
            scr = self._xtest._display.screen()
            return int(scr.width_in_pixels), int(scr.height_in_pixels)
        return (1280, 720)

    @property
    def acting(self) -> bool:
        """True while real input is being sent (or was, a moment ago)."""
        return self._acting or time.monotonic() - self._acted_ts < 0.4

    def pin_window(self, xid: int) -> None:
        self._pinned_xid = xid

    def focus_work_window(self) -> bool:
        """Make sure real input reaches the app the model looked at, never Skydive's own window."""
        if self.fake or not os.environ.get("DISPLAY"):
            return True
        pinned, self._pinned_xid = self._pinned_xid, 0
        if pinned:
            wins = list_running_windows()
            if not any(w.xid == pinned for w in wins):
                return False
            return any(w.active and w.xid == pinned for w in wins) or focus_window_x11(pinned)
        active = next((w for w in list_running_windows() if w.active), None)
        if active is not None and not is_skydive_window(active):
            return True
        win = work_window()
        return win is not None and focus_window_x11(win.xid)

    def _browser_window(self, browser: str) -> RunningWindow | None:
        if browser.strip():
            return work_window(browser)
        return next((w for w in list_running_windows() if is_browser(w.app_name)), None)

    def _open_in_same_tab(self, url: str, browser: str) -> tuple[bool, str] | None:
        """Load `url` in the browser's current tab via its address bar; None if no browser is open."""
        win = self._browser_window(browser)
        if win is None or not shutil.which("xdotool"):
            return None
        focus_window_x11(win.xid)
        if not any(w.active and w.xid == win.xid for w in list_running_windows()):
            return False, f"could not focus {win.app_name}"
        ok, msg = self._press_combo_drive(["control", "l"])
        if not ok:
            return False, msg
        time.sleep(0.15)
        ok, msg = self._type_text_drive(url, delay_ms=4)
        if not ok:
            return False, msg
        ok, msg = self._press_combo_drive(["return"])
        return (True, f"opened {url} in the same {win.app_name} tab") if ok else (False, msg)

    def _type_and_check(self, text: str) -> tuple[bool, str]:
        """Type a few characters, make sure they show up, then type the rest."""
        probe = text[:12]
        if len(probe) < 4:
            return self._type_text_drive(text)
        try:
            idle_a = self.capturer.grab()
            time.sleep(0.12)
            idle_b = self.capturer.grab()
        except Exception:
            return self._type_text_drive(text)
        ok, msg = self._type_text_drive(probe)
        if not ok:
            return ok, msg
        for _ in range(4):
            time.sleep(0.1)
            if self.capturer.text_appeared(idle_a, idle_b, self.capturer.grab()):
                ok, msg = self._type_text_drive(text[len(probe) :])
                return ok, f"typed {len(text)} chars" if ok else msg
        return False, (
            "typed text did not appear: no text field has focus, the click probably missed it. "
            "Click exactly on the field's placeholder or existing text, then type again"
        )

    def _type_text_drive(self, text: str, *, delay_ms: int = 12) -> tuple[bool, str]:
        self._mark_synthetic()
        if shutil.which("xdotool") and os.environ.get("DISPLAY"):
            # Short chunks keep the synthetic-input timestamp fresh (so our own typing is not
            # mistaken for the user taking over) and let Stop / Esc x2 interrupt long text.
            for i in range(0, len(text), 12):
                if self.should_stop():
                    return False, "stopped while typing"
                self._mark_synthetic()
                res = subprocess.run(
                    ["xdotool", "type", "--delay", str(delay_ms), "--clearmodifiers", "--", text[i : i + 12]],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self._mark_synthetic()
                if res.returncode != 0:
                    return False, res.stderr.strip() or "xdotool type failed"
            return True, f"typed {len(text)} chars via xdotool"
        if shutil.which("wtype") and os.environ.get("WAYLAND_DISPLAY"):
            res = subprocess.run(["wtype", "--", text], capture_output=True, text=True, timeout=15)
            return res.returncode == 0, "typed via wtype"
        return False, "no typing backend available (install xdotool on X11 or wtype on Wayland)"

    def _press_combo_drive(self, keys: list[str]) -> tuple[bool, str]:
        self._mark_synthetic()
        if "escape" in keys:
            self.last_synthetic_escape_ts = time.monotonic()
        if self._xtest and self._xtest.available:
            pressed: list[str] = []
            ok_all = True
            for k in keys:
                if self._xtest.key_down(k):
                    pressed.append(k)
                else:
                    ok_all = False
                    break
            for k in reversed(pressed):
                self._xtest.key_up(k)
            if ok_all:
                return True, f"pressed {'+'.join(keys)} via XTest"
        if shutil.which("xdotool") and os.environ.get("DISPLAY"):
            res = subprocess.run(
                ["xdotool", "key", "--clearmodifiers", combo_to_xdotool(keys)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return res.returncode == 0, f"pressed {'+'.join(keys)} via xdotool"
        return False, "no key injection backend available"

    async def execute(
        self,
        cmd: Command,
        *,
        mode: Mode,
        frame: Frame,
        elements: ElementTable | None = None,
    ) -> ExecResult:
        if cmd.verb not in MUTATING or mode not in (Mode.DRIVE, Mode.BACKGROUND):
            return await self._execute(cmd, mode=mode, frame=frame, elements=elements)
        self._acting = True
        try:
            return await self._execute(cmd, mode=mode, frame=frame, elements=elements)
        finally:
            self._acting = False
            self._acted_ts = time.monotonic()

    async def _execute(
        self,
        cmd: Command,
        *,
        mode: Mode,
        frame: Frame,
        elements: ElementTable | None = None,
    ) -> ExecResult:
        t0 = time.perf_counter()
        v = cmd.verb
        a = cmd.args

        # Double-enforced Guide mode refusal (defense in depth alongside SafetyGate)
        if mode == Mode.GUIDE and v not in GUIDE_VERBS:
            return ExecResult(False, error=f"Guide mode refuses '{v}'", duration_ms=0.0)

        # ---- Communication, memory, timing & Guide overlay shapes (work in all modes) ----
        if v == "wait":
            await asyncio.sleep(a["ms"] / 1000.0)
            return ExecResult(True, summary=f"waited {a['ms']}ms", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "say":
            msg = str(a.get("text") or "")
            if self.on_say:
                try:
                    self.on_say(msg)
                except Exception:
                    pass
            return ExecResult(True, summary=msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "answer":
            msg = str(a.get("text") or "")
            self._emit_overlay(OverlayShape(kind="answer", label=msg, keep=True))
            return ExecResult(True, summary=msg[:120], duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "note":
            return ExecResult(True, summary=f"noted: {a.get('text', '')}", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "done":
            return ExecResult(True, summary=str(a.get("text") or "Done"), duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "task":
            return ExecResult(True, summary=cmd.raw, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "clear":
            self._emit_overlay(OverlayShape(kind="clear"))
            return ExecResult(True, summary="cleared overlay", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "inspect":
            crop = self.capturer.crop_region(frame, a["x"], a["y"], a["w"], a["h"])
            return ExecResult(
                True,
                summary=f"zoomed {a['w']}x{a['h']} at ({a['x']},{a['y']})",
                inspect_frame=crop,
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v == "point_at":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._move_companion(sx, sy, a.get("label", ""))
            self._emit_overlay(OverlayShape(kind="point", x=sx, y=sy, label=a.get("label", "")))
            return ExecResult(True, summary=f"pointed at ({sx},{sy})", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "el_point":
            el = cmd.element()
            assert el is not None
            cx, cy = el.center
            self._move_companion(cx, cy, a.get("label", el.display_name))
            self._emit_overlay(
                OverlayShape(kind="box", x=el.x, y=el.y, w=el.width, h=el.height, label=a.get("label", ""))
            )
            return ExecResult(True, summary=f"pointed at #{el.id}", duration_ms=(time.perf_counter() - t0) * 1000)

        if v in {"box", "highlight"}:
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            sx2, sy2 = frame.to_screen_coords(a["x"] + a["w"], a["y"] + a["h"])
            self._emit_overlay(
                OverlayShape(kind=v, x=sx, y=sy, w=max(4, sx2 - sx), h=max(4, sy2 - sy), label=a.get("label", ""))
            )
            return ExecResult(True, summary=f"drew {v}", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "circle":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            scale = frame.screen_width / max(1, frame.width)
            self._emit_overlay(
                OverlayShape(kind="circle", x=sx, y=sy, radius=max(8, round(a["r"] * scale)), label=a.get("label", ""))
            )
            return ExecResult(True, summary="drew circle", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "arrow":
            sx1, sy1 = frame.to_screen_coords(a["x1"], a["y1"])
            sx2, sy2 = frame.to_screen_coords(a["x2"], a["y2"])
            self._emit_overlay(OverlayShape(kind="arrow", x=sx1, y=sy1, x2=sx2, y2=sy2, label=a.get("label", "")))
            return ExecResult(True, summary="drew arrow", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "step":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._emit_overlay(OverlayShape(kind="step", x=sx, y=sy, step_num=a["k"], label=a.get("label", "")))
            return ExecResult(True, summary=f"drew step {a['k']}", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "label":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._emit_overlay(OverlayShape(kind="label", x=sx, y=sy, label=a["text"]))
            return ExecResult(True, summary="drew label", duration_ms=(time.perf_counter() - t0) * 1000)

        # ---- Dry-run mode: visualize target, log OS event, inject NOTHING ----
        if mode == Mode.DRY_RUN:
            if "x" in a and "y" in a:
                sx, sy = frame.to_screen_coords(a["x"], a["y"])
                self._move_companion(sx, sy, f"dry-run: {v}")
                self._emit_overlay(OverlayShape(kind="circle", x=sx, y=sy, radius=20, label=f"would {v}"))
            elif (el := cmd.element()) is not None:
                cx, cy = el.center
                self._move_companion(cx, cy, f"dry-run: {cmd.raw}")
                self._emit_overlay(
                    OverlayShape(kind="box", x=el.x, y=el.y, w=el.width, h=el.height, label=f"would {cmd.raw}")
                )
            return ExecResult(
                True,
                summary=f"[dry-run] would run: {cmd.describe()}",
                events=[f"DRY_RUN {cmd.raw}"],
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        # ---- App / Link / Folder open ----
        if v == "open":
            browser = str(a.get("browser") or "")
            self._pinned_xid = 0  # opening something moves to another window on purpose
            same = self._open_in_same_tab(a["text"], browser) if a.get("same_tab") and not self.fake else None
            if same is not None:
                ok, msg = same
            else:
                ok, msg = open_target(
                    a["text"],
                    browser=browser,
                    dry_run=self.fake,
                    focus_existing=(mode == Mode.DRIVE),
                )
                # GNOME may leave an already running browser behind other windows
                if ok and mode == Mode.DRIVE and not self.fake and a["text"].lower().startswith("http"):
                    if (win := self._browser_window(browser)) is not None:
                        focus_window_x11(win.xid)
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "copy":
            ok, msg = self._copy_image_to_clipboard(frame, a["x"], a["y"], a["w"], a["h"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        # ---- Accessibility element commands (#N): agent-desktop or native AT-SPI2 ----
        if v in {"el_press", "el_type", "el_focus"}:
            el = cmd.element()
            assert el is not None
            if el.width > 0 and el.height > 0:
                self._move_companion(*el.center, cmd.raw)
            act_map = {"el_press": "press", "el_type": "type", "el_focus": "focus"}
            if el.ref_id and self.agent_desktop.available:
                ok, err, stale = self.agent_desktop.perform(el, act_map[v], text=str(a.get("text") or ""))
                backend_lbl = "agent-desktop"
            else:
                ok, err, stale = self.atspi.perform(el, act_map[v], text=str(a.get("text") or ""))
                backend_lbl = "AT-SPI2"
            if ok:
                return ExecResult(
                    True,
                    summary=f"{backend_lbl} {act_map[v]} #{el.id} ({el.describe()})",
                    events=[f"{backend_lbl} {act_map[v]} #{el.id}"],
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if mode == Mode.BACKGROUND or stale:
                return ExecResult(
                    False,
                    error=err or "AT-SPI2 action failed",
                    stale_target=stale,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            # In Drive mode, fall back gracefully to pointer click + type on element center
            cx, cy = el.center
            if self._xtest and self._xtest.available:
                self._mark_synthetic()
                self._xtest.move(cx, cy)
                self._xtest.button_down("left")
                self._xtest.button_up("left")
                if v == "el_type":
                    ok_t, msg_t = self._type_text_drive(str(a.get("text") or ""))
                    return ExecResult(ok_t, summary=msg_t, error="" if ok_t else msg_t)
                return ExecResult(True, summary=f"clicked #{el.id} center ({cx},{cy})")
            return ExecResult(False, error=err)

        # ---- Background mode guard for raw coordinate clicks ----
        if mode == Mode.BACKGROUND:
            # Try resolving coordinate click onto an AT-SPI2 element so pointer never moves!
            if v in {"click", "double"} and elements is not None:
                sx, sy = frame.to_screen_coords(a["x"], a["y"])
                hit = elements.hit_test(sx, sy)
                if hit is not None:
                    self._move_companion(sx, sy, f"AT-SPI #{hit.id}")
                    ok, err, stale = self.atspi.perform(hit, "press")
                    if ok:
                        return ExecResult(
                            True,
                            summary=f"AT-SPI2 pressed #{hit.id} at ({sx},{sy}) in background",
                            duration_ms=(time.perf_counter() - t0) * 1000,
                        )
            return ExecResult(
                False,
                error=(
                    f"Background mode cannot inject global '{v}' without moving your pointer. "
                    "Use element commands (#N) or switch to Drive mode."
                ),
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        # ---- Drive mode: real desktop input injection ----
        if self.fake:
            return ExecResult(
                True,
                summary=f"[fake-drive] {cmd.raw}",
                events=[f"FAKE_DRIVE {cmd.raw}"],
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v != "release" and not self.focus_work_window():
            return ExecResult(False, error="the app window is gone or could not be focused")

        if v == "type":
            ok, msg = await asyncio.to_thread(self._type_and_check, a["text"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "press":
            ok, msg = self._press_combo_drive(a["keys"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if not (self._xtest and self._xtest.available):
            return ExecResult(
                False,
                error="X11 XTest unavailable (on Wayland, switch to Ubuntu on Xorg or use AT-SPI Background mode).",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        self._mark_synthetic()
        if v == "move":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._move_companion(sx, sy, "")
            self._xtest.move(sx, sy)
            return ExecResult(True, summary=f"moved to ({sx},{sy})", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "click":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            btn = a.get("button", "left")
            cnt = int(a.get("count", 1))
            self._move_companion(sx, sy, f"click {btn}")
            self._xtest.move(sx, sy)
            for _ in range(cnt):
                self._xtest.button_down(btn)
                self._xtest.button_up(btn)
                if cnt > 1:
                    await asyncio.sleep(0.05)
            return ExecResult(
                True,
                summary=f"clicked {btn} x{cnt} at ({sx},{sy})",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v == "double":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._move_companion(sx, sy, "double click")
            self._xtest.move(sx, sy)
            for _ in range(2):
                self._xtest.button_down("left")
                self._xtest.button_up("left")
                await asyncio.sleep(0.05)
            return ExecResult(True, summary=f"double-clicked ({sx},{sy})", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "drag":
            sx1, sy1 = frame.to_screen_coords(a["x1"], a["y1"])
            sx2, sy2 = frame.to_screen_coords(a["x2"], a["y2"])
            self._move_companion(sx1, sy1, "drag")
            self._xtest.move(sx1, sy1)
            self._xtest.button_down("left")
            self.held_buttons.add("left")
            steps = 12
            for i in range(1, steps + 1):
                ix = round(sx1 + (sx2 - sx1) * (i / steps))
                iy = round(sy1 + (sy2 - sy1) * (i / steps))
                self._mark_synthetic()
                self._xtest.move(ix, iy)
                await asyncio.sleep(0.012)
            self._xtest.button_up("left")
            self.held_buttons.discard("left")
            self._move_companion(sx2, sy2, "")
            return ExecResult(
                True,
                summary=f"dragged ({sx1},{sy1}) -> ({sx2},{sy2})",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v == "scroll":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            self._move_companion(sx, sy, "scroll")
            self._xtest.move(sx, sy)
            self._xtest.scroll(a["dx"], a["dy"])
            self.last_scroll = (time.time(), int(a["dx"]), int(a["dy"]))
            return ExecResult(
                True,
                summary=f"scrolled ({a['dx']},{a['dy']}) at ({sx},{sy})",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v == "hold":
            if a.get("key") == "mouse":
                btn = a.get("button", "left")
                self._xtest.button_down(btn)
                self.held_buttons.add(btn)
                return ExecResult(True, summary=f"holding mouse {btn}")
            k = a["key"]
            ok = self._xtest.key_down(k)
            if ok:
                self.held_keys.add(k)
            return ExecResult(ok, summary=f"holding {k}", error="" if ok else f"unknown key {k}")

        if v == "release":
            if a.get("key") == "all":
                self.release_all()
                return ExecResult(True, summary="released all held keys and buttons")
            if a.get("key") == "mouse":
                btn = a.get("button", "left")
                self._xtest.button_up(btn)
                self.held_buttons.discard(btn)
                return ExecResult(True, summary=f"released mouse {btn}")
            k = a["key"]
            self._xtest.key_up(k)
            self.held_keys.discard(k)
            return ExecResult(True, summary=f"released {k}")

        return ExecResult(False, error=f"unhandled command verb {v!r}")
