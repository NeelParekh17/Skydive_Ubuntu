""""Stop" must end speech and tasks at once, whatever Skydive is doing."""

import asyncio
import sys
import threading
import time
from contextlib import suppress

import pytest

from skydive.audio.handsfree import StopSpotter, VoiceRouter, is_stop
from skydive.brain.loop import BrainAgent
from skydive.config import Config
from skydive.gui.app import SkydiveDesktopApp
from skydive.providers.fake import FakeProvider
from skydive.types import Mode


class SilentModel:
    """Thinks for a long time before the first word."""

    name = "fake:silent"
    coordinate_space = "pixels"

    def __init__(self):
        self.started, self.ended, self.timing = threading.Event(), False, FakeProvider().timing

    async def stream(self, messages, images=(), max_tokens=0):
        self.started.set()
        try:
            await asyncio.sleep(30)
            yield 'run "touch /tmp/never"\n'
        finally:
            self.ended = True


def _agent(provider):
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False), fake=True)
    agent.provider = provider
    return agent


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = SkydiveDesktopApp(Config(provider="fake:demo", speak_replies=False, hands_free=False), fake=True)
    yield app
    with suppress(Exception):
        app.quit()


def test_ways_to_say_stop():
    for said in ("stop", "Stop!", "please stop", "Stop talking.", "okay stop it now", "stop stop stop", "Hey Skydive, stop.", "shut up",
                 "cancel the task", "that's enough", "I said stop", "stop what you are doing"):  # fmt: skip
        assert is_stop(said), said
    for said in ("", "stop the timer", "don't stop", "open the bus stop page", "what is that", "cancel my booking", "do it now"):
        assert not is_stop(said), said


def test_stop_needs_no_wake_phrase_during_a_task_and_ends_it_at_a_question():
    assert VoiceRouter().route("please stop doing that", busy=True)[0] == "stop"
    assert VoiceRouter().route("stop", busy=True, confirming=True)[0] == "stop"
    assert VoiceRouter().route("no", busy=True, confirming=True)[0] == "no"
    assert VoiceRouter().route("stop talking")[0] == "ignore"  # nothing to stop: the room is talking


def test_spotter_is_not_fooled_by_skydive_itself():
    s = StopSpotter(transcribe=lambda *_: "", on_stop=lambda: None, busy=lambda: True, speaking=lambda: "")
    assert s.heard("the first train is the. Stop.", "The first train is the Express")
    assert not s.heard("press escape to stop", "Press Escape to stop the task")
    assert not s.heard("I'll get off at the next stop", "")  # no speech of its own to mix with: only the plain wish counts
    assert s.heard("Stop it!", "")


def test_spotter_hears_stop_in_sound_that_never_pauses():
    heard, busy = threading.Event(), [True]
    noise = [sys.executable, "-c", "import sys,time\nwhile 1: sys.stdout.buffer.write(b'\\1'*1024); sys.stdout.flush(); time.sleep(.005)"]
    s = StopSpotter(transcribe=lambda *_: "stop", on_stop=heard.set, busy=lambda: busy[0], speaking=lambda: "",
                    command=lambda: noise, speech_prob=lambda _f: 0.9)  # fmt: skip
    s.start()
    assert heard.wait(5)
    busy[0] = False
    for _ in range(100):
        if s._proc.poll() is not None:
            break
        time.sleep(0.05)
    assert s._proc.poll() is not None  # the microphone is only open while there is something to stop
    s.stop()


async def test_stop_while_the_model_is_thinking():
    model = SilentModel()
    agent = _agent(model)
    task = asyncio.create_task(agent.run("sort out the red list", mode=Mode.DRIVE))
    while not model.started.is_set():
        await asyncio.sleep(0.01)
    t0 = time.monotonic()
    agent.killswitch.trigger("Stopped by user")
    res = await asyncio.wait_for(task, 5)
    assert time.monotonic() - t0 < 0.6 and not res.ok and res.task.status == "stopped" and model.ended


async def test_stop_while_an_action_hangs(monkeypatch):
    class Model(SilentModel):
        async def stream(self, messages, images=(), max_tokens=0):
            yield "press a\n"

    agent = _agent(Model())
    hanging = asyncio.Event()

    async def execute(*_a, **_k):
        hanging.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(agent.executor, "execute", execute)
    task = asyncio.create_task(agent.run("sort out the red list", mode=Mode.DRIVE))
    await asyncio.wait_for(hanging.wait(), 5)
    t0 = time.monotonic()
    agent.killswitch.trigger("Stopped by user")
    res = await asyncio.wait_for(task, 5)
    assert time.monotonic() - t0 < 2.5 and not res.ok and res.summary == "Stopped by user"
    monkeypatch.undo()
    agent.provider = FakeProvider()
    assert (await agent.run("press b", mode=Mode.DRIVE)) is not None  # usable again


async def test_a_stop_before_the_task_has_really_started_counts():
    model = SilentModel()
    agent = _agent(model)
    agent.killswitch.trigger("Stopped by user")
    res = await asyncio.wait_for(agent.run("sort out the red list", mode=Mode.DRIVE, keep_stop=True), 5)
    assert not res.ok and not model.started.is_set()


def test_stop_ends_speech_even_after_an_earlier_stop(app, monkeypatch):
    silenced = []
    monkeypatch.setattr(app.speaker, "stop", lambda: silenced.append(1))
    for n in (1, 2):
        app.agent.killswitch.trigger("Emergency stop (Esc pressed twice)")
        assert len(silenced) == n


def test_typed_or_dictated_stop_is_never_a_correction(app):
    app._running = True
    app._next_voice_task = "open Firefox"
    answers = []
    app.confirm_pill._callback = answers.append
    assert app.submit_task("stop it", Mode.DRIVE)
    assert app.agent.killswitch.stopped and not app.agent._steer_queue
    assert answers == [False] and not app._next_voice_task  # the question is gone and nothing starts afterwards
    app.agent.killswitch.reset()
    app.main_window.set_running(True)
    assert app.main_window.submit_user_message("Stop!") and app.agent.killswitch.stopped
    app.agent.killswitch.reset()
    app._ui_transcript_ready("stop", 1.0)
    assert app.agent.killswitch.stopped and not app.agent._steer_queue


def test_a_stop_heard_by_both_listeners_keeps_the_conversation_open(app, monkeypatch):
    """The second one used to end the conversation, so "stop it ... show the recent chats" lost its second half."""
    app.config.hands_free, app.listener = True, object()
    done = []
    monkeypatch.setattr(app, "_start_voice_task", lambda text, _ms: done.append(text))
    app._running = app._voice_task = True
    app._ui_stop_spotted()
    assert app.agent.killswitch.stopped and app._voice_task
    app._ui_run_finished(False, "Stopped by user", "")
    assert app.voice.following
    app._ui_voice_heard("Okay, stop it.", 1.0)  # the normal listener, after the pause
    assert app.voice.following
    app._ui_voice_heard("Show the recent chats.", 1.0)
    assert done == ["Show the recent chats."]

    app.voice.follow(60)
    app._stop_spotted_at = float("-inf")
    app._ui_voice_heard("Stop.", 1.0)  # with nothing running this ends the conversation
    assert not app.voice.following
    app.listener = None


def test_a_request_right_after_stop_waits_for_the_task_to_end(app, monkeypatch):
    app.config.hands_free, app.listener = True, object()
    app._running = app._voice_task = True
    app._ui_stop_spotted()
    app._ui_voice_heard("Show the recent chats.", 1.0)
    assert app._next_voice_task == "Show the recent chats."
    app.listener = None


@pytest.mark.parametrize("spotted", [True, False])
@pytest.mark.parametrize("cut", [True, False])
def test_stop_while_an_answer_is_read_keeps_the_conversation_open(app, monkeypatch, spotted, cut):
    """From voice.log: "stop" silenced an answer, and the next request was ignored without the wake phrase."""
    app.config.hands_free, app.listener = True, object()
    done = []
    monkeypatch.setattr(app, "_start_voice_task", lambda text, _ms: done.append(text))
    app.voice.follow(60)
    if cut:  # the listener has already silenced it, as the user began to talk
        app.speaker._cut = (b"\1\0", 24000, [])
    else:
        app.speaker._synthesizing, app.speaker._give_up_at = True, time.monotonic() + 60
    if spotted:
        app._ui_stop_spotted()
    app._ui_voice_heard("Stop.", 1.0)
    assert app.voice.following and not app.speaker.unfinished
    app._ui_voice_heard("Show the recent chats.", 1.0)
    assert done == ["Show the recent chats."]
    app.listener = None


def test_goodbye_while_an_answer_is_read_ends_the_conversation(app):
    app.config.hands_free, app.listener = True, object()
    app.voice.follow(60)
    app.speaker._cut = (b"\1\0", 24000, [])
    app._ui_voice_heard("That's all.", 1.0)
    assert not app.voice.listening and not app.speaker.unfinished
    app.listener = None
