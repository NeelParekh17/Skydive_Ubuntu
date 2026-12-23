"""Regression tests for faults found when the P0-P3 work was reviewed."""

import time
import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

import pytest
import websockets

from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.config import Config
from skydive.gui.app import SkydiveDesktopApp
from skydive.mcp.server import create_mcp_server
from skydive.providers.fake import FakeProvider
from skydive.server.ws import BrainWebSocketServer
from skydive.telemetry import Telemetry
from skydive.types import ElementTable, Mode, OverlayShape, UIElement
from skydive.ubuntu.apps import RunningWindow
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.cdp import CdpBridge, viewport_origin


class Script:
    """A model that answers with prepared turns and remembers what it was asked."""

    name = "fake:script"
    coordinate_space = "pixels"

    def __init__(self, *turns):
        self.turns, self.asked, self.timing = list(turns), [], FakeProvider().timing

    async def stream(self, messages, images=(), max_tokens=0):
        self.asked.append(messages[-1].content)
        turn = self.turns.pop(0) if self.turns else 'done "nothing left"\n'
        if callable(turn):
            turn = turn()
        for line in turn.splitlines(keepends=True):
            yield line
            await asyncio.sleep(0)


def _agent(*turns):
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False), fake=True)
    agent.provider = Script(*turns)
    return agent


async def test_press_5_is_an_ordinary_request_while_no_numbers_are_shown():
    agent = _agent('done "pressed five"\n')
    assert (await agent.run("press 5", mode=Mode.DRIVE)).steps_executed[0].startswith("press 5")  # the key 5
    assert (await agent.run("select the number 5", mode=Mode.DRIVE)).summary == "pressed five"


async def test_numbers_end_with_the_next_request():
    agent = _agent()
    await agent.run("show numbers", mode=Mode.BACKGROUND)
    assert agent._numbered_elements is not None
    await agent.run("scroll down", mode=Mode.DRIVE)
    assert agent._numbered_elements is None


async def test_undo_never_skips_over_a_step_that_cannot_be_undone():
    agent = _agent()
    await agent.execute_lines(['type "hello"', "press return"], mode=Mode.DRIVE)
    res = await agent.run("undo last step", mode=Mode.DRIVE)
    assert not res.ok and not agent.can_undo


async def test_undo_goes_to_the_window_of_the_step(monkeypatch):
    agent = _agent()
    agent._undo_stack.append(('type "a"', "press ctrl+z", 77))
    monkeypatch.setattr("skydive.brain.loop.list_running_windows", lambda: [])
    res = await agent.undo_last(mode=Mode.DRIVE)
    assert not res.ok and "closed" in res.summary

    pinned = []
    agent._undo_stack.append(('type "a"', "press ctrl+z", 77))
    monkeypatch.setattr("skydive.brain.loop.list_running_windows", lambda: [RunningWindow(77, 1, "t", "e", "Editor")])
    monkeypatch.setattr(agent.executor, "pin_window", pinned.append)
    assert (await agent.undo_last(mode=Mode.DRIVE)).ok and pinned == [77]
    await agent.execute_lines(["press a"], mode=Mode.DRIVE)
    assert pinned == [77, 0]


async def test_lines_after_a_failed_line_are_not_run():
    agent = _agent()
    res = await agent.execute_lines(["press #99", 'type "secret"', "press return"], mode=Mode.DRIVE)
    assert not res.ok
    assert [s.endswith("skipped") for s in res.steps_executed] == [False, True, True]


async def test_nothing_is_done_while_the_screen_is_locked(monkeypatch):
    agent = _agent('press a\n')
    agent.fake = False
    monkeypatch.setattr("skydive.brain.loop.screen_locked", lambda: True)
    for res in (await agent.run("write a letter", mode=Mode.DRIVE), await agent.execute_lines(["press a"], mode=Mode.DRIVE)):
        assert not res.ok and "locked" in res.summary
    assert not agent.provider.asked


async def test_a_correction_that_arrives_at_the_end_is_not_lost():
    agent = _agent('done "red"\n', 'done "blue"\n')
    real = agent._run_task

    async def run_then_steer(text, **kw):
        res = await real(text, **kw)
        if text == "pick the red one":
            agent.steer("no, the blue one")
        return res

    agent._run_task = run_then_steer
    res = await agent.run("pick the red one", mode=Mode.DRIVE)
    assert res.summary == "blue" and not agent._steer_queue


def test_runs_started_in_the_same_second_have_their_own_files(tmp_path):
    assert Telemetry(directory=tmp_path).path != Telemetry(directory=tmp_path).path


def _window(title, **kw):
    box = {"x": 100, "y": 50, "width": 925, "height": 1037} | kw
    return RunningWindow(1, 5, title, "google-chrome", "Google Chrome", box["x"], box["y"], box["width"], box["height"], True)


def test_page_positions_become_screen_positions():
    assert viewport_origin(_window("t"), 925, 950, 1.0) == (100, 137)
    assert viewport_origin(_window("t"), 500, 950, 1.0) is None  # a side panel: better none than a wrong place


async def test_browser_bridge_reads_the_tab_that_the_window_shows(monkeypatch):
    bridge = CdpBridge()
    pages = [{"type": "page", "title": t, "url": "u", "webSocketDebuggerUrl": t} for t in ("Mail", "News", "News today")]

    async def targets():
        return pages

    monkeypatch.setattr(bridge, "_list_targets", targets)
    assert (await bridge._active_target(_window("News today - Google Chrome")))["title"] == "News today"
    assert await bridge._active_target(_window("Bank - Google Chrome")) is None


async def test_mcp_numbers_keep_their_meaning_after_the_screen_changes(monkeypatch):
    mcp = create_mcp_server(Config(provider="fake:demo"), fake=True)
    first = UIElement(id=1, role="push-button", title="Save", x=1, y=1, width=9, height=9)
    later = UIElement(id=1, role="push-button", title="Delete", x=1, y=1, width=9, height=9)
    tables = [ElementTable(elements={1: first}), ElementTable(elements={1: later})]
    monkeypatch.setattr("skydive.ubuntu.atspi.AtspiBridge.snapshot", lambda *_a, **_k: tables.pop(0))
    await mcp.call_tool("skydive_observe", {"include_screenshot": False})
    res = str(await mcp.call_tool("skydive_act", {"commands": ["press #1"], "mode": "dry-run"}))
    assert "Save" in res and "Delete" not in res


async def test_websocket_reads_confirmations_and_stop_while_a_task_runs():
    server = BrainWebSocketServer(Config(provider="fake:demo"), fake=True)

    async def recv(ws, kind):
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if msg["type"] == kind:
                return msg

    async with websockets.serve(server._handle_client, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
            await ws.send(json.dumps({"type": "session.create"}))
            await recv(ws, "session.created")
            for approved in (True, False):
                server.agent.provider = Script('click 10 10 "Delete everything"\n', 'done "finished"\n', 'done "finished"\n')
                await ws.send(json.dumps({"type": "task.run", "text": "delete it", "mode": "drive"}))
                question = await recv(ws, "confirm.request")
                await ws.send(json.dumps({"type": "confirm.reply", "id": question["id"], "approved": approved}))
                res = await recv(ws, "task.result")
                assert ("CANCELLED" in str(res["steps"])) is not approved
            server.agent.provider = Script('click 10 10 "Delete everything"\n')
            await ws.send(json.dumps({"type": "task.run", "text": "delete it", "mode": "drive"}))
            await recv(ws, "confirm.request")
        for _ in range(100):  # the client has gone: its task must end
            if not server._busy:
                break
            await asyncio.sleep(0.02)
        assert not server._busy


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = SkydiveDesktopApp(Config(provider="fake:demo", speak_replies=False, hands_free=False), fake=True)
    yield app
    with suppress(Exception):
        app.quit()


def test_typing_in_the_main_window_corrects_the_running_task(app):
    win = app.main_window
    app._running = True
    win._active_bubble = win._active_bubble or __import__("skydive.gui.main_window", fromlist=["x"]).MessageBubble("assistant", "…")
    win.set_running(True)
    assert not win.btn_send.isHidden() and not win.btn_stop.isHidden()
    win.txt_input.setPlainText("use the second one")
    win._send_clicked()
    assert list(app.agent._steer_queue) == ["use the second one"] and not win.txt_input.toPlainText()

    app._chatting = True  # a chat answer cannot be corrected: the text stays in the box
    win.txt_input.setPlainText("and this")
    win._send_clicked()
    assert len(app.agent._steer_queue) == 1 and win.txt_input.toPlainText() == "and this"


def test_overlay_is_blank_but_stays_open_during_a_screenshot(app):
    ov = app.overlay
    ov.add_shape(OverlayShape(kind="box", x=10, y=10, w=80, h=60, keep=True))
    drawn = ov.grab().toImage()
    ov.set_capture_hidden(True)
    blank = ov.grab().toImage()
    ov.set_capture_hidden(False)
    assert ov.isVisible() and drawn != blank and ov.grab().toImage() != blank


def test_microphone_is_muted_during_speech_unless_it_knows_what_is_played(app, monkeypatch):
    made = {}

    class Listener:
        echo_cancel_sink = ""

        def __init__(self, **kw):
            made.update(kw)

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr("skydive.gui.app.HandsFreeListener", Listener)
    monkeypatch.setattr("skydive.gui.app.get_stt", lambda *_a: None)
    monkeypatch.setattr("skydive.gui.app.StopSpotter", Listener)
    monkeypatch.setattr(type(app.speaker), "speaking", property(lambda _s: True))
    app.config.barge_in = True
    monkeypatch.setattr("skydive.gui.app.playback_command", lambda: None)
    app._start_listener()
    assert made["is_muted"]()
    monkeypatch.setattr("skydive.gui.app.playback_command", lambda: ["parecord"])
    app._start_listener()
    assert not made["is_muted"]()
    app.config.barge_in = False  # then only the listener for "stop" hears the user
    app._start_listener()
    assert made["is_muted"]()


async def test_confirm_callback_still_runs_for_risky_lines():
    agent = BrainAgent(Config(provider="fake:demo"), fake=True)
    asked = []

    async def confirm(cmd, _verdict):
        asked.append(cmd.raw)
        return False

    res = await agent.execute_lines(['click 5 5 "Delete account"'], mode=Mode.DRIVE, callbacks=RunCallbacks(on_confirm=confirm))
    assert asked and not res.ok


def test_open_it_does_not_start_an_app_that_has_it_in_its_name(monkeypatch):
    from skydive.ubuntu import apps

    found = [apps.DesktopApp(n, "", "x", n, Path("x")) for n in ("AriaBC Websites", "Text Editor")]
    monkeypatch.setattr(apps, "scan_desktop_apps", lambda: found)
    assert apps.resolve_desktop_app("it") is None and apps.resolve_desktop_app("sites") is None
    assert apps.resolve_desktop_app("editor").name == "Text Editor"


def test_positions_count_from_the_visible_window_in_gtk4_and_from_the_shadow_in_gtk3(monkeypatch):
    from skydive.ubuntu import atspi

    win = {"pid": 4, "title": "Doc - Editor", "x": 100, "y": 50, "width": 700, "height": 520, "buffer_x": 80, "buffer_y": 30, "active": True}
    other = win | {"title": "Other", "x": 900, "buffer_x": 880}
    monkeypatch.setattr(atspi.shell_ext, "available", lambda: True)
    monkeypatch.setattr(atspi.shell_ext, "list_windows", lambda: [other, win])
    assert atspi.window_origin_wayland(4, "Doc", (700, 520)) == (100, 50)
    assert atspi.window_origin_wayland(4, "Doc", (740, 560)) == (80, 30)
    assert atspi.window_origin_wayland(4, "Other", (700, 520)) == (900, 50)


def test_positions_in_qt_count_from_below_its_title_bar(monkeypatch):
    """OBS: "Stop Recording" was placed 30 pixels too high, where "Start Streaming" is."""
    from skydive.ubuntu import atspi

    qt64 = {"pid": 4, "title": "A", "x": 0, "y": 32, "width": 426, "height": 253, "buffer_x": 0, "buffer_y": 32, "active": True}
    newer = {"pid": 5, "title": "B", "x": 0, "y": 32, "width": 422, "height": 260, "buffer_x": -10, "buffer_y": 22, "active": True}
    monkeypatch.setattr(atspi.shell_ext, "available", lambda: True)
    monkeypatch.setattr(atspi.shell_ext, "list_windows", lambda: [qt64, newer])
    assert atspi.window_origin_wayland(4, "A", (420, 220)) == (3, 62)
    assert atspi.window_origin_wayland(5, "B", (420, 220)) == (1, 71)


def _dark_button(draw_sign, fill=40):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 360), (fill, fill, fill))
    draw_sign(ImageDraw.Draw(img))
    return img


def test_another_small_button_in_a_dark_window_is_noticed(monkeypatch):
    """A notification went away and its x had become Firefox's +: hardly any pixel changed, and a new tab opened."""
    import io

    from skydive.types import Frame
    from skydive.ubuntu.capture import ScreenCapturer

    def cross(d):
        d.line((312, 172, 328, 188), fill=(210, 210, 210), width=2)
        d.line((328, 172, 312, 188), fill=(210, 210, 210), width=2)

    def plus(d):
        d.line((320, 170, 320, 190), fill=(210, 210, 210), width=2)
        d.line((310, 180, 330, 180), fill=(210, 210, 210), width=2)

    buf = io.BytesIO()
    _dark_button(cross).save(buf, "JPEG", quality=75)
    frame = Frame(jpeg=buf.getvalue(), width=640, height=360, screen_x=0, screen_y=0, screen_width=640, screen_height=360)
    area = (0, 0, 640, 360)
    assert not ScreenCapturer.patch_changed(frame, 320, 180, _dark_button(cross), area)
    assert not ScreenCapturer.patch_changed(frame, 320, 180, _dark_button(cross, fill=52), area)  # the mouse is over it
    assert ScreenCapturer.patch_changed(frame, 320, 180, _dark_button(plus), area)
    assert ScreenCapturer.patch_changed(frame, 320, 180, _dark_button(lambda d: None), area)

    from skydive.ubuntu.atspi import AtspiBridge
    from skydive.ubuntu.executor import UbuntuExecutor

    executor = UbuntuExecutor(capturer=ScreenCapturer(fake=True), atspi=AtspiBridge(fake=True), fake=True)
    assert executor._target_changed(frame, 320, 180, _dark_button(plus), area)
    assert not executor._target_changed(frame, 322, 180, _dark_button(plus), area)  # a video: refused only once


def test_switches_get_a_real_click_in_drive_mode():
    from types import SimpleNamespace

    from skydive.types import Mode, UIElement
    from skydive.ubuntu.atspi import AtspiBridge
    from skydive.ubuntu.capture import ScreenCapturer
    from skydive.ubuntu.executor import UbuntuExecutor

    executor = UbuntuExecutor(capturer=ScreenCapturer(fake=True), atspi=AtspiBridge(fake=True), fake=True)
    executor.fake, executor._xtest = False, SimpleNamespace(available=True)
    executor.screen_size = lambda: (1920, 1080)

    def needs(mode=Mode.DRIVE, **kw):
        return executor._needs_real_click(UIElement(**{"id": 1, "role": "checkbox", "x": 900, "y": 600, "width": 200, "height": 25} | kw), mode)

    assert needs() and needs(role="toggle button")
    assert not needs(mode=Mode.BACKGROUND) and not needs(role="button")
    assert not needs(width=1, height=1) and not needs(ref_id="cdp:4")


def test_button_inside_a_button_is_listed_once():
    from skydive.ubuntu.atspi import _drop_wrappers

    outer = {"id": 1, "title": "Menu", "path": [0, 1], "actions": []}
    inner = {"id": 2, "title": "Menu", "path": [0, 1, 0], "actions": ["click"]}
    beside = {"id": 3, "title": "Menu", "path": [0, 2], "actions": ["click"]}
    assert [(e["id"], e["path"]) for e in _drop_wrappers([outer, inner, beside])] == [(1, [0, 1, 0]), (2, [0, 2])]


async def test_stop_ends_a_wait():
    agent = _agent()
    asyncio.get_running_loop().call_later(0.2, agent.killswitch.trigger, "stop")
    start = asyncio.get_running_loop().time()
    await agent.execute_lines(["wait 5000"], mode=Mode.DRIVE)
    assert asyncio.get_running_loop().time() - start < 1


async def test_words_without_a_command_never_count_as_done():
    agent = _agent(*["I will do that for you now."] * 5)
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert not res.ok and "stopped without finishing" in res.summary and len(agent.provider.asked) == 3
    agent = _agent("I will do that for you now.\n", 'press a\n', 'done "sorted"\n')
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert res.ok and res.summary == "sorted" and "NOTHING was done" in agent.provider.asked[1]


def test_a_script_over_several_lines_is_one_command():
    from skydive.commands import parse_all

    script = """python3 - <<'EOF'\nrows = ["a b", 'c']\nprint(f"{rows}\\n")\nEOF"""
    parsed = parse_all(f'run "{script}"\nclick 5 5 "OK"\n', width=9, height=9)
    assert [c.verb for c in parsed] == ["run", "click"] and parsed[0].args["text"] == script
    parsed = parse_all('type "Dear Asha,\nsee you\\nsoon"\ndone "x"\n')
    assert [c.args["text"] for c in parsed] == ["Dear Asha,\nsee you\nsoon", "x"]
    parsed = parse_all('run "ls\ndone "x"\n')  # only a forgotten quote
    assert [getattr(c, "verb", "rejected") for c in parsed] == ["rejected", "done"]


async def test_chatgpt_commands_after_a_first_remark_are_kept(tmp_path):
    from skydive.providers.codex import CodexProvider
    from skydive.types import Message

    out = [{"type": "item.completed", "item": {"type": "agent_message", "text": t}} for t in ("I will look.", "press a", 'press a\ndone "ok"', "That is all.")]
    fake = tmp_path / "codex"
    lines = "\n".join(f"echo '{json.dumps(o)}'" for o in out)
    fake.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {tmp_path}/args\ncat > {tmp_path}/asked\n{lines}\n')
    fake.chmod(0o755)
    prov = CodexProvider(binary=str(fake))
    reply = "".join([c async for c in prov.stream([Message("system", "RULES: command lines only"), Message("user", "go")])])
    assert reply == 'press a\ndone "ok"'  # a draft of the same commands must not run as well
    assert "features.shell_tool=false" in (tmp_path / "args").read_text()  # it may plan, not act by itself
    assert "RULES" not in (tmp_path / "asked").read_text() and "go" in (tmp_path / "asked").read_text()


def test_unanswered_screen_question_says_so(capfd):
    from skydive.ubuntu.portal import PortalSession, PortalUnavailable

    with pytest.raises(PortalUnavailable, match="nobody answered"):
        PortalSession(command=["sleep", "30"], start_timeout_s=0.3).grab()


async def test_done_after_several_unseen_actions_needs_a_look():
    from PIL import Image

    agent = _agent()
    black, white = Image.new("L", (64, 36)), Image.new("L", (64, 36), 255)
    agent.capturer.thumbnail = lambda: white
    assert "not been seen" in await agent._unverified(["press", "double", "press"], black, turn=4)
    assert not await agent._unverified(["press"], black, turn=4)
    assert not await agent._unverified(["click", "press"], black, turn=1)  # short commands stay fast


def test_wait_2_means_seconds():
    from skydive.commands import parse_line

    assert parse_line("wait 2").args["ms"] == 2000 and parse_line("wait 250").args["ms"] == 250


def test_typing_over_a_selection_that_is_still_appearing_is_seen():
    from PIL import Image, ImageDraw

    from skydive.ubuntu.executor import UbuntuExecutor

    def shot(fill, text=""):
        img = Image.new("RGB", (400, 100), "white")
        ImageDraw.Draw(img).rectangle([50, 30, 120, 50], fill=fill)
        ImageDraw.Draw(img).text((54, 34), text, fill="black")
        return img

    before, selected = shot("white", "desk"), shot("#7090ff", "desk")
    shots = [before, selected, selected]
    cap = type("Cap", (ScreenCapturer,), {"grab": lambda self: shots.pop(0) if len(shots) > 1 or not typed else shot("white", "lamp")})(fake=True)
    typed: list[str] = []
    ex = UbuntuExecutor(capturer=cap, atspi=None, fake=True)
    ex._type_text_drive = lambda text: (typed.append(text) or shots.clear() or shots.append(None) or True, "")
    assert ex._type_and_check("lamp")[0] and typed[0] == "lamp"


def test_a_short_word_next_to_a_blinking_caret_is_seen():
    from PIL import Image, ImageDraw

    off = Image.new("RGB", (400, 100), "white")
    on, typed = off.copy(), off.copy()
    ImageDraw.Draw(on).line([60, 30, 60, 48], fill="black", width=2)
    ImageDraw.Draw(typed).text((60, 34), "Iyer", fill="black")
    assert ScreenCapturer.text_appeared(on, off, typed)
    assert not ScreenCapturer.text_appeared(on, off, on)  # only the caret


async def test_giving_up_midway_is_questioned_once():
    agent = _agent('press a\n', 'done "FAILED: cannot"\n', 'press b\n', 'done "sorted"\n')
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert res.ok and res.summary == "sorted" and "try another way" in agent.provider.asked[2]
    agent = _agent('press a\n', 'done "FAILED: cannot"\n', 'done "FAILED: really cannot"\n')
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert not res.ok and res.summary == "really cannot"


async def test_plain_words_for_giving_up_are_a_failure():
    agent = _agent('done "I can’t access the Files app right now."\n')
    assert not (await agent.run("sort out the red list", mode=Mode.DRIVE)).ok
    agent = _agent('done "Cancelled the meeting"\n')
    assert (await agent.run("sort out the red list", mode=Mode.DRIVE)).ok


async def test_run_cannot_steer_the_desktop_around_the_gate():
    from skydive.commands import parse_line
    from skydive.safety.gate import SafetyGate

    async def decide(shell):
        return (await SafetyGate(confirmations=False).evaluate(parse_line(f'run "{shell}"'), mode=Mode.DRIVE)).decision

    for shell in ("agent-desktop click @s:e1", "ls && xdotool key Return", "sudo ydotool click 1", "/usr/bin/xdotool type x"):
        assert await decide(shell) == "deny", shell
    for shell in ("apt show xdotool", "ls ~/agent-desktop", "git log --grep agent-desktop"):
        assert await decide(shell) != "deny", shell


def test_delegate_takes_the_folder_named_last():
    from skydive.coding import delegate_line

    line = delegate_line("ask Antigravity to fix the bug in calc.py so that add works in the proj folder")
    assert line == 'delegate "agy" "fix the bug in calc.py so that add works" in "proj"'
    assert delegate_line("Tell Claude to write tests for login in my REA project.") == 'delegate "claude" "write tests for login" in "REA"'


def test_a_box_that_is_not_ticked_says_so():
    from skydive.types import UIElement as El

    assert "[not checked]" in El(id=1, role="check-box", title="Terms", checked=False).to_prompt_line()
    assert "checked" not in El(id=1, role="push-button", title="OK", checked=False).to_prompt_line()


def _capturer_with_overlay(monkeypatch, *, drawn: bool, back_s: float):
    from PIL import Image, ImageDraw

    from skydive.ubuntu import capture

    monkeypatch.setattr(capture, "OVERLAY_BACK_S", back_s)
    cap, calls = capture.ScreenCapturer(fake=True), []
    page = Image.new("RGB", (400, 300), "white")
    marked = page.copy()
    ImageDraw.Draw(marked).rectangle([10, 10, 60, 60], fill="orange")

    def hide(hidden):
        calls.append((hidden, time.monotonic()))
        return drawn

    def grab():  # the desktop needs a moment to remove it
        gone = calls and calls[-1][0] and time.monotonic() - calls[-1][1] > 0.04
        return page if gone or not drawn else marked

    cap.hide_own_windows, cap.grab = hide, grab
    return cap, calls, page


def test_the_screenshot_waits_until_the_desktop_has_removed_the_overlay(monkeypatch):
    cap, calls, page = _capturer_with_overlay(monkeypatch, drawn=True, back_s=0.1)
    with cap.clean(), cap.clean():
        assert cap.grab() is page
        assert time.monotonic() - calls[0][1] < 0.11  # no longer than it takes
    with cap.clean():
        assert cap.grab() is page
    assert [hidden for hidden, _ in calls] == [True]  # it stays away for the next picture
    time.sleep(0.2)
    assert [hidden for hidden, _ in calls] == [True, False]
    with cap.clean():
        assert cap.grab() is page
    time.sleep(0.2)
    assert [hidden for hidden, _ in calls] == [True, False, True, False]


def test_the_screenshot_does_not_wait_if_nothing_is_drawn(monkeypatch):
    cap, calls, _ = _capturer_with_overlay(monkeypatch, drawn=False, back_s=0.1)
    for _ in range(2):  # something may have been drawn in between, so it asks every time
        t0 = time.monotonic()
        with cap.clean():
            pass
        assert time.monotonic() - t0 < 0.03
    assert [hidden for hidden, _ in calls] == [True, True]


def test_overlay_says_whether_anything_is_drawn(app):
    assert app._hide_overlay_for_capture(True) is False
    app._hide_overlay_for_capture(False)
    app._ui_overlay_shape(OverlayShape(kind="box", x=1, y=1, w=50, h=50, keep=True))
    assert app._hide_overlay_for_capture(True) is True
    app._hide_overlay_for_capture(False)


def test_overlay_process_that_hangs_is_killed():
    import subprocess
    import sys

    from skydive.overlay_client import OverlayClient

    client = OverlayClient()
    proc = client._proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE, text=True)
    wait = proc.wait
    proc.wait = lambda timeout=None: wait(0.1 if timeout else None)
    client.close()
    assert proc.poll() is not None and client._proc is None


async def test_confirmation_shows_the_place_when_the_turn_had_no_screenshot():
    from skydive.types import ElementTable, Frame, UIElement

    agent = _agent()
    button = UIElement(id=1, role="push button", title="Delete account", x=200, y=200, width=120, height=40)
    asked = []

    async def confirm(cmd, verdict):
        asked.append(verdict)
        return False

    frame = Frame(jpeg=b"", width=1280, height=720, screen_width=1280, screen_height=720)
    agent.safety.confirmations = True
    agent.capturer.latest = lambda: frame
    await agent.execute_lines(
        ["press #1"], mode=Mode.DRIVE, elements=ElementTable(elements={1: button}), callbacks=RunCallbacks(on_confirm=confirm)
    )
    assert asked and asked[0].preview


async def test_background_picture_shows_the_page_that_the_numbers_belong_to(monkeypatch):
    import base64
    import io

    import websockets
    from PIL import Image

    from skydive.ubuntu.cdp import CdpBridge

    cdp, opened = CdpBridge(), []

    async def targets():
        return [{"type": "page", "title": t, "webSocketDebuggerUrl": f"ws://{t}"} for t in ("A", "B")]

    async def evaluate(url, js, timeout=3.0):
        return {"title": "B", "dpr": 1, "inner_w": 1000, "inner_h": 600, "items": [{"role": "button", "name": "Go", "x": 10, "y": 20, "w": 30, "h": 40}]}

    class Page:
        def __init__(self, url, **kw):
            opened.append(url)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def send(self, msg):
            pass

        async def recv(self):
            buf = io.BytesIO()
            Image.new("RGB", (2000, 1200)).save(buf, "JPEG")
            return json.dumps({"id": 1, "result": {"data": base64.b64encode(buf.getvalue()).decode()}})

    cdp._list_targets, cdp._eval = targets, evaluate
    monkeypatch.setattr(websockets, "connect", Page)
    win = _window("B - Google Chrome", x=100, y=50, width=1000, height=700)
    el = (await cdp.snapshot(window=win)).elements[1]
    frame = await cdp.capture_frame()
    assert opened == ["ws://B"] and cdp._last_ws_url == "ws://B"
    # The same spot in both: 10,20 in the page is 12.8,25.6 in a picture 1280 wide
    assert frame.from_screen_coords(el.x, el.y) == (13, 26)
    cdp._list_targets = lambda: _none()
    await cdp.snapshot(window=win)
    assert await cdp.capture_frame() is None  # never an old page


async def _none():
    return []


async def test_no_spelling_of_a_desktop_tool_passes_the_gate():
    from skydive.commands import Command
    from skydive.safety.gate import SafetyGate

    async def decide(shell):
        return (await SafetyGate(confirmations=False).evaluate(Command("run", {"text": shell}, shell, 0), mode=Mode.DRIVE)).decision

    for shell in (
        "bash -c 'xdotool key Return'", "sh -c 'agent-desktop click @s:e1'", "xdo''tool key Return", 'x"do"tool key a',
        "eval 'xdotool key Return'", "timeout -k 1 5 xdotool key Return", "echo 'xdotool key a' | bash", "echo $(xdotool key a)",
        "X=xdotool; $X key a", "ls | xargs xdotool key", "if true; then wtype a; fi", "python3 -c \"import os; os.system('xdotool key a')\"",
        "gdbus call --session --dest org.skydive.Shell --object-path /x --method org.skydive.Shell.FocusWindow 1",
    ):  # fmt: skip
        assert await decide(shell) == "deny", shell
    for shell in ("which xdotool", "command -v xdotool", "sudo apt install xdotool", "grep -rn 'xdotool' . | head", "pip install agent-desktop",
                  "git commit -m 'drop xdotool'", "python3 test_xdotool.py", "dpkg -l | grep xdotool"):  # fmt: skip
        assert await decide(shell) != "deny", shell


def test_delegate_prompt_over_several_lines():
    from skydive.commands import parse_all

    (cmd,) = parse_all('delegate "claude" "fix the first bug\nthen say "ok"\nand stop" in "my proj"\n')
    assert cmd.args == {"agent": "claude", "text": 'fix the first bug\nthen say "ok"\nand stop', "folder": "my proj"}


async def test_mcp_does_not_read_a_protected_window(monkeypatch):
    from skydive.brain import loop
    from skydive.config import Config
    from skydive.types import ElementTable, UIElement

    agent = loop.BrainAgent(Config(provider="fake:demo"), fake=True)
    agent.fake = False
    agent.agent_desktop.binary = None
    agent.atspi.snapshot = lambda **kw: ElementTable(elements={1: UIElement(id=1, role="label", title="bank pin")}, app_name="x")
    monkeypatch.setattr(loop, "work_window", lambda: replace(_window("Passwords"), app_name="KeePassXC"))
    els, why = await agent.read_window()
    assert len(els) == 0 and "KeePassXC" in why
    monkeypatch.setattr(loop, "work_window", lambda: replace(_window("Notes"), app_name="Notes"))
    els, why = await agent.read_window()
    assert len(els) == 1 and not why
    assert (await agent.read_window(app="KeePassXC"))[1]


def test_suite_and_starter_workflows_are_part_of_the_package():
    import fnmatch
    import tomllib
    from pathlib import Path

    import skydive
    from skydive.osworld_eval import DEFAULT_SUITE_PATH

    root = Path(skydive.__file__).parent
    patterns = tomllib.loads((root.parent.parent / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["skydive"]
    files = [DEFAULT_SUITE_PATH, *(root / "starter_workflows").glob("*.json")]
    assert len(files) >= 5
    for f in files:
        assert f.is_file() and any(fnmatch.fnmatch(str(f.relative_to(root)), p) for p in patterns), f


def test_compact_bar_can_send_a_correction_but_not_during_chat(app):
    bar = app.popover
    bar.set_running(True)
    assert not bar.btn_run.isHidden()
    bar.set_running(True, can_steer=False)
    assert bar.btn_run.isHidden()
    bar.set_running(False)


def test_a_task_from_elsewhere_can_be_corrected_in_the_main_window(app, monkeypatch):
    sent = []
    win = app.main_window
    win._mode_key = "drive"
    win._on_submit_agent = lambda text, mode: sent.append(text)
    win._active_bubble = None
    win.set_running(True)
    assert win.submit_user_message("only the first three") and sent == ["only the first three"]
    win.on_finished(True, "ok", "Finished the first three")
    assert win.current_thread.messages[-1].content == "Finished the first three"


def test_text_is_kept_when_the_privacy_notice_is_declined(app, monkeypatch):
    app.fake = False
    monkeypatch.setattr(app, "_ensure_consent", lambda: False)
    app.popover.txt_ask.setText("book a table")
    app.popover._submit_clicked()
    assert app.popover.txt_ask.text() == "book a table"
    assert app.submit_chat("hi", [], False) is False


def test_stop_hint_names_the_key_that_works(app, monkeypatch):
    from skydive.gui import main_window

    monkeypatch.setattr(main_window, "stop_shortcut", lambda: "Ctrl+Shift+Esc")
    app.main_window._update_hint()
    assert "Ctrl+Shift+Esc to stop" in app.main_window.lbl_hint.text()


async def test_websocket_sends_the_result_after_the_last_step():
    from skydive.config import Config
    from skydive.server.ws import BrainWebSocketServer
    from skydive.types import TaskStep

    server = BrainWebSocketServer(Config(provider="fake:demo"), fake=True)
    real = server.agent.run

    async def run(text, mode, callbacks):
        res = await real(text, mode=mode)
        for i in range(50):
            callbacks.on_step(TaskStep(command=f"wait {i}", status="done"))
        return res

    server.agent.run = run
    got = []

    class Client:
        async def send(self, raw):
            await asyncio.sleep(0)
            got.append(json.loads(raw))

        async def __aiter__(self):
            yield json.dumps({"type": "session.create"})
            yield json.dumps({"type": "task.run", "text": "show me", "mode": "dry-run"})
            for _ in range(500):
                await asyncio.sleep(0.01)
                if got and got[-1]["type"] == "task.result":
                    return

    await server._handle_client(Client())
    steps = [m["command"] for m in got if m["type"] == "step"]
    assert steps[-50:] == [f"wait {i}" for i in range(50)] and got[-1]["type"] == "task.result"


async def test_a_captcha_is_left_to_the_user():
    agent = _agent("press a\n", 'done "FAILED: the page asks for a CAPTCHA"\n', 'done "went around it"\n')
    res = await agent.run("check the booking", mode=Mode.DRIVE)
    assert not res.ok and "CAPTCHA" in res.summary  # not told to try another way


@pytest.mark.parametrize(
    ("os_release", "supported"),
    [
        ('NAME="Ubuntu"\nVERSION_ID="22.04"\nID=ubuntu\nUBUNTU_CODENAME=jammy\n', False),
        ('VERSION_ID="23.10"\nID=ubuntu\n', False),
        ('VERSION_ID="24.04"\nID=ubuntu\nUBUNTU_CODENAME=noble\n', True),
        ('VERSION_ID="26.04"\nID=ubuntu\n', True),
        ('ID=linuxmint\nVERSION_ID="21.3"\nUBUNTU_CODENAME=jammy\n', False),
        ('ID=linuxmint\nVERSION_ID="22"\nUBUNTU_CODENAME=noble\n', True),
        ("ID=debian\nVERSION_ID=13\n", True),
        ("", True),
    ],
)
def test_agent_desktop_is_ignored_on_old_ubuntu(monkeypatch, os_release, supported):
    """On Ubuntu 22.04 agent-desktop crashes LibreOffice 7.3 as soon as it reads its window."""
    from skydive.ubuntu import agent_desktop as ad

    monkeypatch.setattr(ad.Path, "read_text", lambda self, **_k: os_release)
    monkeypatch.setattr(ad.shutil, "which", lambda _name: "/usr/bin/agent-desktop")
    assert ad.supports_agent_desktop(os_release) is supported
    assert ad.AgentDesktopBridge().available is supported


def test_speech_during_the_final_check_starts_when_the_task_ends(app, monkeypatch):
    started = []
    monkeypatch.setattr(app, "_start_voice_task", lambda text, ms: started.append(text))
    monkeypatch.setattr("skydive.gui.app.screen_locked", lambda: False)
    app.config.hands_free = True
    app.listener = object()
    app._running = app._voice_task = True
    app._ui_voice_heard("open YouTube", 1.0)
    assert app._next_voice_task == "open YouTube"  # from the first second on, not only once something has happened
    app._ui_voice_heard("then play some music", 1.0)
    assert app.agent.next_waiting and not started
    app._ui_run_finished(True, "Sent Hi.", "")
    assert started == ["open YouTube. then play some music"]

    app._running = app._voice_task = True
    app._ui_voice_heard("open GitHub", 1.0)
    app.agent.killswitch.trigger("Emergency stop (Esc pressed twice)")
    app._ui_run_finished(False, "Stopped", "")
    assert len(started) == 1
    app.listener = None


def test_a_correction_after_the_task_returned_still_runs(app, monkeypatch):
    sent = []
    app._running = True
    app.agent.steer("now open GitHub")
    monkeypatch.setattr(app, "submit_task", lambda text, mode: sent.append(text) or True)
    app._ui_run_finished(True, "Done", "")
    assert sent == ["now open GitHub"] and not app.agent._steer_queue


async def test_the_model_is_told_that_the_user_is_waiting():
    agent = _agent("press a\n", 'done "ok"\n')
    real = agent._run_single_command

    async def then_speak(*a, **kw):
        out = await real(*a, **kw)
        agent.next_waiting = True
        return out

    agent._run_single_command = then_speak
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert res.ok and agent.has_acted
    assert "waiting with the next request" not in agent.provider.asked[0]
    assert "waiting with the next request" in agent.provider.asked[1]


def test_a_reply_waits_until_the_user_has_finished(app, monkeypatch):
    from types import SimpleNamespace

    said, waiting = [], []
    monkeypatch.setattr(app.speaker, "speak", lambda text, force=False: said.append(text))
    monkeypatch.setattr("skydive.gui.app.QtCore.QTimer.singleShot", lambda _ms, fn: waiting.append(fn))
    app.listener = SimpleNamespace(speaking=True, pending=0)
    app._speak_when_quiet("Added Priya.", still=lambda: not app._running)
    assert not said and len(waiting) == 1
    app.listener.speaking = False
    waiting.pop()()
    assert said == ["Added Priya."]

    app.listener.speaking = True
    app._speak_when_quiet("Done.", still=lambda: not app._running)
    app._running = True  # what the user said has become the next task
    app.listener.speaking = False
    waiting.pop()()
    assert said == ["Added Priya."]
    app._running = False
    app.listener = None


def test_an_answer_is_spoken_although_the_next_request_waits(app, monkeypatch):
    said = []
    monkeypatch.setattr(app, "_start_voice_task", lambda _text, _ms: None)
    monkeypatch.setattr("skydive.gui.app.screen_locked", lambda: False)
    monkeypatch.setattr(app.speaker, "speak", lambda text, force=False: said.append(text))
    app.speaker.enabled = True
    app._running = app._voice_task = True
    app._next_voice_task = "open YouTube"
    app._ui_run_finished(True, "Checked the disk.", "30 gigabytes are free.")
    assert said and "30 gigabytes" in said[0]
    app._running = app._voice_task = True
    app._next_voice_task = "open YouTube"
    app._ui_run_finished(True, "Opened Firefox.", "")
    assert len(said) == 1  # only answers, not every "Done"


def _typing(looks_until_text: int | None):
    """An executor whose app draws typed text only at the given look after typing (None: never)."""
    from PIL import Image, ImageDraw

    from skydive.ubuntu.executor import UbuntuExecutor

    empty = Image.new("RGB", (400, 100), "black")
    full = empty.copy()
    ImageDraw.Draw(full).text((60, 34), "Hello! Testi", fill="white")
    typed: list[str] = []
    looks = [0]

    def grab(self):
        looks[0] += bool(typed)
        return full if looks_until_text is not None and looks[0] >= looks_until_text else empty

    cap = type("Cap", (ScreenCapturer,), {"grab": grab})(fake=True)
    ex = UbuntuExecutor(capturer=cap, atspi=None, fake=True)
    ex._type_text_drive = lambda text: (typed.append(text) or True, "")
    return ex, typed


def test_text_that_a_busy_app_shows_late_is_still_seen(monkeypatch):
    """From a recording: Firefox showed the first letters 1.4 s late, and the message stayed at "Hello! Testi"."""
    slept = []
    monkeypatch.setattr("skydive.ubuntu.executor.time.sleep", slept.append)
    ex, typed = _typing(looks_until_text=22)
    ok, msg = ex._type_and_check("Hello! Testing the contact form.")
    assert ok and "".join(typed) == "Hello! Testing the contact form." and msg == "typed 32 chars"
    assert sum(slept) > 1.4


def test_typing_into_nothing_says_how_far_it_got_and_can_be_stopped(monkeypatch):
    monkeypatch.setattr("skydive.ubuntu.executor.time.sleep", lambda _s: None)
    ex, typed = _typing(looks_until_text=None)
    ok, msg = ex._type_and_check("Hello! Testing the contact form.")
    assert not ok and typed == ["Hello! Testi"] and 'stopped after "Hello! Testi"' in msg
    ex, typed = _typing(looks_until_text=None)
    ex.should_stop = lambda: bool(typed)
    assert ex._type_and_check("Hello! Testing")[1] == "stopped while typing"


async def test_the_last_step_is_still_looked_at():
    """A thumbnail was saved with step 40 of 40 and reported as not finished."""
    agent = _agent("press a\n", "press b\n", 'press c\ndone "saved"\n')
    agent.config.max_turns = 2
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert res.ok and res.summary == "saved" and "No steps are left" in agent.provider.asked[2]
    assert not any(s.startswith("press c") for s in res.steps_executed)
    agent = _agent("press a\n", "press b\n", "press c\n", "press d\n")
    agent.config.max_turns = 2
    res = await agent.run("sort out the red list", mode=Mode.DRIVE)
    assert not res.ok and "after 2 steps" in res.summary and len(agent.provider.asked) == 3


def test_new_downloads_are_found_wherever_the_browser_puts_them(tmp_path):
    import os
    import time

    from skydive.brain.prompt import build_turn_context
    from skydive.types import Frame
    from skydive.ubuntu.downloads import new_downloads

    disk, snap = tmp_path / "disk", tmp_path / "home/snap/firefox/common"
    disk.mkdir()
    snap.mkdir(parents=True)
    home = tmp_path / "home"
    (home / "Downloads").symlink_to(disk)
    (disk / "old.png").write_text("x")
    time.sleep(0.05)
    start = time.time()
    time.sleep(0.05)
    (snap / "Thumbnail(2).png").write_text("x")
    os.utime(snap / "Thumbnail(2).png", (1, 1))  # dated by the server
    (snap / "half.png.part").write_text("x")
    (snap / ".hidden").write_text("x")
    assert new_downloads(start, home=home) == [str(snap / "Thumbnail(2).png")]
    (disk / "b.pdf").write_text("x")
    assert str(home / "Downloads/b.pdf") in new_downloads(start, home=home)
    text = build_turn_context(task="t", turn=2, frame=Frame(jpeg=b"", width=1, height=1), mode=Mode.DRIVE, downloads=["/a/b.png"])
    assert "Downloaded during this task" in text and "/a/b.png" in text
