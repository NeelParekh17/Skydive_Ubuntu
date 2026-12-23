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
from typing import Any, Callable

from PIL import Image

from .. import coding
from ..commands import GUIDE_VERBS, NOTCH_UNIT, Command
from ..instant import is_browser
from ..safety.shield import PrivacyShield
from ..safety.user_mouse import UserMouse
from ..types import ElementTable, ExecResult, Frame, Mode, OverlayShape, UIElement
from . import shell_ext
from .agent_desktop import TOGGLE_ROLES, AgentDesktopBridge
from .apps import (
    RunningWindow,
    focus_window_x11,
    is_skydive_window,
    list_override_popups,
    list_running_windows,
    open_target,
    work_window,
)
from .atspi import AtspiBridge, window_origin_wayland
from .capture import ScreenCapturer, small_picture
from .cdp import CdpBridge
from .downloads import new_downloads
from .env import has_desktop, is_wayland
from .github import UploadError, execute_upload, find_folder, plan_upload
from .keys import combo_to_xdotool, to_x11_keysym_name
from .portal import PortalInput, PortalUnavailable
from .shell import ASKPASS_TITLE, is_terminal, needs_admin, run_shell
from .fields import Field, FieldReader, missing_end
from .windows import close_window, describe_window, find_one, is_app

LOST_FOCUS = (
    "another window took the keyboard for a moment while typing, so some of the text may be missing. "
    "Look at the field. If the text is not complete, select everything in it and type the whole text again"
)
TYPED_LOOKS_S = (0.03,) * 20 + (0.4, 0.5, 0.7, 0.9)  # pauses between looks for typed text, see _type_and_check
# Real mouse or keyboard input in Drive mode: waits while the user is using the mouse
INPUT_VERBS = frozenset({"move", "click", "double", "drag", "scroll", "type", "press", "hold"})
# Actions that can make an app open another window
_OPENING_VERBS = (INPUT_VERBS - {"move", "scroll"}) | {"el_press", "el_type", "el_double", "el_select"}
LOOK_AGAIN = "the user clicked or scrolled meanwhile, so the screen may have changed: look at it again, then continue"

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
        cdp: CdpBridge | None = None,
        shield: PrivacyShield | None = None,
        fake: bool = False,
        on_overlay: Callable[[OverlayShape], None] | None = None,
        on_say: Callable[[str], None] | None = None,
        on_move_companion: Callable[[int, int, str], None] | None = None,
    ):
        self.capturer = capturer
        self.atspi = atspi
        self.agent_desktop = agent_desktop or AgentDesktopBridge(fake=fake)
        self.cdp = cdp
        self.shield = shield
        self.fake = fake
        self.on_overlay = on_overlay
        self.on_say = on_say
        self.on_move_companion = on_move_companion
        self.clear_target: Callable[[int, int], bool] | None = None
        self.action_changed: Callable[[], bool] = lambda: False
        self._xtest: _XTestBackend | PortalInput | None = None
        if not fake:
            self._xtest = PortalInput() if is_wayland() else _XTestBackend()
        self.held_keys: set[str] = set()
        self.held_buttons: set[str] = set()
        self.last_synthetic_ts: float = 0.0
        self.last_synthetic_escape_ts: float = 0.0
        self.last_synthetic_pointer_ts: float = 0.0
        self.user_mouse = UserMouse()
        self.on_wait_for_mouse: Callable[[bool], None] | None = None
        self.waited_for_mouse_s = 0.0
        self.admin_running = False  # the user may be typing the password, which is not taking over
        self.should_stop: Callable[[], bool] = lambda: False
        # Window the model looked at; the first input of a turn must land there (see pin_window)
        self._pinned_xid = 0
        self.before_action: Image.Image | None = None  # small picture from just before the last action
        # `wait` ends once something has changed; only the planner sets this, a script gets the time it asked for
        self.short_waits = False
        self.nothing_done = False  # nothing was done since the model's last look, so all that is new since then counts
        self._seen_xids: set[int] | None = None  # windows from before the last actions, see raise_opened_window
        self._acted_on: RunningWindow | None = None
        self.fields = FieldReader(off=fake)
        self._typed_in: int | None = None  # number of the field that the command before this one typed into
        # The screen before the click into the field that is being filled in, and where the mouse was then
        self._before_field: tuple[Image.Image, tuple[int, int]] | None = None
        self._field_frame: Frame | None = None  # what the model saw when it chose that click
        self._unreadable: set[int] = set()  # apps whose fields do not say what is really in them
        self._refused_at: tuple[int, int] | None = None  # a click that was held back, see _target_changed
        self.last_scroll: tuple[float, int, int] | None = None

    def _mark_synthetic(self, *, pointer: bool = False) -> None:
        self.last_synthetic_ts = time.monotonic()
        if pointer:
            self.last_synthetic_pointer_ts = self.last_synthetic_ts

    def _wait_for_mouse(self) -> str:
        """Block until the user has left the mouse alone for a moment. Returns why not to go on, or ""."""
        if self.user_mouse.busy:
            t0 = time.monotonic()
            if self.on_wait_for_mouse:
                self.on_wait_for_mouse(True)
            while self.user_mouse.busy and not self.should_stop():
                time.sleep(0.05)
            self.waited_for_mouse_s += time.monotonic() - t0
            if self.should_stop():
                return "stopped"
            if self.on_wait_for_mouse:
                self.on_wait_for_mouse(False)
        return LOOK_AGAIN if self.user_mouse.take_clicked() else ""

    def pointer_position(self) -> tuple[int, int]:
        if self._xtest and self._xtest.available:
            return self._xtest.pointer_position()
        return (640, 360)

    async def _approach(self, x: int, y: int, label: str) -> bool:
        """Move only for an actual Drive pointer action. Never click through the panel."""
        if self.clear_target:
            if not await asyncio.to_thread(self.clear_target, x, y):
                return False
            x0, y0 = self.pointer_position()
            distance = max(abs(x - x0), abs(y - y0))
            steps = min(7, 1 + distance // 80)
            for i in range(1, steps):
                if self.should_stop() or self.action_changed() or self.user_mouse.busy:
                    return False
                t = i / steps
                t = t * t * (3 - 2 * t)
                self._mark_synthetic(pointer=True)
                self._xtest.move(round(x0 + (x - x0) * t), round(y0 + (y - y0) * t))
                await asyncio.sleep(0.009)
        if self.should_stop() or self.action_changed() or self.user_mouse.busy:
            return False
        self._mark_synthetic(pointer=True)
        self._xtest.move(x, y)
        self._move_companion(x, y, label)
        return True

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
        self._mark_synthetic(pointer=bool(self.held_buttons))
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
        src = frame if frame.jpeg else (self.capturer.capture(force=True) if self.capturer else None)
        if src is None or not src.jpeg:
            return False, "no screenshot available to copy"
        crop = self.capturer.crop_region(src, x, y, w, h)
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
        if isinstance(self._xtest, PortalInput):
            return self._xtest.screen_size()
        disp = getattr(self._xtest, "_display", None)
        if self._xtest and self._xtest.available and disp is not None:
            scr = disp.screen()
            return int(scr.width_in_pixels), int(scr.height_in_pixels)
        return (1280, 720)

    def _has_valid_bounds(self, el) -> bool:
        """True only when `el` carries real on-screen geometry (never blindly click (0, 0))."""
        if el.width <= 0 or el.height <= 0:
            return False
        cx, cy = el.center
        if cx <= 0 and cy <= 0:
            return False
        sw, sh = self.screen_size()
        return 0 <= cx < sw and 0 <= cy < sh

    @staticmethod
    def _is_switch(el: UIElement) -> bool:
        """A button that stays pressed, a checkbox or a radio button. In the Qt 6.4 of Ubuntu 24.04 (OBS) all that
        accessibility can do with one is "toggle": it looks pressed, but the app is never told that it was clicked."""
        return el.role.replace(" ", "").lower() in TOGGLE_ROLES and not el.ref_id.startswith("cdp:")

    def _needs_real_click(self, el: UIElement, mode: Mode) -> bool:
        return (
            mode == Mode.DRIVE
            and not self.fake
            and self._is_switch(el)
            and min(el.width, el.height) >= 10  # web pages hide the real checkbox behind a picture of one
            and self._has_valid_bounds(el)
            and self._xtest is not None
            and self._xtest.available
        )

    def _target_changed(
        self, frame: Frame, sx: int, sy: int, img: Any, area: tuple[int, int, int, int], *, covered: Image.Image | None = None
    ) -> bool:
        """Is something else at this place now than in the picture the model saw?

        `covered` is a picture from before the last field was filled in. Then also a pale list of suggestions that
        has opened there since counts."""
        assert self.capturer is not None
        # A moving picture (a video) never looks the same twice: the stricter comparison refuses only once
        again = self._refused_at is not None and max(abs(sx - self._refused_at[0]), abs(sy - self._refused_at[1])) <= 40
        changed = self.capturer.patch_changed(frame, sx, sy, img, area, shape=not again)
        if covered is not None and not again and not changed:
            changed = self.capturer.covered(covered, img, sx, sy, area)
        self._refused_at = (sx, sy) if changed else None
        return changed

    @staticmethod
    def _screen_before(before: tuple[Image.Image, tuple[int, int]] | None, sx: int, sy: int) -> Image.Image | None:
        """What this place looked like before, unless the mouse was there: buttons are shaded under the mouse."""
        if before is None or max(abs(before[1][0] - sx), abs(before[1][1] - sy)) <= 60:
            return None
        return before[0]

    def pin_window(self, xid: int) -> None:
        self._pinned_xid = xid

    def forget_windows(self) -> None:
        """A new request: windows that opened before it are none of its business."""
        self._seen_xids, self._acted_on = None, None
        self._typed_in = self._before_field = self._field_frame = None

    def _note_windows(self, verb: str) -> None:
        """Before an action: remember the open windows, so that one opened by it can be recognised."""
        if not self._pinned_xid:
            self.raise_opened_window()  # from the previous action; this one is meant for it
        wins = [w for w in list_running_windows() if not is_skydive_window(w)]
        if self._seen_xids is None or verb == "open":
            self._seen_xids = {w.xid for w in wins}
        self._acted_on = None
        if verb != "open":
            self._acted_on = next((w for w in wins if w.xid == self._pinned_xid), wins[0] if wins else None)

    def raise_opened_window(self, *, settle_s: float = 0.0, timeout_s: float = 3.0) -> bool:
        """Raise a window that the last actions opened. GNOME leaves it behind the others, with only an
        "is ready" popup, e.g. Chrome's window after a click on a profile.

        Waits only if the window that was acted on has closed and its app shows no other one, because then
        the next one is probably on its way.
        """
        if settle_s:
            time.sleep(settle_s)
        if self._seen_xids is None:
            return False
        acted, self._acted_on = self._acted_on, None  # wait for a successor only once
        deadline = time.monotonic() + timeout_s
        while True:
            wins = [w for w in list_running_windows() if not is_skydive_window(w)]
            new = [w for w in wins if w.xid not in self._seen_xids]
            if new:
                self._seen_xids |= {w.xid for w in new}
                return not any(w.active for w in new) and focus_window_x11(new[0].xid)
            closed = acted is not None and all(w.xid != acted.xid for w in wins)
            if not closed or any(w.active and w.pid == acted.pid for w in wins):
                return False
            if time.monotonic() >= deadline or self.should_stop():
                return False
            time.sleep(0.1)

    def focus_work_window(self) -> bool:
        """Make sure real input reaches the app the model looked at, never TuxDive's own window."""
        if self.fake or not has_desktop() or (is_wayland() and not shell_ext.available()):
            return True
        pinned, self._pinned_xid = self._pinned_xid, 0
        if pinned:
            wins = list_running_windows()
            pinned_win = next((w for w in wins if w.xid == pinned), None)
            if pinned_win is None:
                return False
            if pinned_win.active:
                return True
            active = next((w for w in wins if w.active), None)
            # If the same process opened a modal/child dialog that is now active, let input go there
            if active is not None and not is_skydive_window(active) and pinned_win.pid and active.pid == pinned_win.pid:
                return True
            # An open override-redirect popup menu may hold grab while _NET_ACTIVE_WINDOW is unset
            if active is None and list_override_popups():
                return True
            return focus_window_x11(pinned)
        wins = list_running_windows()
        active = next((w for w in wins if w.active), None)
        if active is not None and not is_skydive_window(active):
            return True
        if active is None and list_override_popups():
            return True
        win = work_window()
        return win is not None and focus_window_x11(win.xid)

    @staticmethod
    def _window_of(session: int, before: set[int]) -> str:
        """The new window opened by the command whose shell is `session`, if any."""
        for w in list_running_windows():
            try:
                if w.xid not in before and w.pid and os.getsid(w.pid) == session:
                    focus_window_x11(w.xid)
                    if w.title == ASKPASS_TITLE:
                        before.add(w.xid)  # sudo's password window, not an app: keep waiting for the command
                        continue
                    return describe_window(w)
            except OSError:
                continue
        return ""

    async def _close(self, win: RunningWindow) -> tuple[bool, str]:
        ok, msg = await asyncio.to_thread(close_window, win)
        self._acted_on = None  # closed on purpose, so no other window is expected
        if ok and win.active:
            # Whatever is in front now was not chosen by anyone: refuse input until it has been looked at
            self._pinned_xid = win.xid
        return ok, msg

    async def _bring_new_window_forward(
        self, known: dict[int, str], place: str, *, app: str = "", timeout_s: float = 4.0
    ) -> bool:
        """GNOME opens our windows behind the current one, with only an "is ready" popup: raise the new window.

        `known` maps the windows from before to their titles, `place` is the folder or file that was opened.
        """
        name = os.path.basename(place.rstrip("/")).lower()
        start = time.monotonic()
        while time.monotonic() - start < timeout_s and not self.should_stop():
            wins = [w for w in list_running_windows() if not is_skydive_window(w)]
            new = next((w for w in wins if w.xid not in known), None)
            if new is None and name:
                # An app may reuse a window: its title changes to the new place, or it already showed it
                for w in wins:
                    shows_it = name in w.title.lower() and is_app(w, app or "Files")
                    if shows_it and (not app or w.title != known.get(w.xid) or time.monotonic() - start > 3.0):
                        new = w
                        break
            if new is not None:
                return await asyncio.to_thread(focus_window_x11, new.xid)
            await asyncio.sleep(0.1)
        return False

    def _browser_window(self, browser: str) -> RunningWindow | None:
        if browser.strip():
            return work_window(browser)
        return next((w for w in list_running_windows() if is_browser(w.app_name)), None)

    def _open_in_same_tab(self, url: str, browser: str) -> tuple[bool, str] | None:
        """Load `url` in the browser's current tab via its address bar; None if no browser is open."""
        win = self._browser_window(browser)
        if win is None or not (shutil.which("xdotool") or isinstance(self._xtest, PortalInput)):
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

    def _readable_field(self) -> Field | None:
        """The text field that has the keyboard, if what it says about itself can be relied on."""
        field = self.fields.field()
        if field is None or not field.known or field.pid in self._unreadable:
            return None
        # Editors in a web page often take the keys with a tiny hidden field, and show the text elsewhere
        if field.rect[2] < 40 or field.rect[3] < 12 or "\ufffc" in field.text:
            return None
        front = next((w for w in list_running_windows() if w.active), None)
        return field if front is not None and front.pid == field.pid and not is_terminal(front.app_name) else None

    def _type_into(self, start: Field, text: str) -> tuple[bool, str]:
        """Type into a field that can be read, and read it back. An end that got lost is typed again."""
        rest, before, lost = text, start.text, start.lost
        for _ in range(3):
            ok, msg = self._type_text_drive(rest)
            if not ok:
                return ok, msg
            seen, since = before, time.monotonic()
            while True:
                now = self.fields.field()
                if now is None or not now.known or now.number != start.number:
                    if now is not None and now.lost == lost:
                        return True, f"typed {len(text)} chars"  # e.g. a code field that jumps on to the next box
                    if time.monotonic() - since > 0.6:
                        return False, LOST_FOCUS
                else:
                    missing = missing_end(start.text, now.text, text)
                    if missing == "":
                        self._typed_in = now.number
                        return True, f"typed {len(text)} chars"
                    if now.text != seen:
                        seen, since = now.text, time.monotonic()
                    elif time.monotonic() - since > 0.6:  # nothing more is coming
                        break
                if self.should_stop():
                    return False, "stopped while typing"
                time.sleep(0.015)
            if missing is None or (missing == text and now.lost == lost):
                break  # not a moment without the keyboard, so typing again would not help
            rest, before, lost = missing, now.text, now.lost
        if now.lost == start.lost:
            self._unreadable.add(start.pid)  # from now on the picture decides
        return False, (
            "the field with the keyboard does not contain all of the typed text. Look at where the text went. "
            "If the field is wrong, click it, select everything in it and type the whole text again"
        )

    def _type_and_check(self, text: str) -> tuple[bool, str]:
        self._typed_in = None
        if isinstance(self._xtest, PortalInput):
            self._xtest.wake_keyboard()  # the first key of a session makes the window lose the keyboard for a moment
        if "\n" not in text and "\t" not in text and (field := self._readable_field()):
            return self._type_into(field, text)
        start = self.fields.field()
        ok, msg = self._type_and_look(text)
        if ok and start is not None and "\n" not in text:
            end = self.fields.field()
            if end is not None and end.lost != start.lost:
                return False, LOST_FOCUS
        return ok, msg

    def _enter_field(self, sx: int, sy: int) -> bool:
        """Before a click that goes from one text field to another: move the keyboard there first.

        A browser may have opened a list of suggestions over the other field, which would get the click. The list
        closes when its field loses the keyboard. Returns whether there is another field at that place."""
        field = self.fields.field()
        if field is None or not field.known or field.number != self._typed_in:
            return False
        x, y, on_screen = sx, sy, not is_wayland()
        if not on_screen:  # there, apps do not know where on the screen they are
            title, *size = field.frame
            if (origin := window_origin_wayland(field.pid, title, (size[0], size[1]))) is None:
                return False
            x, y = sx - origin[0], sy - origin[1]
        if not self.fields.other_field_at(x, y, on_screen=on_screen) or not self.fields.focus_it():
            return False
        if not self.fields.it_has_focus(0.3):
            return False
        time.sleep(0.05)  # the list needs a moment to go away
        return True

    def _wait_for_change(self, max_s: float, **kw: Any) -> str:
        with self.capturer.clean():  # the companion's movement must not look like something new
            return self.capturer.wait_for_change(max_s, **kw)

    def _type_and_look(self, text: str) -> tuple[bool, str]:
        """Type a few characters, make sure they show up, then type the rest."""
        probe = text[:12]
        if len(probe) < 4 or (isinstance(self._xtest, PortalInput) and not text.isascii()):  # pasted in one go
            return self._type_text_drive(text)
        try:
            idle_b = self.capturer.grab()
            for _ in range(5):  # a selection or focus ring from the command before may still be appearing
                idle_a = idle_b
                time.sleep(0.06)
                idle_b = self.capturer.grab()
                if self.capturer.still(idle_a, idle_b):
                    break
        except Exception:
            return self._type_text_drive(text)
        ok, msg = self._type_text_drive(probe)
        if not ok:
            return ok, msg
        # A busy app may draw the keys more than a second late, so after the quick looks there are a few slow ones
        for pause in TYPED_LOOKS_S:
            if self.should_stop() or self.action_changed():
                return False, "stopped while typing"
            time.sleep(pause)
            if self.capturer.text_appeared(idle_a, idle_b, self.capturer.grab()):
                ok, msg = self._type_text_drive(text[len(probe) :])
                return ok, f"typed {len(text)} chars" if ok else msg
        return False, (
            f'typed text did not appear, so typing stopped after "{probe}". Probably no text field has focus: '
            "click exactly on the field's placeholder or existing text, then type again. "
            "If it is in the field after all, do not go on with it like that: select it and type the whole text again"
        )

    def _type_text_drive(self, text: str, *, delay_ms: int = 6) -> tuple[bool, str]:
        if self.should_stop() or self.action_changed():
            return False, "interrupted before keyboard input"
        self._mark_synthetic()
        portal = self._xtest if isinstance(self._xtest, PortalInput) else None
        if portal and not text.isascii():
            # The portal can only press keys that the keyboard layout has, so other letters are pasted
            if not shell_ext.lend_clipboard(text):
                return False, "typing these letters on Wayland needs the GNOME extension: run `tuxdive setup wayland`"
            time.sleep(0.15)
            front = next((w for w in list_running_windows() if w.active), None)
            in_terminal = front is not None and is_terminal(front.app_name)
            ok, msg = self._press_combo_drive(["control", "shift", "v"] if in_terminal else ["control", "v"])
            time.sleep(0.9)  # the clipboard must not be used again before it was given back
            return (True, f"typed {len(text)} chars") if ok else (False, msg)
        if portal or (shutil.which("xdotool") and os.environ.get("DISPLAY")):
            # Short chunks keep the synthetic-input timestamp fresh (so our own typing is not
            # mistaken for the user taking over) and let Stop / Esc x2 interrupt long text.
            for i in range(0, len(text), 12):
                if self.should_stop() or self.action_changed():
                    return False, "stopped while typing"
                if i and (problem := self._wait_for_mouse()):
                    return False, f"typing was interrupted partway: {problem}"
                self._mark_synthetic()
                if portal:
                    portal.type_text(text[i : i + 12], delay_ms=delay_ms)
                    self._mark_synthetic()
                    continue
                res = subprocess.run(
                    ["xdotool", "type", "--delay", str(delay_ms), "--clearmodifiers", "--", text[i : i + 12]],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self._mark_synthetic()
                if res.returncode != 0:
                    return False, res.stderr.strip() or "xdotool type failed"
            return True, f"typed {len(text)} chars"
        return False, "no typing backend available (install xdotool)"

    def _press_combo_drive(self, keys: list[str]) -> tuple[bool, str]:
        if self.should_stop() or self.action_changed():
            return False, "interrupted before keyboard input"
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
                return True, f"pressed {'+'.join(keys)} "
        if shutil.which("xdotool") and not is_wayland() and os.environ.get("DISPLAY"):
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
        if mode == Mode.DRIVE and not self.fake and has_desktop() and cmd.verb in _OPENING_VERBS | {"open"}:
            await asyncio.to_thread(self._note_windows, cmd.verb)
        try:
            return await self._execute(cmd, mode=mode, frame=frame, elements=elements)
        except PortalUnavailable as exc:  # the user clicked "stop sharing", or said no
            return ExecResult(False, error=str(exc))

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
            if self.short_waits and a["ms"] >= 1500 and mode == Mode.DRIVE and not self.fake:
                started = time.time()
                try:
                    why = await asyncio.to_thread(
                        self._wait_for_change,
                        a["ms"] / 1000.0,
                        since_frame=self.nothing_done,
                        arrived=lambda: bool(new_downloads(started)),
                        should_stop=self.should_stop,
                    )
                    took = (time.perf_counter() - t0) * 1000
                    said = f"waited {took:.0f}ms, then {why}" if why else f"waited {a['ms']}ms, nothing new appeared"
                    return ExecResult(True, summary=said, duration_ms=took)
                except Exception:
                    a = {**a, "ms": max(0.0, a["ms"] - (time.perf_counter() - t0) * 1000)}  # no picture: just wait
            until = time.monotonic() + a["ms"] / 1000.0
            while (left := until - time.monotonic()) > 0 and not self.should_stop():
                await asyncio.sleep(min(0.1, left))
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
            src = frame if frame.jpeg else (self.capturer.capture(force=True) if self.capturer else None)
            if src is None or not src.jpeg:
                return ExecResult(
                    False,
                    error="could not capture screen for inspect",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if not frame.jpeg and (src.width != frame.width or src.height != frame.height):
                rx = round(a["x"] * src.width / max(1, frame.width))
                ry = round(a["y"] * src.height / max(1, frame.height))
                rw = max(1, round(a["w"] * src.width / max(1, frame.width)))
                rh = max(1, round(a["h"] * src.height / max(1, frame.height)))
                crop = self.capturer.crop_region(src, rx, ry, rw, rh)
            else:
                crop = self.capturer.crop_region(src, a["x"], a["y"], a["w"], a["h"])
            return ExecResult(
                True,
                summary=f"zoomed {crop.width}x{crop.height} at ({a['x']},{a['y']})",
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

        # ---- Background work: shell commands, coding agents, and GitHub uploads (no window needed) ----
        if v in {"run", "upload", "delegate"}:
            if self.fake:
                return ExecResult(True, summary=f"[fake] {cmd.raw}")
            if v == "run":
                before = {w.xid for w in list_running_windows()}
                self.admin_running = needs_admin(a["text"])
                started = time.monotonic()
                try:
                    ok, msg = await run_shell(
                        a["text"], should_stop=self.should_stop, opened_window=lambda pid: self._window_of(pid, before)
                    )
                finally:
                    if self.admin_running:
                        # A long install or a slow password must not use up the task's time limit
                        self.waited_for_mouse_s += time.monotonic() - started
                    self.admin_running = False
            elif v == "delegate":
                agent_key = str(a["agent"])
                if not coding.installed(agent_key):
                    label, argv = coding.AGENTS[agent_key]
                    return ExecResult(
                        False,
                        error=f"{label} (`{argv[0]}`) is not installed on PATH",
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
                try:
                    folder = await asyncio.to_thread(find_folder, a["folder"], prefix=True)
                except (UploadError, OSError) as exc:
                    return ExecResult(
                        False,
                        error=f"folder not found: {exc}",
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
                shell_cmd = coding.shell_command(agent_key, a["text"], str(folder))
                started = time.monotonic()
                ok, msg = await run_shell(
                    shell_cmd,
                    should_stop=self.should_stop,
                    timeout_s=coding.TIMEOUT_S,
                )
                self.waited_for_mouse_s += time.monotonic() - started
            else:
                try:
                    plan = a.get("_plan") or await asyncio.to_thread(plan_upload, a["folder"], a["repo"])
                    ok, msg = True, await asyncio.to_thread(execute_upload, plan)
                except (UploadError, OSError) as exc:
                    ok, msg = False, f"upload failed: {exc}"
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        # ---- Close one window (no focus or pointer needed) ----
        if v == "close":
            if self.fake:
                return ExecResult(True, summary=f"[fake] {cmd.raw}")
            win = a.get("_window") or await asyncio.to_thread(find_one, a["text"])
            ok, msg = (False, win) if isinstance(win, str) else await self._close(win)
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        # ---- App / Link / Folder open ----
        if v == "open":
            browser = str(a.get("browser") or "")
            self._pinned_xid = 0  # opening something moves to another window on purpose
            same = None
            if a.get("same_tab") and not self.fake:
                await asyncio.to_thread(self._wait_for_mouse)  # a click meanwhile is fine: this picks its own window
                same = await asyncio.to_thread(self._open_in_same_tab, a["text"], browser)
            if same is not None:
                ok, msg = same
            else:
                live = mode == Mode.DRIVE and not self.fake and has_desktop()
                known = {w.xid: w.title for w in list_running_windows()} if live else {}
                ok, msg = open_target(
                    a["text"],
                    browser=browser,
                    dry_run=self.fake,
                    focus_existing=mode == Mode.DRIVE,
                )
                if ok and live and msg.startswith(("launched", "opened folder")):
                    if msg.startswith("opened folder "):
                        shown = await self._bring_new_window_forward(known, msg.removeprefix("opened folder "))
                    elif is_terminal(a["text"]):
                        shown = await self._bring_new_window_forward(known, "")
                    else:  # big apps take a while to start
                        place = msg.partition("' in ")[2]
                        shown = await self._bring_new_window_forward(known, place, app=a["text"], timeout_s=15.0)
                    if not shown and is_terminal(a["text"]):
                        ok, msg = False, "the terminal window did not appear"
                    elif not shown and not msg.startswith("opened folder "):
                        msg += ", but its window has not appeared yet"
                # GNOME may leave an already running browser behind other windows
                if ok and mode == Mode.DRIVE and not self.fake and a["text"].lower().startswith("http"):
                    if (win := self._browser_window(browser)) is not None:
                        focus_window_x11(win.xid)
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "copy":
            ok, msg = self._copy_image_to_clipboard(frame, a["x"], a["y"], a["w"], a["h"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        # ---- Accessibility element commands (#N): CDP, agent-desktop, or native AT-SPI2 ----
        if v in {"el_press", "el_type", "el_focus", "el_right_click", "el_double", "el_select"}:
            el = cmd.element()
            assert el is not None
            if self.shield is not None and self.shield.enabled and not self.fake:
                front_win = next((w for w in list_running_windows() if w.active), None)
                if self.shield.protects(front_win) or self.shield.protects_name(el.app_name):
                    return ExecResult(
                        False,
                        error="Privacy shield refused action while a protected app or password prompt is active",
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
            if self._has_valid_bounds(el):
                self._move_companion(*el.center, cmd.raw)

            live_x11 = mode == Mode.DRIVE and not self.fake and has_desktop()
            before_wins = {w.xid for w in list_running_windows()} if live_x11 else set()
            before_popups = set(list_override_popups()) if live_x11 else set()
            before_thumb = None
            if live_x11 and v in {"el_press", "el_right_click", "el_select"} and self.capturer is not None:
                try:
                    before_thumb = self.capturer.thumbnail()
                except Exception:
                    before_thumb = None

            act_map = {
                "el_press": "press",
                "el_type": "type",
                "el_focus": "focus",
                "el_right_click": "right_click",
                "el_select": "select",
            }
            ok = False
            err = ""
            stale = False
            uncertain = False
            opened_menu = False
            backend_lbl = "agent-desktop"

            if v == "el_double":
                err = "double-click requires Drive mode pointer coordinates"
            elif v == "el_press" and self._needs_real_click(el, mode):
                err = "switching it through accessibility may not start its action"  # so the mouse does it, below
            elif el.ref_id.startswith("cdp:") and self.cdp is not None:
                ok, err, stale = await self.cdp.perform(
                    el,
                    act_map[v],
                    text=str(a.get("text") or ""),
                    value=str(a.get("value") or ""),
                )
                backend_lbl = "CDP"
            elif (
                v == "el_type"
                and self.atspi is not None
                and el.ref_id
                and "\n" not in el.value_preview
                and el.value_preview.strip()
                and (twin := await asyncio.to_thread(self.atspi.twin, el)) is not None
                and twin.single_line
            ):
                # A form field that already holds something: agent-desktop would only insert into the old text
                ok, err, stale = self.atspi.perform(twin, "type", text=str(a.get("text") or ""))
                backend_lbl = "AT-SPI2"
            elif el.ref_id and self.agent_desktop.available:
                if hasattr(self.agent_desktop, "perform_detailed"):
                    out = self.agent_desktop.perform_detailed(
                        el,
                        act_map[v],
                        text=str(a.get("text") or ""),
                        value=str(a.get("value") or ""),
                    )
                    ok, err, stale, uncertain, opened_menu = (
                        out.ok,
                        out.error,
                        out.stale,
                        out.uncertain,
                        out.opened_menu,
                    )
                else:
                    ok, err, stale = self.agent_desktop.perform(el, act_map[v], text=str(a.get("text") or ""))
                backend_lbl = "agent-desktop"
                if not (ok or stale or uncertain) and self.atspi and v in {"el_press", "el_focus", "el_right_click"}:
                    # GTK 4 gives agent-desktop no positions, so it refuses some controls that can be used
                    if (twin := await asyncio.to_thread(self.atspi.twin, el)) is not None:
                        if v != "el_right_click" and {x.lower() for x in twin.actions} & {"click", "press", "activate", "toggle"}:
                            ok, err, _ = self.atspi.perform(twin, act_map[v])
                            backend_lbl = "AT-SPI2"
            elif v in {"el_press", "el_type", "el_focus"}:
                ok, err, stale = self.atspi.perform(el, act_map[v], text=str(a.get("text") or ""))
                backend_lbl = "AT-SPI2"
            else:
                err = f"{v} requires agent-desktop or Drive mode coordinates"

            if ok:
                popup_opened = live_x11 and bool(set(list_override_popups()) - before_popups)
                unsure = v == "el_press" and not self.fake and self._is_switch(el)
                return ExecResult(
                    True,
                    summary=f"{backend_lbl} {act_map.get(v, v)} #{el.id} ({el.describe()})"
                    + (" (switched; some apps only change its look, so check that it took effect)" if unsure else ""),
                    needs_vision=(popup_opened and not opened_menu) or unsure,
                    events=[f"{backend_lbl} {act_map.get(v, v)} #{el.id}"],
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )

            if uncertain:
                # Never blindly fall back to an XTest click after delivery_uncertain / TIMEOUT:
                # in Qt/GTK apps, AT-SPI DoAction blocks when it opens a modal QDialog::exec() or
                # QMenu::exec() — clicking again immediately dismisses the newly opened popup menu.
                new_win = live_x11 and bool({w.xid for w in list_running_windows()} - before_wins)
                new_popup = live_x11 and bool(set(list_override_popups()) - before_popups)
                new_surface = bool(
                    el.app_name
                    and self.agent_desktop.available
                    and hasattr(self.agent_desktop, "list_surfaces")
                    and any(
                        s.get("type") in {"menu", "sheet"} for s in self.agent_desktop.list_surfaces(el.app_name)
                    )
                )
                vis_changed = False
                if before_thumb is not None and self.capturer is not None:
                    try:
                        vis_changed = self.capturer.changed(before_thumb, self.capturer.thumbnail())
                    except Exception:
                        vis_changed = False
                if new_win or new_popup or new_surface or vis_changed:
                    return ExecResult(
                        True,
                        summary=f"{backend_lbl} {act_map.get(v, v)} #{el.id} ({el.describe()}) opened popup/dialog",
                        needs_vision=True,
                        events=[f"{backend_lbl} {act_map.get(v, v)} #{el.id} (opened popup/dialog)"],
                        duration_ms=(time.perf_counter() - t0) * 1000,
                    )
                return ExecResult(
                    False,
                    error=f"{err} (delivery uncertain; check the updated screen before retrying)",
                    needs_vision=True,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )

            if mode == Mode.BACKGROUND or stale:
                return ExecResult(
                    False,
                    error=err or "AT-SPI2 action failed",
                    stale_target=stale,
                    needs_vision=not stale,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )

            # Drive mode fallback when semantic action was NOT delivered: use real bounds only (never (0, 0)!)
            if not self._has_valid_bounds(el) and el.ref_id and self.atspi:
                if (twin := await asyncio.to_thread(self.atspi.twin, el)) is not None and self._has_valid_bounds(twin):
                    el.x, el.y, el.width, el.height = twin.x, twin.y, twin.width, twin.height
            if not self._has_valid_bounds(el):
                return ExecResult(
                    False,
                    error=f"{err or 'accessibility action failed'} (element #{el.id} has no valid screen coordinates)",
                    needs_vision=True,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if not (self._xtest and self._xtest.available):
                return ExecResult(
                    False,
                    error=err or "mouse and keyboard control is not available",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if problem := await asyncio.to_thread(self._wait_for_mouse):
                return ExecResult(False, error=problem, duration_ms=(time.perf_counter() - t0) * 1000)
            if not self.focus_work_window():
                return ExecResult(
                    False,
                    error="the app window is gone or could not be focused",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            cx, cy = el.center
            btn = "right" if v == "el_right_click" else "left"
            cnt = 2 if v == "el_double" else 1
            self._mark_synthetic(pointer=True)
            if not await self._approach(cx, cy, "click " + btn):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            for i in range(cnt):
                if self.should_stop() or self.action_changed():
                    return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
                self._xtest.button_down(btn)
                self._xtest.button_up(btn)
                if i + 1 < cnt:
                    await asyncio.sleep(0.05)
            self._mark_synthetic(pointer=True)
            if v == "el_type":
                if el.role in {"incrementor", "spin button"}:  # a number field always holds an old number
                    await asyncio.to_thread(self._press_combo_drive, ["control", "a"])
                ok_t, msg_t = await asyncio.to_thread(self._type_text_drive, str(a.get("text") or ""))
                return ExecResult(
                    ok_t,
                    summary=msg_t,
                    error="" if ok_t else msg_t,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            if v == "el_select":
                return ExecResult(
                    True,
                    summary=f"clicked #{el.id} ({el.describe()}) at ({cx},{cy}) to open options",
                    needs_vision=True,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            popup_opened = live_x11 and bool(set(list_override_popups()) - before_popups)
            act_word = "right-clicked" if btn == "right" else ("double-clicked" if cnt == 2 else "clicked")
            return ExecResult(
                True,
                summary=f"{act_word} #{el.id} center ({cx},{cy})",
                needs_vision=popup_opened or v == "el_right_click",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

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
        before_field = self._before_field if frame is self._field_frame else None  # after a new look, all may differ
        if v not in ("type", "press"):
            self._before_field = None
        if self.fake:
            return ExecResult(
                True,
                summary=f"[fake-drive] {cmd.raw}",
                events=[f"FAKE_DRIVE {cmd.raw}"],
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v in INPUT_VERBS and (problem := await asyncio.to_thread(self._wait_for_mouse)):
            return ExecResult(False, error=problem)
        if v != "release" and self.shield is not None and self.shield.enabled:
            active_front = next((w for w in list_running_windows() if w.active), None)
            if self.shield.protects(active_front):
                return ExecResult(
                    False,
                    error=f"Privacy shield blocked '{v}' while protected window '{active_front.app_name}' is active",
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
        if v != "release" and (self.should_stop() or self.action_changed()):
            return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
        if v != "release" and not self.focus_work_window():
            return ExecResult(False, error="the app window is gone or could not be focused")

        if v == "type":
            ok, msg = await asyncio.to_thread(self._type_and_check, a["text"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "press" and set(a["keys"]) == {"alt", "f4"}:
            # Same as close, so that it is aimed at one known window and checked
            front = next((w for w in list_running_windows() if w.active), None)
            if front is None or is_skydive_window(front):
                return ExecResult(False, error="no window in front to close")
            ok, msg = await self._close(front)
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "press":
            self._typed_in = None
            ok, msg = self._press_combo_drive(a["keys"])
            return ExecResult(ok, summary=msg, error="" if ok else msg, duration_ms=(time.perf_counter() - t0) * 1000)

        if not (self._xtest and self._xtest.available):
            return ExecResult(
                False,
                error="mouse and keyboard control is not available; run `tuxdive doctor`",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        self._mark_synthetic(pointer=True)
        if v == "move":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            if not await self._approach(sx, sy, ""):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            return ExecResult(True, summary=f"moved to ({sx},{sy})", duration_ms=(time.perf_counter() - t0) * 1000)

        if v != "click":
            self._typed_in = None
        if v == "click":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            one_left = a.get("button", "left") == "left" and int(a.get("count", 1)) == 1
            entered = one_left and self._typed_in is not None and await asyncio.to_thread(self._enter_field, sx, sy)
            self._typed_in = None
            if frame.jpeg and self.capturer is not None and not self.capturer.fake:
                try:
                    with self.capturer.clean():
                        cur_img, cx, cy, cw, ch = self.capturer._capture_raw()
                    self.before_action = small_picture(cur_img)
                    self._before_field, self._field_frame = (cur_img, self.pointer_position()), frame
                    if self._target_changed(frame, sx, sy, cur_img, (cx, cy, cw, ch), covered=None if entered else self._screen_before(before_field, sx, sy)):
                        return ExecResult(
                            False,
                            error="target area changed on screen before click; look again",
                            stale_target=True,
                            needs_vision=True,
                            duration_ms=(time.perf_counter() - t0) * 1000,
                        )
                except Exception:
                    pass
            btn = a.get("button", "left")
            cnt = int(a.get("count", 1))
            if not await self._approach(sx, sy, f"click {btn}"):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            for _ in range(cnt):
                if self.should_stop() or self.action_changed():
                    return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
                self._xtest.button_down(btn)
                self._xtest.button_up(btn)
                self._mark_synthetic(pointer=True)
                if cnt > 1:
                    await asyncio.sleep(0.05)
            if entered and not await asyncio.to_thread(self.fields.it_has_focus, 0.4):
                return ExecResult(
                    False,
                    error="the click did not reach that text field, something may be in front of it; look again",
                    needs_vision=True,
                    duration_ms=(time.perf_counter() - t0) * 1000,
                )
            return ExecResult(
                True,
                summary=f"clicked {btn} x{cnt} at ({sx},{sy})",
                duration_ms=(time.perf_counter() - t0) * 1000,
            )

        if v == "double":
            sx, sy = frame.to_screen_coords(a["x"], a["y"])
            if frame.jpeg and self.capturer is not None and not self.capturer.fake:
                try:
                    with self.capturer.clean():
                        cur_img, cx, cy, cw, ch = self.capturer._capture_raw()
                    self.before_action = small_picture(cur_img)
                    if self._target_changed(frame, sx, sy, cur_img, (cx, cy, cw, ch)):
                        return ExecResult(
                            False,
                            error="target area changed on screen before double-click; look again",
                            stale_target=True,
                            needs_vision=True,
                            duration_ms=(time.perf_counter() - t0) * 1000,
                        )
                except Exception:
                    pass
            if not await self._approach(sx, sy, "double click"):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            for _ in range(2):
                if self.should_stop() or self.action_changed():
                    return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
                self._xtest.button_down("left")
                self._xtest.button_up("left")
                self._mark_synthetic(pointer=True)
                await asyncio.sleep(0.05)
            return ExecResult(True, summary=f"double-clicked ({sx},{sy})", duration_ms=(time.perf_counter() - t0) * 1000)

        if v == "drag":
            sx1, sy1 = frame.to_screen_coords(a["x1"], a["y1"])
            sx2, sy2 = frame.to_screen_coords(a["x2"], a["y2"])
            if self.clear_target and not await asyncio.to_thread(self.clear_target, sx2, sy2):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            if not await self._approach(sx1, sy1, "drag"):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            self._xtest.button_down("left")
            self.held_buttons.add("left")
            steps = 12
            for i in range(1, steps + 1):
                if self.should_stop() or self.action_changed():
                    self.release_all()
                    return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
                ix = round(sx1 + (sx2 - sx1) * (i / steps))
                iy = round(sy1 + (sy2 - sy1) * (i / steps))
                self._mark_synthetic(pointer=True)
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
            if not await self._approach(sx, sy, "scroll"):
                return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
            if self.clear_target:
                for axis, limit in (("dy", 40), ("dx", 12)):
                    amount = a[axis]
                    if not amount:
                        continue
                    delta = NOTCH_UNIT if amount > 0 else -NOTCH_UNIT
                    count = min(limit, max(1, abs(amount) // NOTCH_UNIT))
                    for i in range(count):
                        if self.should_stop() or self.action_changed() or self.user_mouse.busy:
                            return ExecResult(False, error=LOOK_AGAIN, needs_vision=True)
                        self._mark_synthetic(pointer=True)
                        self._xtest.scroll(delta if axis == "dx" else 0, delta if axis == "dy" else 0)
                        if i + 1 < count:
                            await asyncio.sleep(0.012)
            else:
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
