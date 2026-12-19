"""Unit tests for Wayland portal protocol, keysyms, shell extension helpers, window origin, and hotkeys."""

from __future__ import annotations

import sys
import textwrap

import pytest

from skydive.safety.killswitch import KillSwitch
from skydive.ubuntu import agent_desktop as ad_mod
from skydive.ubuntu import atspi as atspi_mod
from skydive.ubuntu import hotkeys as hk_mod
from skydive.ubuntu import shell_ext
from skydive.ubuntu.portal import PortalInput, PortalSession, PortalUnavailable, keysym_of_char, keysym_of_key


def test_keysym_mapping_ascii_latin1_unicode_and_special():
    assert keysym_of_char("a") == ord("a")
    assert keysym_of_char("é") == ord("é")
    assert keysym_of_char("₹") == (0x01000000 | ord("₹"))
    assert keysym_of_char("\n") == 0xFF0D
    assert keysym_of_char("\t") == 0xFF09
    assert keysym_of_char("\b") == 0xFF08
    assert keysym_of_key("return") == 0xFF0D
    assert keysym_of_key("escape") == 0xFF1B
    assert keysym_of_key("control") > 0


def test_portal_session_protocol_with_fake_helper(tmp_path):
    helper = tmp_path / "fake_portal.py"
    helper.write_text(
        textwrap.dedent(
            """
            import json, sys
            sys.stdout.write(json.dumps({"ok": True, "position": [100, 50], "size": [640, 360]}) + "\\n")
            sys.stdout.flush()
            for line in sys.stdin:
                req = json.loads(line)
                op = req["op"]
                if op == "frame":
                    raw = bytes([10, 20, 30]) * (4 * 2)
                    sys.stdout.write(json.dumps({"ok": True, "width": 4, "height": 2, "bytes": len(raw)}) + "\\n")
                    sys.stdout.flush()
                    sys.stdout.buffer.write(raw)
                    sys.stdout.buffer.flush()
                elif op in ("move", "button", "scroll", "key", "text"):
                    sys.stdout.write(json.dumps({"ok": True, "echo": req}) + "\\n")
                    sys.stdout.flush()
                else:
                    sys.stdout.write(json.dumps({"ok": False, "error": "unknown"}) + "\\n")
                    sys.stdout.flush()
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )

    session = PortalSession(command=[sys.executable, str(helper)], start_timeout_s=5.0)
    try:
        img, ox, oy, w, h = session.grab()
        assert img.size == (4, 2)
        assert (ox, oy, w, h) == (100, 50, 640, 360)

        inp = PortalInput(session=session)
        assert inp.screen_size() == (740, 410)
        inp.move(220, 110)
        assert inp._pos == (220, 110)
        inp.button_down("left")
        inp.button_up("left")
        inp.scroll(0, 120)
        assert inp.key_down("return") is True
        assert inp.key_up("return") is True
        inp.type_text("hi₹")
    finally:
        session.close()


def test_portal_session_refusal_backs_off(tmp_path):
    helper = tmp_path / "refuse.py"
    helper.write_text('import json, sys; print(json.dumps({"ok": False, "error": "cancelled"}))\n', encoding="utf-8")
    session = PortalSession(command=[sys.executable, str(helper)], start_timeout_s=5.0)
    with pytest.raises(PortalUnavailable, match="cancelled"):
        session.grab()
    # Immediate retry fails fast without spawning again
    with pytest.raises(PortalUnavailable, match="cancelled"):
        session.grab()


def test_shell_ext_accelerator_format():
    assert shell_ext.accelerator(["control", "space"]) == "<Control>space"
    assert shell_ext.accelerator(["control", "shift", "escape"]) == "<Control><Shift>Escape"
    assert shell_ext.accelerator(["alt", "f4"]) == "<Alt>F4"


def test_wayland_window_origin_and_agent_desktop_shift(monkeypatch):
    monkeypatch.setattr(shell_ext, "available", lambda **_kw: True)
    monkeypatch.setattr(
        shell_ext,
        "list_windows",
        lambda: [
            {"pid": 42, "title": "Editor", "x": 100, "y": 200, "buffer_x": 80, "buffer_y": 170, "active": True},
        ],
    )
    assert atspi_mod.window_origin_wayland(42, "Editor") == (80, 170)
    assert atspi_mod.window_origin_wayland(999, "Missing") is None

    monkeypatch.setattr(ad_mod, "is_wayland", lambda: True)
    monkeypatch.setattr(ad_mod, "window_origin_wayland", lambda pid, title="", size=(0, 0): (80, 170) if pid == 42 else None)

    bridge = ad_mod.AgentDesktopBridge(fake=False)
    bridge.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(
        bridge,
        "list_windows",
        lambda: [
            {"id": "w1", "app_name": "Editor", "title": "Editor", "pid": 42, "is_focused": True},
            {"id": "w2", "app_name": "Ghost", "title": "Ghost", "pid": 999, "is_focused": False},
        ],
    )

    def _fake_run(args, **_kw):
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "Editor",
                    "tree": {
                        "role": "window",
                        "children": [
                            {
                                "ref_id": "@s:e1",
                                "role": "button",
                                "name": "Save",
                                "bounds": {"x": 10, "y": 20, "width": 50, "height": 20},
                                "states": ["enabled"],
                            }
                        ],
                    },
                },
            }
        return {"ok": False}

    monkeypatch.setattr(bridge, "_run_json", _fake_run)
    tbl = bridge.snapshot(pid=42, window_title="Editor")
    assert len(tbl) == 1
    el_known = tbl.get(1)
    assert el_known is not None and (el_known.x, el_known.y, el_known.width, el_known.height) == (90, 190, 50, 20)

    tbl_u = bridge.snapshot(pid=999, window_title="Ghost")
    el_unknown = tbl_u.get(1)
    assert el_unknown is not None and (el_unknown.width, el_unknown.height) == (0, 0)


def test_hotkeys_wayland_talk_stop_and_mouse(monkeypatch):
    events: list[str] = []
    mouse_hits: list[bool] = []
    captured: dict[str, object] = {}

    class _FakeGrabs:
        def __init__(self, on_key, on_mouse):
            captured["on_key"] = on_key
            captured["on_mouse"] = on_mouse
            self.grabs = []
            self.watching = False

        def start(self):
            return True

        def grab(self, name, combo):
            self.grabs.append((name, list(combo)))

        def watch_mouse(self, on):
            self.watching = on

        def stop(self):
            self.watching = False

    monkeypatch.setattr(hk_mod, "is_wayland", lambda: True)
    monkeypatch.setattr(hk_mod, "KeyGrabs", _FakeGrabs)

    ks = KillSwitch()
    mon = hk_mod.GlobalInputMonitor(
        killswitch=ks,
        talk_shortcut="ctrl+space",
        on_ptt_press=lambda: events.append("ptt_down"),
        on_ptt_release=lambda: events.append("ptt_up"),
        on_user_mouse=lambda clicked: mouse_hits.append(clicked),
    )
    assert mon.start() is True
    assert mon._grabs is not None
    assert ("talk", ["control", "space"]) in mon._grabs.grabs
    assert ("stop", ["control", "shift", "escape"]) in mon._grabs.grabs

    on_key = captured["on_key"]
    on_mouse = captured["on_mouse"]
    on_key("talk", True)
    on_key("talk", False)
    assert events == ["ptt_down", "ptt_up"]

    mon.watch_takeover = True
    assert mon._grabs.watching is True
    on_mouse(100, 100)
    on_mouse(140, 140)
    assert mouse_hits == [False]

    on_key("stop", True)
    assert ks.stopped is True
    mon.stop()


def test_portal_input_hidpi_scaling_and_warm_move(tmp_path):
    """Verify logical->stream coordinate scaling at 1.25x fractional HiDPI and fresh-session warm motion."""
    helper = tmp_path / "hidpi_portal.py"
    log_path = tmp_path / "moves.jsonl"
    helper.write_text(
        textwrap.dedent(
            f"""
            import json, sys
            sys.stdout.write(json.dumps({{"ok": True, "position": [0, 0], "size": [1024, 576], "stream_size": [1280, 720]}}) + "\\n")
            sys.stdout.flush()
            for line in sys.stdin:
                req = json.loads(line)
                if req["op"] == "move":
                    with open({str(log_path)!r}, "a", encoding="utf-8") as f:
                        f.write(json.dumps(req) + "\\n")
                sys.stdout.write(json.dumps({{"ok": True}}) + "\\n")
                sys.stdout.flush()
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    session = PortalSession(command=[sys.executable, str(helper)], start_timeout_s=5.0)
    try:
        inp = PortalInput(session=session)
        inp.move(200, 120)
        assert inp._warmed_gen == session.session_gen
        moves = [__import__("json").loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
        assert len(moves) == 2  # warm nudge + target move
        assert abs(moves[-1]["x"] - 250.0) < 0.01
        assert abs(moves[-1]["y"] - 150.0) < 0.01
    finally:
        session.close()


def test_portal_session_close_does_not_deadlock_during_pending_dialog(tmp_path):
    """Closing PortalSession while helper is waiting for user approval must return immediately."""
    import threading
    import time

    helper = tmp_path / "slow_portal.py"
    helper.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    session = PortalSession(command=[sys.executable, str(helper)], start_timeout_s=30.0)
    errors: list[Exception] = []

    def _bg():
        try:
            session.grab()
        except Exception as exc:
            errors.append(exc)

    t = threading.Thread(target=_bg, daemon=True)
    t.start()
    # Wait briefly until subprocess is spawned and waiting in _read()
    deadline = time.monotonic() + 3.0
    while session._starting_proc is None and time.monotonic() < deadline:
        time.sleep(0.02)
    t0 = time.perf_counter()
    session.close()
    dt = time.perf_counter() - t0
    t.join(timeout=2.0)
    assert dt < 1.5, f"close() blocked for {dt:.2f}s"
    assert not t.is_alive()
    assert errors and isinstance(errors[0], PortalUnavailable)
