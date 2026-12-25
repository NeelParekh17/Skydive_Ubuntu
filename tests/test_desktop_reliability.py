"""Regression tests for accessibility bounds, semantic dispatch, popups, modal dialogs, and auto-vision."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image

import skydive.brain.loop as loop
import skydive.ubuntu.apps as apps
import skydive.ubuntu.executor as executor
from skydive.brain.loop import BrainAgent, tree_needs_vision
from skydive.brain.prompt import build_turn_context
from skydive.commands import Command, Rejected, parse_line
from skydive.config import Config
from skydive.providers.fake import FakeProvider
from skydive.types import ElementTable, Frame, Mode, UIElement
from skydive.ubuntu.agent_desktop import ActionOutcome, AgentDesktopBridge


def _make_fake_xtest():
    events: list[tuple] = []

    class FakeXTest:
        available = True

        def move(self, x: int, y: int) -> None:
            events.append(("move", x, y))

        def button_down(self, btn: str = "left") -> None:
            events.append(("down", btn))

        def button_up(self, btn: str = "left") -> None:
            events.append(("up", btn))

        def key_down(self, k: str) -> bool:
            events.append(("kdown", k))
            return True

        def key_up(self, k: str) -> bool:
            events.append(("kup", k))
            return True

    return FakeXTest(), events


# ---- 1. AgentDesktopBridge snapshot: bounds, form labels, closed comboboxes, menus, multi-window ----


def test_snapshot_requests_bounds_window_id_static_labels_and_skips_closed_combo_list(monkeypatch):
    monkeypatch.setattr("skydive.ubuntu.agent_desktop.is_wayland", lambda: False)
    b = AgentDesktopBridge()
    b.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(
        b,
        "list_windows",
        lambda: [
            {"app_name": "obs", "pid": 42, "id": "win-main", "title": "OBS Main", "visible": True, "is_focused": False},
            {"app_name": "obs", "pid": 42, "id": "win-settings", "title": "Settings", "visible": True, "is_focused": True},
        ],
    )
    calls: list[list[str]] = []

    def fake_run_json(args: list[str], **_kw):
        calls.append(args)
        if args[0] == "list-surfaces":
            return {"ok": True, "data": {"surfaces": [{"id": "win-settings", "type": "window"}]}}
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "obs",
                    "complete": True,
                    "window": {"id": "win-settings", "title": "Settings"},
                    "tree": {
                        "role": "dialog",
                        "name": "Settings",
                        "children": [
                            {"role": "statictext", "name": "Configure audio devices"},
                            {
                                "role": "group",
                                "name": "Global Audio Devices",
                                "children": [
                                    {"role": "statictext", "name": "Desktop Audio:"},
                                    {
                                        "role": "combobox",
                                        "name": "Disabled",
                                        "ref_id": "@s1:e1",
                                        "bounds": {"x": 300.0, "y": 200.0, "width": 220.0, "height": 28.0},
                                        "available_actions": ["Click", "SetFocus"],
                                        "children": [
                                            {
                                                "role": "list",
                                                "ref_id": "@s1:e2",
                                                "bounds": {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0},
                                                "children": [
                                                    {
                                                        "role": "option",
                                                        "name": "Disabled",
                                                        "ref_id": "@s1:e3",
                                                        "bounds": {"x": 0.0, "y": 0.0, "width": 200.0, "height": 24.0},
                                                        "available_actions": ["Select"],
                                                    },
                                                    {
                                                        "role": "option",
                                                        "name": "Default",
                                                        "ref_id": "@s1:e4",
                                                        "bounds": {"x": 0.0, "y": 24.0, "width": 200.0, "height": 24.0},
                                                        "available_actions": ["Select"],
                                                    },
                                                ],
                                            }
                                        ],
                                    },
                                ],
                            },
                            {
                                "role": "group",
                                "name": "Scenes",
                                "children": [
                                    {
                                        "role": "button",
                                        "name": "Add",
                                        "description": "Add Scene",
                                        "ref_id": "@s1:e5",
                                        "bounds": {"x": 70.0, "y": 730.0, "width": 36.0, "height": 28.0},
                                        "available_actions": ["Click"],
                                    }
                                ],
                            },
                            {
                                "role": "group",
                                "name": "Sources",
                                "children": [
                                    {
                                        "role": "button",
                                        "name": "Add",
                                        "description": "Add Source",
                                        "ref_id": "@s1:e6",
                                        "bounds": {"x": 288.0, "y": 730.0, "width": 36.0, "height": 28.0},
                                        "available_actions": ["Click"],
                                    }
                                ],
                            },
                            {
                                "role": "option",
                                "name": "Audio",
                                "ref_id": "@s1:e7",
                                "bounds": {"x": 40.0, "y": 240.0, "width": 120.0, "height": 26.0},
                                "states": ["selected"],
                                "available_actions": ["Select", "SetFocus"],
                            },
                        ],
                    },
                },
            }
        return None

    monkeypatch.setattr(b, "_run_json", fake_run_json)
    table = b.snapshot(pid=42)

    snap_call = next(c for c in calls if c[0] == "snapshot")
    assert "--include-bounds" in snap_call
    assert "-i" not in snap_call
    assert "--window-id" in snap_call and "win-settings" in snap_call
    assert table.window_id == "win-settings"
    assert "Configure audio devices" in table.static_texts

    # Closed combobox ghost list + options must be skipped
    assert [e.ref_id for e in table.elements.values()] == ["@s1:e1", "@s1:e5", "@s1:e6", "@s1:e7"]

    # Sibling statictext "Desktop Audio:" paired onto combobox "Disabled"
    combo = table.get(1)
    assert combo is not None and combo.label == "Desktop Audio" and combo.title == "Disabled"
    assert combo.center == (410, 214)

    # Prompt formatting includes paired label, value, description, ancestor for duplicates, states, and coords
    prompt = table.format_for_prompt()
    assert 'Visible text: Configure audio devices' in prompt
    assert 'combobox "Desktop Audio" val="Disabled"' in prompt
    assert 'button "Add" (Add Scene)' in prompt
    assert 'button "Add" (Add Source)' in prompt
    assert 'option "Audio" [selected]' in prompt
    assert "@(306,744)" in prompt


def test_snapshot_merges_open_menu_surface_first_and_deduplicates(monkeypatch):
    b = AgentDesktopBridge()
    b.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(
        b,
        "list_windows",
        lambda: [{"app_name": "obs", "pid": 42, "id": "win-1", "title": "OBS", "visible": True, "is_focused": True}],
    )

    def fake_run_json(args: list[str], **_kw):
        if args[0] == "list-surfaces":
            return {"ok": True, "data": {"surfaces": [{"id": "win-1", "type": "window"}, {"id": "win-1", "type": "menu"}]}}
        if "--surface" in args and "menu" in args:
            return {
                "ok": True,
                "data": {
                    "app": "obs",
                    "tree": {
                        "role": "menu",
                        "children": [
                            {
                                "role": "menuitem",
                                "name": "Auto-Configuration Wizard",
                                "ref_id": "@m1:e1",
                                "bounds": {"x": 405.0, "y": 92.0, "width": 200.0, "height": 26.0},
                                "available_actions": ["Click"],
                            }
                        ],
                    },
                },
            }
        return {
            "ok": True,
            "data": {
                "app": "obs",
                "complete": True,
                "tree": {
                    "role": "window",
                    "name": "OBS",
                    "children": [
                        {
                            "role": "menuitem",
                            "name": "Auto-Configuration Wizard",
                            "ref_id": "@w1:e9",
                            "bounds": {"x": 405.0, "y": 92.0, "width": 200.0, "height": 26.0},
                            "available_actions": ["Click"],
                        },
                        {
                            "role": "button",
                            "name": "Settings",
                            "ref_id": "@w1:e10",
                            "bounds": {"x": 950.0, "y": 700.0, "width": 120.0, "height": 30.0},
                            "available_actions": ["Click"],
                        },
                    ],
                },
            },
        }

    monkeypatch.setattr(b, "_run_json", fake_run_json)
    table = b.snapshot(pid=42)
    assert table.has_open_menu is True
    assert len(table) == 2
    first = table.get(1)
    assert first is not None and first.title == "Auto-Configuration Wizard" and first.surface == "menu"
    assert "[in open menu]" in table.format_for_prompt()


# ---- 2. AgentDesktopBridge.perform_detailed: Select/Toggle dispatch & disposition parsing ----


def test_perform_uses_select_for_option_and_parses_delivery_uncertain(monkeypatch):
    b = AgentDesktopBridge()
    b.binary = "/usr/bin/agent-desktop"
    seen: list[list[str]] = []

    def fake_run(args: list[str], **_kw):
        seen.append(args)
        if args[0] == "select":
            return {"ok": True, "data": {"action": "select"}}
        if args[0] == "click":
            return {
                "ok": False,
                "error": {
                    "code": "TIMEOUT",
                    "message": "Operation exceeded its deadline",
                    "disposition": {"delivery": "delivery_uncertain", "retry": "unsafe"},
                },
            }
        return None

    monkeypatch.setattr(b, "_run_json", fake_run)

    # Option advertising Select (not Click) invokes `select` directly (e.g. OBS Settings -> Audio)
    opt = UIElement(id=5, role="option", title="Audio", actions=["Select", "SetFocus"], ref_id="@s1:e5")
    out_opt = b.perform_detailed(opt, "press")
    assert out_opt.ok is True
    assert seen[-1][:3] == ["select", "@s1:e5", "Audio"]

    # Button whose QMenu::exec() blocks AT-SPI returns uncertain=True (not stale, not not_delivered)
    btn = UIElement(id=20, role="button", title="Add", actions=["Click"], ref_id="@s1:e20")
    out_btn = b.perform_detailed(btn, "press")
    assert out_btn.ok is False and out_btn.uncertain is True and out_btn.stale is False


# ---- 3. UbuntuExecutor: never clicks (0,0), respects delivery_uncertain, real-bounds fallback ----


@pytest.mark.asyncio
async def test_executor_never_clicks_zero_zero_when_bounds_missing(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":1")
    fake_xtest, events = _make_fake_xtest()
    bridge = AgentDesktopBridge()
    bridge.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(
        bridge,
        "perform_detailed",
        lambda *_a, **_kw: ActionOutcome(ok=False, error="POLICY_DENIED: unsupported", code="POLICY_DENIED"),
    )

    ex = executor.UbuntuExecutor(capturer=None, atspi=None, agent_desktop=bridge)
    ex._xtest = fake_xtest
    monkeypatch.setattr(ex, "focus_work_window", lambda: True)
    monkeypatch.setattr(executor, "list_running_windows", lambda: [])
    monkeypatch.setattr(executor, "list_override_popups", lambda: [])

    el = UIElement(id=5, role="option", title="Audio", x=0, y=0, width=0, height=0, ref_id="@s1:e5")
    table = ElementTable(elements={5: el})
    cmd = parse_line("press #5", elements=table)
    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=1280, height=720), elements=table)

    assert not res.ok
    assert "no valid screen coordinates" in res.error
    assert res.needs_vision is True
    assert events == []  # ZERO pointer moves/clicks!


@pytest.mark.asyncio
async def test_executor_does_not_reclick_on_delivery_uncertain_when_popup_opened(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":1")
    fake_xtest, events = _make_fake_xtest()
    bridge = AgentDesktopBridge()
    bridge.binary = "/usr/bin/agent-desktop"

    popups_seq = [[], [(999, 288, 760, 220, 180)]]  # popup appears during perform_detailed
    monkeypatch.setattr(executor, "list_override_popups", lambda: popups_seq.pop(0) if popups_seq else [(999, 288, 760, 220, 180)])
    monkeypatch.setattr(executor, "list_running_windows", lambda: [])
    monkeypatch.setattr(
        bridge,
        "perform_detailed",
        lambda *_a, **_kw: ActionOutcome(ok=False, error="TIMEOUT: deadline", uncertain=True, code="TIMEOUT"),
    )
    monkeypatch.setattr(bridge, "list_surfaces", lambda _a: [])

    ex = executor.UbuntuExecutor(capturer=None, atspi=None, agent_desktop=bridge)
    ex._xtest = fake_xtest
    monkeypatch.setattr(ex, "focus_work_window", lambda: True)

    el = UIElement(id=20, role="button", title="Add", help_text="Add Source", x=288, y=732, width=35, height=27, ref_id="@s1:e20", app_name="obs")
    table = ElementTable(elements={20: el})
    cmd = parse_line("press #20", elements=table)
    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=1280, height=720), elements=table)

    assert res.ok is True
    assert "opened popup/dialog" in res.summary
    assert res.needs_vision is True
    assert events == []  # did NOT re-click and dismiss the newly opened QMenu!


@pytest.mark.asyncio
async def test_executor_falls_back_to_real_center_on_ambiguous_target(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":1")
    fake_xtest, events = _make_fake_xtest()
    bridge = AgentDesktopBridge()
    bridge.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(
        bridge,
        "perform_detailed",
        lambda *_a, **_kw: ActionOutcome(ok=False, error="AMBIGUOUS_TARGET: twin", code="AMBIGUOUS_TARGET"),
    )

    ex = executor.UbuntuExecutor(capturer=None, atspi=None, agent_desktop=bridge)
    ex._xtest = fake_xtest
    focused = []
    monkeypatch.setattr(ex, "focus_work_window", lambda: focused.append(True) or True)
    monkeypatch.setattr(ex, "screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(executor, "list_running_windows", lambda: [])
    monkeypatch.setattr(executor, "list_override_popups", lambda: [])

    el = UIElement(id=19, role="list", ancestor="Sources", x=284, y=539, width=211, height=189, ref_id="@s1:e19")
    table = ElementTable(elements={19: el})
    cmd = parse_line("focus #19", elements=table)
    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=1280, height=720), elements=table)

    assert res.ok is True
    assert focused == [True]
    assert events == [("move", 389, 633), ("down", "left"), ("up", "left")]
    assert "(389,633)" in res.summary
    assert res.duration_ms > 0


@pytest.mark.asyncio
async def test_inspect_captures_live_frame_when_tree_only_frame_has_no_jpeg():
    from skydive.ubuntu.capture import ScreenCapturer

    cap = ScreenCapturer(fake=True)
    ex = executor.UbuntuExecutor(capturer=cap, atspi=None, fake=True)
    cmd = parse_line("inspect 0 0 1280 720", width=1280, height=720)
    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=1280, height=720))
    assert res.ok is True and res.inspect_frame is not None and len(res.inspect_frame.jpeg) > 0


# ---- 4. Modal dialog focus handling ----


def test_switch_to_explains_modal_dialog_blocking_parent(monkeypatch):
    parent = apps.RunningWindow(10, 500, "OBS Main", "obs obs", "obs", active=False)
    modal = apps.RunningWindow(11, 500, "Auto-Configuration Wizard", "obs obs", "obs", active=True)
    monkeypatch.setattr(apps, "focus_window_x11", lambda _xid: False)
    monkeypatch.setattr(apps, "list_running_windows", lambda: [modal, parent])

    ok, msg = apps._switch_to(parent, dry_run=False)
    assert not ok
    assert "Auto-Configuration Wizard" in msg and "blocking" in msg


def test_focus_work_window_accepts_active_child_dialog_of_pinned_pid(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":1")
    parent = apps.RunningWindow(10, 500, "OBS Main", "obs obs", "obs", active=False)
    modal = apps.RunningWindow(11, 500, "Settings", "obs obs", "obs", active=True)
    monkeypatch.setattr(executor, "list_running_windows", lambda: [modal, parent])
    monkeypatch.setattr(executor, "focus_window_x11", lambda _xid: pytest.fail("should not steal focus from child dialog"))

    ex = executor.UbuntuExecutor(capturer=None, atspi=None)
    ex.pin_window(10)
    assert ex.focus_work_window() is True


# ---- 5. Grammar & prompt ----


def test_element_right_click_double_and_select_grammar():
    table = ElementTable(
        elements={
            1: UIElement(id=1, role="list", ancestor="Sources", enabled=True),
            2: UIElement(id=2, role="combobox", title="Disabled", enabled=True),
            3: UIElement(id=3, role="option", title="Audio", enabled=True),
            4: UIElement(id=4, role="button", title="Off", enabled=False),
        }
    )
    c1 = parse_line("click #1 right", elements=table)
    c2 = parse_line("rightclick #1", elements=table)
    c3 = parse_line("double #1", elements=table)
    c4 = parse_line('select #2 "Default"', elements=table)
    c5 = parse_line("select #3", elements=table)
    assert isinstance(c1, Command) and c1.verb == "el_right_click"
    assert isinstance(c2, Command) and c2.verb == "el_right_click"
    assert isinstance(c3, Command) and c3.verb == "el_double"
    assert isinstance(c4, Command) and c4.verb == "el_select" and c4.args["value"] == "Default"
    assert isinstance(c5, Command) and c5.verb == "el_select" and c5.args["value"] == "Audio"
    assert isinstance(parse_line("click #4 right", elements=table), Rejected)
    assert parse_line("Select the recording option next.", elements=table) is None


def test_prompt_indicates_tree_only_when_no_screenshot_attached():
    ctx = build_turn_context(
        task="configure audio",
        turn=1,
        frame=Frame(jpeg=b"", width=1280, height=720),
        mode=Mode.DRIVE,
        screen_read=True,
    )
    assert "accessibility tree only" in ctx
    assert "Screenshot: 1280x720" not in ctx


# ---- 6. Auto-vision escalation in BrainAgent loop ----


def test_tree_needs_vision_for_truncated_thin_or_unlabeled_trees():
    rich = ElementTable(
        elements={
            i: UIElement(id=i, role="button", title=f"Btn {i}", x=10 * i, y=10, width=50, height=25)
            for i in range(1, 6)
        }
    )
    assert tree_needs_vision(rich) is False

    truncated = ElementTable(elements=dict(rich.elements), truncated=True)
    assert tree_needs_vision(truncated) is True

    thin_dialog = ElementTable(elements={1: UIElement(id=1, role="button", title="Cancel")})
    assert tree_needs_vision(thin_dialog) is True

    unlabeled_combo = ElementTable(
        elements={
            **rich.elements,
            6: UIElement(id=6, role="combobox", title=""),
        }
    )
    assert tree_needs_vision(unlabeled_combo) is True


@pytest.mark.asyncio
async def test_loop_escalates_to_hybrid_vision_without_dropping_elements_or_blacklisting_thin_dialog(monkeypatch):
    class Recorder(FakeProvider):
        def __init__(self, script):
            super().__init__(script=script)
            self.turns: list[tuple[str, int]] = []

        async def stream(self, messages, *, images=(), max_tokens=700):
            self.turns.append((messages[-1].content, len(images)))
            async for ch in super().stream(messages, images=images, max_tokens=max_tokens):
                yield ch

    # Turn 1: thin dialog (only Cancel button) -> must attach screenshot AND keep #1 Cancel, NOT blacklist pid!
    # Turn 2: full window (5 buttons) -> back to fast tree-only (0 images)!
    obs_win = apps.RunningWindow(10, 777, "OBS", "obs obs", "obs", active=True)
    thin = ElementTable(
        elements={1: UIElement(id=1, role="button", title="Cancel", x=200, y=200, width=80, height=30, ref_id="@s1:e1")},
        app_name="obs",
        pid=777,
        static_texts=["Performing encoder test..."],
    )
    full = ElementTable(
        elements={
            i: UIElement(id=i, role="button", title=f"Action {i}", x=50 * i, y=50, width=40, height=25, ref_id=f"@s2:e{i}")
            for i in range(1, 6)
        },
        app_name="obs",
        pid=777,
    )
    snaps = [thin, full]

    class StubBridge:
        available = True

        def has_pid(self, pid: int) -> bool:
            return pid == 777

        def snapshot(self, **_kw):
            return snaps.pop(0) if snaps else full

    provider = Recorder(['wait 1\n', 'done "all good"\n'])
    agent = BrainAgent(Config(provider="fake:demo", decider="local", tree_first=True), provider=provider, fake=True)
    agent.fake = False
    agent.agent_desktop = StubBridge()
    monkeypatch.setattr(loop, "work_window", lambda app="": obs_win)
    monkeypatch.setattr(loop, "_work_app_name", lambda: "obs")
    monkeypatch.setattr(loop, "list_for_model", lambda **_kw: ["W1 obs (front)"])
    monkeypatch.setattr(loop, "list_override_popups", lambda: [])
    monkeypatch.setattr(loop, "can_skip_screen", lambda _t: False)
    monkeypatch.setattr(agent.executor, "focus_work_window", lambda: True)
    monkeypatch.setattr(agent.capturer, "thumbnail", lambda: Image.new("L", (64, 36), 0))
    monkeypatch.setattr(agent.capturer, "changed", lambda _a, _b: True)

    res = await agent.run("finish configuring obs", mode=Mode.DRIVE)
    assert res.ok is True
    assert len(provider.turns) == 2
    # Turn 1: hybrid Vision + Tree (1 screenshot AND #1 Cancel + static text!)
    assert provider.turns[0][1] == 1
    assert '#1 button "Cancel"' in provider.turns[0][0]
    assert "Performing encoder test..." in provider.turns[0][0]
    # PID was NOT permanently blacklisted!
    assert 777 not in agent._pixel_pids
    # Turn 2: healthy full tree returns to fast tree-only (0 screenshots)
    assert provider.turns[1][1] == 0
    assert '#1 button "Action 1"' in provider.turns[1][0]


@pytest.mark.asyncio
async def test_loop_escalates_when_screen_changes_but_tree_stays_unchanged(monkeypatch):
    """Catches AT-SPI-invisible popups like Qt QMenu::exec() opening on screen without changing the window tree."""

    class Recorder(FakeProvider):
        def __init__(self, script):
            super().__init__(script=script)
            self.images_per_turn: list[int] = []

        async def stream(self, messages, *, images=(), max_tokens=700):
            self.images_per_turn.append(len(images))
            async for ch in super().stream(messages, images=images, max_tokens=max_tokens):
                yield ch

    obs_win = apps.RunningWindow(10, 888, "OBS", "obs obs", "obs", active=True)
    stable_tree = ElementTable(
        elements={
            i: UIElement(id=i, role="button", title=f"Button {i}", x=50 * i, y=50, width=40, height=25, ref_id=f"@s:e{i}")
            for i in range(1, 6)
        },
        app_name="obs",
        pid=888,
    )

    class StubBridge:
        available = True

        def has_pid(self, pid: int) -> bool:
            return pid == 888

        def snapshot(self, **_kw):
            return stable_tree

    provider = Recorder(['press #1\n', 'done "saw popup"\n'])
    agent = BrainAgent(Config(provider="fake:demo", decider="local", tree_first=True), provider=provider, fake=True)
    agent.fake = False
    agent.agent_desktop = StubBridge()
    monkeypatch.setattr(loop, "work_window", lambda app="": obs_win)
    monkeypatch.setattr(loop, "_work_app_name", lambda: "obs")
    monkeypatch.setattr(loop, "list_for_model", lambda **_kw: ["W1 obs (front)"])
    monkeypatch.setattr(loop, "list_override_popups", lambda: [])
    monkeypatch.setattr(loop, "can_skip_screen", lambda _t: False)
    monkeypatch.setattr(agent.executor, "focus_work_window", lambda: True)

    async def fake_exec(cmd, **_kw):
        return SimpleNamespace(ok=True, summary="ok", error="", inspect_frame=None, duration_ms=1.0, needs_vision=False)

    monkeypatch.setattr(agent.executor, "execute", fake_exec)

    # Thumbnail visibly changes between Turn 1 and Turn 2, while tree stays identical!
    thumbs = [Image.new("L", (64, 36), 10), Image.new("L", (64, 36), 200), Image.new("L", (64, 36), 200)]
    monkeypatch.setattr(agent.capturer, "thumbnail", lambda: thumbs.pop(0) if thumbs else Image.new("L", (64, 36), 200))

    res = await agent.run("add source", mode=Mode.DRIVE)
    assert res.ok is True
    # Turn 1 was tree-only (0 images); Turn 2 saw screen changed + tree unchanged -> escalated to 1 screenshot!
    assert provider.images_per_turn == [0, 1]


def test_the_list_of_windows_is_read_again_only_when_they_changed(monkeypatch):
    from types import SimpleNamespace

    from skydive.ubuntu import agent_desktop as module

    b = AgentDesktopBridge()
    b.binary = "/usr/bin/agent-desktop"
    listed, xids = [], [7]
    window = {"app_name": "evince", "pid": 42, "id": "w1", "title": "A", "visible": True, "is_focused": True}
    monkeypatch.setattr(b, "list_windows", lambda: listed.append(1) or [window])
    monkeypatch.setattr(b, "list_surfaces", lambda _app: [])
    monkeypatch.setattr(b, "_run_json", lambda args, **_kw: {"ok": True, "data": {"app": "evince", "tree": {"role": "window"}}})
    monkeypatch.setattr(module, "list_running_windows", lambda: [SimpleNamespace(pid=42, xid=x) for x in xids])
    b.snapshot(pid=42, window_title="A")
    b.snapshot(pid=42, window_title="A")
    assert len(listed) == 1
    b.snapshot(pid=42, window_title="B")
    assert len(listed) == 2
    xids.append(8)  # a dialog
    b.snapshot(pid=42, window_title="B")
    b.snapshot(pid=42, window_title="B")
    assert len(listed) == 4
