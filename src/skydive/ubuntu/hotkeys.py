"""Global X11 input monitor using XRecord:
- Push-to-Talk hotkey (default Ctrl+Space) press & release from any Ubuntu app
- Emergency Kill Switch (Esc pressed twice within 1.0s)
- User activity during Drive mode: a physical key press stops the agent, mouse use makes it wait

Wayland shows apps neither keys nor the mouse. There the GNOME extension (see shell_ext) provides the talk
shortcut, one stop shortcut (Ctrl+Shift+Esc) and the pointer position; other key presses stay unseen.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch
from .env import is_wayland
from .keys import parse_combo
from .shell_ext import KeyGrabs


class GlobalInputMonitor:
    """Listens passively to X11 global keyboard/mouse events via the XRecord extension."""

    # Grace window after synthetic XTest events so the agent does not interrupt itself
    SYNTHETIC_GRACE_S = 0.22
    # Smaller movements are a bumped desk, not the user
    MOUSE_START_PX = 12

    def __init__(
        self,
        *,
        killswitch: KillSwitch,
        talk_shortcut: str = "ctrl+space",
        on_ptt_press: Callable[[], None] | None = None,
        on_ptt_release: Callable[[], None] | None = None,
        on_user_takeover: Callable[[str], None] | None = None,
        on_user_mouse: Callable[[bool], None] | None = None,
        synthetic_ts_getter: Callable[[], float] | None = None,
        synthetic_pointer_ts_getter: Callable[[], float] | None = None,
        synthetic_escape_ts_getter: Callable[[], float] | None = None,
    ):
        self.killswitch = killswitch
        self._talk_combo = parse_combo(talk_shortcut) or ["control", "space"]
        self.talk_keys = set(self._talk_combo)
        self.on_ptt_press = on_ptt_press
        self.on_ptt_release = on_ptt_release
        self.on_user_takeover = on_user_takeover
        self.on_user_mouse = on_user_mouse  # called with True for a click or scroll, False for movement
        self._get_synth_ts = synthetic_ts_getter or (lambda: 0.0)
        # Escape is judged separately so Esc x2 still works while the agent is typing
        self._get_synth_escape_ts = synthetic_escape_ts_getter or self._get_synth_ts
        # Same for the mouse: the agent typing must not hide that the user is moving it
        self._get_synth_pointer_ts = synthetic_pointer_ts_getter or self._get_synth_ts
        self._watch_takeover = False
        self._grabs: KeyGrabs | None = None

        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._record_display = None
        self._local_display = None
        self._ctx = None
        self._pressed_keys: set[str] = set()
        self._ptt_active = False
        self._mouse_anchor: tuple[int, int] | None = None  # where the mouse last rested
        self._mouse_moving = False
        self._last_xy: tuple[int, int] | None = None
        self._last_motion_ts = float("-inf")
        self.active = False

    @property
    def watch_takeover(self) -> bool:
        return self._watch_takeover

    @watch_takeover.setter
    def watch_takeover(self, on: bool) -> None:
        if on != self._watch_takeover and self._grabs is not None:
            self._grabs.watch_mouse(on)
        self._watch_takeover = on

    def _start_wayland(self) -> bool:
        def on_key(name: str, pressed: bool) -> None:
            if name == "stop" and pressed:
                self.killswitch.trigger("Emergency stop (Ctrl+Shift+Esc)")
            elif name == "talk" and pressed != self._ptt_active:
                self._ptt_active = pressed
                if cb := self.on_ptt_press if pressed else self.on_ptt_release:
                    cb()

        grabs = KeyGrabs(on_key, lambda x, y: self._mouse_event((x, y)))
        if not grabs.start():
            return False
        self._grabs = grabs
        grabs.grab("talk", self._talk_combo)
        grabs.grab("stop", ["control", "shift", "escape"])
        self.active = True
        return True

    def _mouse_event(self, xy: tuple[int, int], *, clicked: bool = False) -> None:
        """Tell the user's mouse use apart from our own and from tiny bumps."""
        now = time.monotonic()
        if now - self._last_motion_ts >= 1.0:
            self._mouse_anchor, self._mouse_moving = self._last_xy or xy, False
        self._last_motion_ts, self._last_xy = now, xy
        if now - self._get_synth_pointer_ts() <= self.SYNTHETIC_GRACE_S:
            self._mouse_anchor, self._mouse_moving = xy, False
            return
        # Once it is really moving, every further movement counts, also back to where it started
        self._mouse_moving = self._mouse_moving or not self._near(xy)
        if (clicked or self._mouse_moving) and self.watch_takeover and self.on_user_mouse:
            try:
                self.on_user_mouse(clicked)
            except Exception:
                pass

    def _near(self, xy: tuple[int, int]) -> bool:
        ax, ay = self._mouse_anchor or xy
        return abs(xy[0] - ax) + abs(xy[1] - ay) < self.MOUSE_START_PX

    def set_talk_shortcut(self, shortcut: str) -> None:
        parsed = parse_combo(shortcut)
        if parsed:
            self._talk_combo, self.talk_keys = parsed, set(parsed)
            if self._grabs is not None:
                self._grabs.grab("talk", parsed)

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        if is_wayland():
            return self._grabs is not None or self._start_wayland()
        if not os.environ.get("DISPLAY"):
            return False
        try:
            from Xlib import X, XK, display as xdisplay
            from Xlib.ext import record
            from Xlib.protocol import rq
        except Exception:
            return False

        try:
            local_d = xdisplay.Display()
            rec_d = xdisplay.Display()
            if not rec_d.has_extension("RECORD"):
                local_d.close()
                rec_d.close()
                return False
        except Exception:
            return False

        self._local_display = local_d
        self._record_display = rec_d
        self._stop_flag.clear()

        # Build keycode -> canonical name lookup for modifiers, Escape, Space, letters
        kc_map: dict[int, str] = {}
        pairs = [
            ("Control_L", "control"),
            ("Control_R", "control"),
            ("Alt_L", "alt"),
            ("Alt_R", "alt"),
            ("Shift_L", "shift"),
            ("Shift_R", "shift"),
            ("Super_L", "super"),
            ("Super_R", "super"),
            ("Escape", "escape"),
            ("space", "space"),
        ]
        for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
            pairs.append((ch, ch))
        for sym_name, canonical in pairs:
            sym = XK.string_to_keysym(sym_name)
            if sym:
                kc = local_d.keysym_to_keycode(sym)
                if kc:
                    kc_map[int(kc)] = canonical

        def _is_synthetic() -> bool:
            return (time.monotonic() - self._get_synth_ts()) <= self.SYNTHETIC_GRACE_S

        def _is_synthetic_escape() -> bool:
            return (time.monotonic() - self._get_synth_escape_ts()) <= self.SYNTHETIC_GRACE_S

        def _handler(reply) -> None:
            if reply.category != record.FromServer or reply.client_swapped:
                return
            if not len(reply.data) or reply.data[0] < 2:
                return
            data = reply.data
            while len(data):
                event, data = rq.EventField(None).parse_binary_value(data, rec_d.display, None, None)
                if self._stop_flag.is_set():
                    break
                etype = event.type
                if etype == X.KeyPress:
                    kname = kc_map.get(int(event.detail), f"kc:{event.detail}")
                    self._pressed_keys.add(kname)
                    if kname == "escape" and not _is_synthetic_escape():
                        self.killswitch.record_escape()
                    if not self._ptt_active and self.talk_keys and self.talk_keys.issubset(self._pressed_keys):
                        self._ptt_active = True
                        if self.on_ptt_press:
                            try:
                                self.on_ptt_press()
                            except Exception:
                                pass
                    elif self.watch_takeover and not _is_synthetic() and kname not in self.talk_keys:
                        if self.on_user_takeover:
                            try:
                                self.on_user_takeover(f"user pressed {kname}")
                            except Exception:
                                pass
                elif etype == X.KeyRelease:
                    kname = kc_map.get(int(event.detail), f"kc:{event.detail}")
                    self._pressed_keys.discard(kname)
                    if self._ptt_active and not self.talk_keys.issubset(self._pressed_keys):
                        self._ptt_active = False
                        if self.on_ptt_release:
                            try:
                                self.on_ptt_release()
                            except Exception:
                                pass
                elif etype in (X.MotionNotify, X.ButtonPress):
                    xy = (int(event.root_x), int(event.root_y))
                    self._mouse_event(xy, clicked=etype == X.ButtonPress)

        def _run() -> None:
            try:
                ctx = rec_d.record_create_context(
                    0,
                    [record.AllClients],
                    [
                        {
                            "core_requests": (0, 0),
                            "core_replies": (0, 0),
                            "ext_requests": (0, 0, 0, 0),
                            "ext_replies": (0, 0, 0, 0),
                            "delivered_events": (0, 0),
                            "device_events": (X.KeyPress, X.MotionNotify),
                            "errors": (0, 0),
                            "client_started": False,
                            "client_died": False,
                        }
                    ],
                )
                self._ctx = ctx
                self.active = True
                rec_d.record_enable_context(ctx, _handler)
                rec_d.record_free_context(ctx)
            except Exception:
                pass
            finally:
                self.active = False

        self._thread = threading.Thread(target=_run, name="skydive-xrecord", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_flag.set()
        if self._grabs is not None:
            self._grabs.stop()
            self._grabs = None
        try:
            if self._local_display and self._ctx:
                self._local_display.record_disable_context(self._ctx)
                self._local_display.flush()
        except Exception:
            pass
        for d in (self._record_display, self._local_display):
            if d:
                try:
                    d.close()
                except Exception:
                    pass
        self._record_display = None
        self._local_display = None
        self.active = False
