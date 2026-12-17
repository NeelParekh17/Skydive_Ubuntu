"""Global X11 input monitor using XRecord:
- Push-to-Talk hotkey (default Ctrl+Space) press & release from any Ubuntu app
- Emergency Kill Switch (Esc pressed twice within 1.0s)
- Human Takeover detection during Drive mode (physical mouse move or keypress pauses agent)
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch
from .keys import parse_combo


class GlobalInputMonitor:
    """Listens passively to X11 global keyboard/mouse events via the XRecord extension."""

    # Grace window after synthetic XTest events so the agent does not interrupt itself
    SYNTHETIC_GRACE_S = 0.22

    def __init__(
        self,
        *,
        killswitch: KillSwitch,
        talk_shortcut: str = "ctrl+space",
        on_ptt_press: Callable[[], None] | None = None,
        on_ptt_release: Callable[[], None] | None = None,
        on_user_takeover: Callable[[str], None] | None = None,
        synthetic_ts_getter: Callable[[], float] | None = None,
        synthetic_escape_ts_getter: Callable[[], float] | None = None,
    ):
        self.killswitch = killswitch
        self.talk_keys = set(parse_combo(talk_shortcut) or ["control", "space"])
        self.on_ptt_press = on_ptt_press
        self.on_ptt_release = on_ptt_release
        self.on_user_takeover = on_user_takeover
        self._get_synth_ts = synthetic_ts_getter or (lambda: 0.0)
        # Escape is judged separately so Esc x2 still works while the agent is typing
        self._get_synth_escape_ts = synthetic_escape_ts_getter or self._get_synth_ts
        self.watch_takeover = False

        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._record_display = None
        self._local_display = None
        self._ctx = None
        self._pressed_keys: set[str] = set()
        self._ptt_active = False
        self._last_motion_xy: tuple[int, int] | None = None
        self.active = False

    def set_talk_shortcut(self, shortcut: str) -> None:
        parsed = parse_combo(shortcut)
        if parsed:
            self.talk_keys = set(parsed)

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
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
                elif etype == X.MotionNotify:
                    # Always track position, else the first nudge of a run looks like a big jump
                    xy = (int(event.root_x), int(event.root_y))
                    if self._last_motion_xy is not None and self.watch_takeover and not _is_synthetic():
                        dx = abs(xy[0] - self._last_motion_xy[0])
                        dy = abs(xy[1] - self._last_motion_xy[1])
                        if dx + dy >= 18 and self.on_user_takeover:
                            try:
                                self.on_user_takeover("user moved mouse")
                            except Exception:
                                pass
                    self._last_motion_xy = xy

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
