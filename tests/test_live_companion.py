import asyncio

import pytest

from skydive.brain.live import ActionHold, live_intent
from skydive.config import Config
from skydive.gui.app import SkydiveDesktopApp
from skydive.types import Mode


@pytest.fixture
def app():
    desktop = SkydiveDesktopApp(
        Config(provider="fake:demo", speak_replies=False, hands_free=False), fake=True
    )
    desktop._running = True
    desktop._current_mode = Mode.DRIVE
    yield desktop
    desktop.quit()


async def test_speech_never_releases_a_manual_pause():
    hold = ActionHold()
    hold.manual.set()
    hold.speech.set()
    wait = asyncio.create_task(hold.ready(lambda: False))
    hold.speech.clear()
    await asyncio.sleep(0.04)
    assert not wait.done()
    hold.manual.clear()
    assert await asyncio.wait_for(wait, 1)


def test_interruption(app):
    app.submit_task("wait", Mode.DRIVE)
    assert app.agent.hold.manual.is_set()
    app._ptt_result(0, "what are you doing?", 2)
    assert not app.agent._steer_queue and app.agent.hold.manual.is_set()
    app._ptt_result(0, "the second tab", 2)
    assert not app.agent.hold.manual.is_set()
    assert app.agent.take_unread_steering() == "the second tab"
    app._voice_command("also check comments", 2)
    assert "also check comments" in app.agent.take_unread_steering()
    app.emergency_stop()
    app._ptt_result(0, "open another tab", 2)
    assert not app.agent._steer_queue and not app._next_voice_task


def test_replace_stops_old_task_before_starting_new_one(app, monkeypatch):
    started = []
    app.submit_task("forget that, open Calendar", Mode.DRIVE)
    assert app.agent.killswitch.stopped
    monkeypatch.setattr("skydive.gui.app.screen_locked", lambda: False)
    monkeypatch.setattr(app, "submit_task", lambda *args: started.append(args))
    app._ui_run_finished(False, "Stopped", "")
    assert started == [("open Calendar", Mode.DRIVE)]
    assert live_intent("wait for the page")[0] == "correct"


def test_skill_and_memory_boundaries(tmp_path):
    from skydive.brain.prompt import build_system_prompt
    from skydive.memory import MemoryStore

    for mode in Mode:
        prompt = build_system_prompt(mode=mode, coord_space="pixels")
        assert "live desktop companion" in prompt
        assert ("labelled pointer click" in prompt) == (mode == Mode.DRIVE)
    memory = MemoryStore(tmp_path / "memory.json")
    memory.session_note("Reply", "Blue or green?")
    memory.session_note("Reply", "password is dontstore")
    memory.record("type my password dontstore", "ok", ok=True)
    memory.handle_request("remember that DeskBuddy uses Python")
    for i in range(12):
        memory.handle_request(f"remember preference {i}")
    context = str(memory.context_lines(query="open DeskBuddy"))
    assert "DeskBuddy" in context and "Blue or green?" in context
    assert "dontstore" not in context and "preference 1'" not in context
    assert "Blue or green?" not in memory.path.read_text()
    memory.handle_request("forget everything")
    assert memory.context_lines() == []


def test_floating_panel(app):
    panel = app.popover
    panel.set_running(True)
    panel.follow()
    assert panel.bar_card.isHidden()
    panel.toggle_compact()
    panel.toggle_compact()
    assert panel.bar_card.isHidden() and panel.btn_stop.isVisible()
    panel.pause.click()
    assert app.agent.hold.manual.is_set()
    panel.pause.click()
    assert "fresh observation" in app.agent.take_unread_steering()
    panel.set_running(False)
    panel.show_reply("Open the first or second tab?", True)
    assert panel.choices.isVisible() and panel.bar_card.isVisible()
    panel.fill_choice("Second")
    assert panel.txt_ask.text() == "The second one"
    assert panel.set_capture_hidden(True)
    assert panel.windowOpacity() == 0
    panel.set_capture_hidden(False)
    assert panel.windowOpacity() == 1
    target = panel.frameGeometry().center()
    assert panel.avoid(target.x(), target.y())
    assert not panel.frameGeometry().contains(target)


async def test_pointer_moves_only_after_clearance(app, monkeypatch):
    from unittest.mock import Mock

    executor = app.agent.executor
    mouse = Mock()
    monkeypatch.setattr(executor, "_xtest", mouse)
    mouse.pointer_position.return_value = (0, 0)
    executor.clear_target = lambda x, y: False
    assert not await executor._approach(800, 200, "click left")
    mouse.move.assert_not_called()
    executor.clear_target = lambda x, y: True
    assert await executor._approach(800, 200, "click left")
    assert 1 < mouse.move.call_count <= 7
    mouse.move.assert_called_with(800, 200)
    app.agent.hold.speech.set()
    assert not await executor._approach(200, 500, "click left")
    mouse.move.assert_called_with(800, 200)


async def test_question_never_dispatches_a_command(app, monkeypatch):
    class TextOnly:
        async def stream(self, messages, *, images, max_tokens):
            assert not images and "Why" in messages[-1].content
            yield 'click 10 20 "example"'

    monkeypatch.setattr("skydive.brain.loop.get_provider", lambda *args: TextOnly())
    assert live_intent("Why did you choose this?")[0] == "question"
    result = await app.agent.side_answer("Why?", "search", "starting")
    assert result.startswith("click") and not app.agent._steer_queue


async def test_streaming_chat_restarts_in_chat_mode(app, monkeypatch):
    from collections import deque

    updates = deque()

    async def stream(messages, **kwargs):
        if messages[-1].content == "explain":
            yield "stale"
            updates.append("briefly")
            yield "ignored"
        else:
            assert messages[-1].content == "briefly"
            yield "new"

    monkeypatch.setattr(app.agent.provider, "stream", stream)
    res = await app.agent.chat("explain", updates=updates)
    assert res.ok and res.answer_text == "new" and not updates
    assert not app.agent._steer_queue


def test_editing_status_does_not_restart_planner(app):
    panel = app.popover
    panel.set_running(True)
    app._progress = "Looking for a tab"
    panel.txt_ask.setText("status")
    assert app.agent.hold.editing.is_set()
    panel._submit_clicked()
    assert not app.agent.hold.active() and not app.agent._steer_queue
    assert panel.lbl_status.text() == app._progress


def test_late_side_reply_after_stop_is_ignored(app):
    ticket = app._side_id
    app.emergency_stop()
    app._show_side_reply(ticket, "outdated")
    assert "outdated" not in app.popover.reply.text()


async def test_pause_prevents_queued_commands_and_stop_releases_wait(app):
    app.agent.hold.manual.set()
    run = asyncio.create_task(app.agent.run("inspect the desktop and prepare apps", mode=Mode.DRIVE))
    await asyncio.sleep(0.1)
    assert not run.done() and not app.agent.has_acted
    app.emergency_stop()
    result = await asyncio.wait_for(run, 2)
    assert not result.ok and not app.agent.has_acted


def test_drag_resize_and_reopen(app, tmp_path, monkeypatch):
    from skydive.gui.qt_compat import Qt, QtCore, QtGui, QtWidgets

    panel = app.popover
    prefs = QtCore.QSettings(str(tmp_path / "bar.ini"), QtCore.QSettings.Format.IniFormat)
    monkeypatch.setattr(panel, "_prefs", prefs)
    panel.follow()
    panel.move(70, 80)
    app.qt_app.processEvents()

    def drag(start, offset):
        for kind, delta in (
            (QtCore.QEvent.Type.MouseButtonPress, QtCore.QPoint()),
            (QtCore.QEvent.Type.MouseMove, offset),
            (QtCore.QEvent.Type.MouseButtonRelease, offset),
        ):
            point = QtCore.QPointF(start + delta)
            button = Qt.MouseButton.LeftButton
            event = QtGui.QMouseEvent(
                kind,
                point,
                QtCore.QPointF(panel.mapToGlobal(point.toPoint())),
                button,
                button,
                Qt.KeyboardModifier.NoModifier,
            )
            QtWidgets.QApplication.sendEvent(panel, event)

    original = panel.geometry()
    change = QtCore.QPoint(36, 16)
    drag(QtCore.QPoint(28, 24), change)
    assert panel.pos() == original.topLeft() + change
    drag(panel.rect().bottomRight() - QtCore.QPoint(2, 2), change)
    assert panel.size() == original.size() + QtCore.QSize(36, 16)
    chosen = panel.geometry()
    panel.add_log("A much longer status message " * 10)
    panel.toggle_compact()
    panel.toggle_compact()
    panel.hide()
    panel.show_anchored()
    assert panel.geometry() == chosen
    assert prefs.value("position") == chosen.topLeft()
    assert prefs.value("pill") == chosen.size()


@pytest.mark.parametrize("ok", [True, False])
def test_finished_task_removes_cursor_and_click_effects(app, ok):
    from skydive.types import CompanionState

    overlay = app.overlay
    app._ui_state(CompanionState.WORKING, "Clicking")
    overlay.move_companion(400, 300, "click left")
    overlay._tick()
    assert overlay.isVisible() and overlay._trail and overlay._pulse
    app._ui_run_finished(ok, "Done" if ok else "Stopped", "")
    overlay._tick()
    assert not overlay.isVisible() and not overlay._visible_companion
    assert not overlay._trail and overlay._pulse is None and not overlay._label
    overlay.move_companion(180, 100)
    assert overlay.isVisible()


def test_follow_up_preserves_guide_but_not_cursor(app):
    from skydive.types import CompanionState, OverlayShape

    overlay = app.overlay
    marker = OverlayShape(kind="number", x=200, y=200, keep=True)
    overlay.add_shape(marker)
    overlay.move_companion(400, 300)
    app._ui_state(CompanionState.DONE, "Done")
    assert not overlay._visible_companion
    app.config.hands_free = True
    app.listener = object()
    try:
        app._ui_run_finished(True, "Done", "Which tab?")
        assert app.voice.armed and not overlay._visible_companion
        assert overlay.isVisible() and overlay._shapes == [marker]
    finally:
        app.listener = None
