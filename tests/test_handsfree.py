"""Tests for hands-free voice: wake phrase routing and finding the end of speech."""

from __future__ import annotations

import sys
import time

import pytest

from skydive.audio.handsfree import FRAME_BYTES, HandsFreeListener, Segmenter, VoiceRouter, is_local_stt
from skydive.config import Config


@pytest.mark.parametrize(
    ("text", "action", "said"),
    [
        ("Hey Skydive, open Firefox.", "command", "open Firefox."),
        ("hey sky dive open YouTube", "command", "open YouTube"),
        ("Okay, Skydive. Scroll down.", "command", "Scroll down."),
        ("So anyway. Hey Skydive, open Gmail", "command", "open Gmail"),
        ("Hey Skydive.", "armed", ""),
        ("Hey Skydive, open Firefox and", "armed", "open Firefox and"),
        ("Hey Skydive, stop.", "stop", ""),
        ("We went to skydive last year", "ignore", ""),
        ("Skydive is my project", "ignore", ""),
        ("open Firefox", "ignore", ""),
        ("stop", "ignore", ""),
        ("yes", "ignore", ""),
    ],
)
def test_only_addressed_speech_counts(text, action, said):
    assert VoiceRouter().route(text) == (action, said)


def test_wake_phrase_then_request_and_unfinished_request():
    r = VoiceRouter()
    assert r.route("Hey Skydive")[0] == "armed"
    assert r.route("open Firefox and then")[0] == "armed"
    assert r.route("open YouTube") == ("command", "open Firefox and then open YouTube")
    assert r.route("open YouTube")[0] == "ignore"  # needs the phrase again


def test_held_request_is_sent_when_nothing_follows():
    r = VoiceRouter()
    assert r.expired() is None
    r.route("Hey Skydive, open Firefox and")
    assert r.expired() is None
    r.armed_until = time.monotonic() - 1
    assert r.expired() == "open Firefox and"
    assert r.expired() is None


def test_stop_and_confirmation_words():
    r = VoiceRouter()
    assert r.route("Stop!", busy=True)[0] == "stop"
    assert r.route("stop the timer", busy=True)[0] == "ignore"
    assert r.route("Yes.", confirming=True)[0] == "yes"
    assert r.route("No, don't.", confirming=True)[0] == "no"
    assert r.route("yes I saw that film", confirming=True)[0] == "ignore"


def test_follow_ups_need_no_phrase_unless_risky():
    r = VoiceRouter()
    r.follow(20)
    assert r.route("open YouTube", busy=True)[0] == "ignore"
    for small_talk in ("Thank you.", "Okay.", "yeah okay", "Yes."):
        assert r.route(small_talk)[0] == "ignore"
    for risky in ("delete this repository", "send it to Rahul", "upload my folder to GitHub", "message Rahul hello"):
        assert r.route(risky)[0] == "ask"
        assert r.route("no")[0] == "no" and r.following
    assert r.route("open YouTube") == ("command", "open YouTube")
    assert r.route("open GitHub")[0] == "ignore"  # until the task finishes and follow() is called again
    r.follow(20)
    assert r.route("Hey Skydive, delete this repository")[0] == "command"


@pytest.mark.parametrize(
    "text",
    [
        "Show each post of this person click on the first post first of all",
        "Show me the fourth post",
        "Close it and show me the fifth post",
        "Close this post",
        "Press Send",
        "Click on Message",
        "open the drop down",
        "type Hi, I like you, you look really beautiful.",
        "open the share menu",
    ],
)
def test_ordinary_follow_ups_are_never_questioned(text):
    r = VoiceRouter()
    r.follow(20)
    assert r.route(text) == ("command", text)


@pytest.mark.parametrize(
    "text",
    ["post it", "type hello and send it", "click on delete", "click the Buy now button", "go there delete that file",
     "create a new repository", "please restart", "type my password"],
)  # fmt: skip
def test_risky_follow_up_takes_one_yes(text):
    r = VoiceRouter()
    r.follow(20)
    assert r.route(text) == ("ask", text)
    assert r.route("Yes.") == ("command", text)
    r.follow(20)
    r.route(text)
    assert r.route("open YouTube") == ("command", "open YouTube")  # moved on: the risky one is dropped
    r.follow(20)
    assert r.route("yes")[0] == "ignore"


def test_one_word_commands_and_unclear_words():
    r = VoiceRouter()
    for word in ("Backspace.", "Enter", "undo"):
        r.follow(20)
        assert r.route(word) == ("command", word)
    r.follow(20)
    assert r.route("Firefox") == ("unsure", "Firefox") and r.following  # shown to the user, still listening
    assert r.route("Delete")[0] == "ask"
    assert VoiceRouter().route("Backspace")[0] == "ignore"


def test_misheard_wake_phrase():
    assert VoiceRouter().route("Here's Skydive.")[0] == "armed"
    assert VoiceRouter().route("Here's Skydive, my new project")[0] == "ignore"
    assert VoiceRouter().route("Skydive")[0] == "ignore"
    r = VoiceRouter()
    r.follow(20)
    assert r.route("Skydive, delete this file") == ("command", "delete this file")


def test_risky_follow_up_cannot_sneak_in_after_a_pause():
    r = VoiceRouter()
    r.follow(20)
    assert r.route("open the folder and")[0] == "armed"
    assert r.route("delete everything")[0] == "ask"
    assert r.route("open the folder and")[0] == "armed"
    assert r.route("show hidden files") == ("command", "open the folder and show hidden files")


def test_follow_up_window_closes():
    r = VoiceRouter()
    for words in ("That's all.", "stop"):
        r.follow(20)
        assert r.route(words)[0] == "stop" and not r.listening
    r.follow(20)
    r.arm()
    r.armed_until = time.monotonic() - 1
    assert r.expired() is None and r.following  # the answer wait ended, follow-ups still count
    r.follow_until = time.monotonic() - 1
    assert r.expired() == "" and r.expired() is None
    r.follow(-100)  # long past: endless background speech cannot keep it open
    r.hold_open()
    assert not r.following


def _frames(spec):
    """spec: list of (seconds, amplitude)"""
    for seconds, amp in spec:
        for _ in range(round(seconds / 0.032)):
            yield int(amp).to_bytes(2, "little", signed=True) * (FRAME_BYTES // 2)


def test_request_ends_after_a_pause_but_not_a_short_one():
    seg = Segmenter(lambda f: 0.9 if any(f) else 0.0)
    out = [p for f in _frames([(1, 0), (1, 3000), (0.5, 0), (1, 3000), (1.2, 0)]) if (p := seg.feed(f))]
    assert len(out) == 1 and 2.5 < len(out[0]) / 32000 < 4.1


def test_quiet_background_voice_does_not_keep_the_request_open():
    seg = Segmenter(lambda f: 0.9)
    frames = list(_frames([(1, 6000), (1.2, 200)]))
    assert [p for f in frames if (p := seg.feed(f))]


def test_hands_free_needs_a_local_speech_model(tmp_path):
    assert is_local_stt("local:large-v3-turbo") and is_local_stt("parakeet:v3")
    assert not is_local_stt("openai:whisper-1") and not is_local_stt("groq:x")
    assert Config().hands_free is False
    path = Config(hands_free=True).save(tmp_path / "c.toml")
    assert Config.load(path).hands_free is True
    assert Config().follow_up_seconds == 60
    path = Config(follow_up_seconds=0).save(tmp_path / "c.toml")
    assert Config.load(path).follow_up_seconds == 0


def test_listener_stops_its_recorder():
    pytest.importorskip("faster_whisper")
    lst = HandsFreeListener(
        transcribe=lambda p, r: "x",
        on_text=lambda t, ms: None,
        command=[sys.executable, "-c", "import sys,time\nwhile 1: sys.stdout.buffer.write(b'\\0'*1024); time.sleep(.03)"],
    )
    lst.start()
    for _ in range(100):
        if lst._proc is not None:
            break
        time.sleep(0.05)
    lst.stop()
    assert lst._proc.wait(timeout=3) is not None and not lst.running
