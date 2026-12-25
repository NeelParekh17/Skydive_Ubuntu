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
    for risky in ("delete this repository", "pay the bill", "post it", "shut down the computer"):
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
        # Asked about far too often before: a conversation is mostly made of these
        "reply hi",
        "Send it",
        "send hi to Rahul and then open YouTube",
        "type hello and send it",
        "upload my folder to GitHub",
        "Ok now open Antigravity and send the prompt that how this project is better",
        "create a new repository",
    ],
)
def test_ordinary_follow_ups_are_never_questioned(text):
    r = VoiceRouter()
    r.follow(20)
    assert r.route(text) == ("command", text)


@pytest.mark.parametrize(
    "text",
    ["post it", "click on delete", "click the Buy now button", "go there delete that file", "please restart",
     "type my password"],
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
        on_text=lambda *_: None,
        command=[sys.executable, "-c", "import sys,time\nwhile 1: sys.stdout.buffer.write(b'\\0'*1024); time.sleep(.03)"],
    )
    lst.start()
    for _ in range(100):
        if lst._proc is not None:
            break
        time.sleep(0.05)
    lst.stop()
    assert lst._proc.wait(timeout=3) is not None and not lst.running


def test_other_people_talking_do_not_keep_the_request_open():
    """They are too loud to be ignored as faint sound, but stay clearly quieter than the speaker."""
    seg = Segmenter(lambda f: 0.9)
    got = [(i, p) for i, f in enumerate(_frames([(2, 6000), (6, 1800)])) if (p := seg.feed(f))]
    assert got and got[0][0] * 0.032 < 3.5


def test_words_after_a_long_pause_belong_to_the_request():
    seg = Segmenter(lambda f: 0.9 if any(f) else 0.0)
    flags = [seg.continued for f in _frames([(1, 3000), (1.5, 0), (1, 3000), (4, 0), (1, 3000), (1.2, 0)]) if seg.feed(f)]
    assert flags == [False, True, False]
    quiet = Segmenter(lambda f: 0.9 if any(f) else 0.0)
    flags = [quiet.continued for f in _frames([(1, 6000), (1.5, 0), (1, 1500), (1.2, 0)]) if quiet.feed(f)]
    assert flags == [False, False]  # someone else, further away

    r = VoiceRouter()
    assert r.route("Hey Skydive, search for flights to Delhi")[0] == "command"
    action, said = r.route("leaving next Friday", busy=True, continues=True)
    assert action == "steer" and "leaving next Friday" in said
    assert r.route("and in the morning", busy=True, continues=True)[0] == "steer"
    assert r.route("what a day", busy=True)[0] == "ignore"
    assert r.route("what a day again", busy=True, continues=True)[0] == "ignore"  # it goes on from talk that was not for us
    r.route("Hey Skydive, open Gmail")
    assert r.route("then delete everything", busy=True, continues=True)[0] == "ignore"  # could be anyone
    assert VoiceRouter().route("leaving next Friday", continues=True)[0] == "ignore"


def test_only_short_built_in_commands_end_early():
    r = VoiceRouter()
    assert r.complete("Hey Skydive, scroll down.") and r.complete("Hey Skydive, next tab")
    for text in ("scroll down", "Hey Skydive", "Hey Skydive, type hello", "Hey Skydive, open YouTube", "Hey Skydive, scroll down and"):
        assert not r.complete(text), text


def test_listener_transcribes_once_during_the_pause(monkeypatch):
    pytest.importorskip("faster_whisper")
    monkeypatch.setattr("skydive.audio.handsfree._Silero", lambda: lambda f: 0.9 if any(f) else 0.0)
    code = (
        "import sys,time\n"
        "for i in range(90):\n"
        "    sys.stdout.buffer.write((b'\\x00\\x10' if i < 30 else b'\\0\\0') * 512); sys.stdout.buffer.flush(); time.sleep(.032)\n"
        "time.sleep(9)"
    )
    for text, limit in (("Hey Skydive, scroll down", 0.8), ("Hey Skydive, write a letter", 1.3)):
        heard, calls = [], []

        def transcribe(pcm, _rate, calls=calls, text=text):
            calls.append(len(pcm))
            return text

        lst = HandsFreeListener(
            transcribe=transcribe,
            on_text=lambda t, _ms, _c, _l, heard=heard: heard.append((t, time.monotonic())),
            is_complete=VoiceRouter().complete,
            command=[sys.executable, "-c", code],
        )
        lst.start()
        started = None
        for _ in range(400):
            started = started or (time.monotonic() if lst.speaking else None)
            if heard:
                break
            time.sleep(0.01)
        lst.stop()
        assert [t for t, _ in heard] == [text] and len(calls) == 1
        assert heard[0][1] - started - 0.87 < limit


def test_next_request_is_heard_while_the_finished_task_is_still_checked():
    r = VoiceRouter()
    assert r.route("open YouTube", busy=True) == ("ignore", "")
    assert r.route("open YouTube", busy=True, take_next=True) == ("next", "open YouTube")
    assert r.route("and play some music", busy=True, continues=True, take_next=True)[0] == "next"
    assert r.route("Hey Skydive, the second one", busy=True, take_next=True) == ("steer", "the second one")
    for chatter in ("okay", "thank you", "that's all", "Firefox"):
        assert r.route(chatter, busy=True, take_next=True)[0] in {"ignore", "unsure"}, chatter
    assert r.route("stop", busy=True, take_next=True)[0] == "stop"
    # Risky words still take a yes, and "stop" at that question ends the task
    assert r.route("delete the file", busy=True, take_next=True)[0] == "ask"
    assert r.route("yes", busy=True, take_next=True) == ("next", "delete the file")
    r.route("delete the file", busy=True, take_next=True)
    assert r.route("stop", busy=True, take_next=True)[0] == "stop"
    # A pause in the middle of the sentence
    assert r.route("open Firefox and", busy=True, take_next=True)[0] == "armed"
    assert r.route("go to GitHub", busy=True, take_next=True) == ("next", "open Firefox and go to GitHub")


@pytest.mark.parametrize(
    ("text", "stops"),
    [
        ("Not this, not this, stop, stop, stop", True),
        ("No, not that. Stop!", True),
        ("wrong, cancel that", True),
        ("do not stop", False),
        ("please don't stop it", False),
        ("never cancel it", False),
        ("not this one", False),
    ],
)
def test_stop_said_with_a_complaint(text, stops):
    from skydive.audio.handsfree import is_stop

    assert is_stop(text) is stops


def test_own_voice_is_told_apart_from_the_user():
    from skydive.audio.handsfree import is_own_voice

    assert is_own_voice("Opened Firefox.", "Opened Firefox.")
    assert is_own_voice("to the To field", "Added Priya to the To field")
    assert not is_own_voice("open Firefox", "Opened Firefox.")
    assert not is_own_voice("yes", "Should I do that?")
    assert not is_own_voice("open Firefox", "")


def test_own_voice_is_recognized_although_a_word_was_misheard():
    """All four were taken for requests on 2026-12-23, and each reply to them caused the next one."""
    from skydive.audio.handsfree import is_own_voice

    page = "You're already on the Mood Indigo 2026 Events page. Categories available: Concerts, Proshows"
    question = "Which category or event would you like to check?"
    assert is_own_voice("food indigo 2026", page)
    assert is_own_voice("you're already on the move", page)
    assert is_own_voice("Which category or event would you like to be?", question)
    assert is_own_voice("Events for today, Deck 23", "Mood Indigo 2026, Events for Today (Dec 23, 2026)")
    assert is_own_voice("I'm glad to hear it.", "Glad to hear it! Let me know what's next.")  # a word too many
    # The user, talking over it about the same things
    assert not is_own_voice("open the Mood Indigo events page", "Opened the Mood Indigo Events page.")
    assert not is_own_voice("show me the concerts for today", page)
    assert not is_own_voice("what are the events for 23rd December", page)
    assert not is_own_voice("no the other category", question)


def test_a_question_holds_no_word_that_means_yes():
    """With the microphone on while Skydive talks, a leftover echo of its own question must not approve anything."""
    from skydive.gui.app import ASK

    words = ASK.strip("?").split()
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            assert VoiceRouter().route(" ".join(words[i:j]), confirming=True)[0] != "yes"


def test_an_answer_counts_with_the_end_of_the_question_before_it():
    """Heard in real use: "that. Yes." was taken for a new request, and the task stopped before was done again."""
    request = "Delete the folder Reports"
    for heard, expected in [
        ("that. Yes.", ("command", request)),
        ("Should I do that? Yes.", ("command", request)),
        ("do that? No.", ("no", "")),
        ("Should I do that? Stop.", ("no", "")),
        ("that", None),  # only the echo: no answer
    ]:
        r = VoiceRouter()
        r.follow(60)
        assert r.route(request)[0] == "ask"
        if expected:
            assert r.route(heard) == expected
        else:
            assert r.route(heard)[0] == "unsure"
            assert r.route("yes") == ("command", request)
    assert VoiceRouter().route("that. Yes.", confirming=True)[0] == "yes"
    assert VoiceRouter().route("that. No.", confirming=True)[0] == "no"


def test_talking_over_skydive_silences_it_and_keeps_the_whole_sentence(monkeypatch):
    class Voice:  # a frame is speech if it is loud
        def __call__(self, frame):
            return 1.0 if max(frame) > 0 else 0.0

        def reset(self):
            pass

    monkeypatch.setattr("skydive.audio.handsfree._Silero", Voice)
    n = FRAME_BYTES
    code = (
        "import sys,time\n"
        f"w=sys.stdout.buffer.write\nw(b'\\0'*{n}*10+b'\\x00\\x20'*({n}//2)*40+b'\\0'*{n}*60)\n"
        "sys.stdout.buffer.flush();time.sleep(20)"
    )
    saying, heard, sizes = ["Opened the Downloads folder"], [], []

    def transcribe(pcm, _rate):
        sizes.append(len(pcm) // n)
        return "okay keep subject as testing"

    listener = HandsFreeListener(
        transcribe=transcribe,
        on_text=lambda text, _ms, _c, _l: heard.append(text),
        on_speech_start=saying.clear,
        own_speech=lambda: saying[0] if saying else "",
        command=[sys.executable, "-c", code],
    )
    listener.start()
    end = time.monotonic() + 10
    while not heard and time.monotonic() < end:
        time.sleep(0.02)
    listener.stop()
    assert not saying and heard == ["okay keep subject as testing"]
    assert sizes[-1] >= 50  # the 40 loud frames with what came before: the first words are kept


@pytest.mark.parametrize("text", ["zoom in", "open webmail and log in.", "turn the wifi on", "open that", "what is this for"])
def test_complete_requests_do_not_wait_for_more(text):
    r = VoiceRouter()
    r.follow(60)
    assert r.route(text) == ("command", text)


def test_a_request_that_may_go_on_waits_only_briefly():
    r = VoiceRouter()
    r.follow(60)
    assert r.route("open the website Claude just built in")[0] == "armed"
    assert r.armed_until - time.monotonic() < 1.5
    r.route("Hey Skydive, open Firefox and")
    assert r.armed_until - time.monotonic() > 3


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("open the terminal", "next"),
        ("no, the other one", "steer"),
        ("actually use Chrome", "steer"),
        ("I meant the second chat", "steer"),
        ("notify me when it is done", "next"),
    ],
)
def test_corrections_go_to_the_running_task(text, action):
    assert VoiceRouter().route(text, busy=True, take_next=True) == (action, text)


def test_voice_detector_renews_its_memory_only_in_silence():
    """After a minute of silence the detector's old memory made it miss a short "stop"."""
    import numpy as np

    from skydive.audio.handsfree import FRAME_BYTES, _Silero

    class Session:
        """Reports how long the memory in use is; speech (a loud frame) scores high."""

        def run(self, _outputs, inputs):
            loud = float(np.abs(inputs["input"][0, 64:]).max()) > 0.1
            return np.array([0.9 if loud else 0.01]), inputs["h"] + 1, inputs["c"]

    detector = _Silero.__new__(_Silero)
    detector._session = Session()
    detector.reset()
    silence, speech = b"\0" * FRAME_BYTES, b"\xff\x3f" * (FRAME_BYTES // 2)
    limit = _Silero.RENEW_FRAMES + _Silero.WARM_UP_FRAMES

    def heard() -> int:
        return int(detector._memory[0].max())

    for _ in range(2000):
        detector(silence)
        assert heard() <= limit
    assert heard() >= _Silero.WARM_UP_FRAMES  # a blank memory is never used

    before = heard()
    for n in range(1, 301):
        assert detector(speech) == 0.9
        assert heard() == before + n  # not swapped while someone talks


def test_a_question_survives_noise_until_it_is_answered():
    """Noise between "Should I do that?" and "Yes" used to throw the request away, so the yes did something else."""
    router = VoiceRouter()
    router.follow(60)
    request = "delete the second mail"
    assert router.route(request) == ("ask", request)
    assert router.route("Hmm.")[0] == "ignore"
    assert router.route("Dis...")[0] == "unsure"
    assert router.route("Yes.") == ("command", request)

    router.follow(60)
    assert router.route(request)[0] == "ask"
    assert router.route("open the first mail") == ("command", "open the first mail")  # a new request replaces it
    router.follow(60)
    assert router.route("Yes.")[0] == "ignore"

    assert router.route(request)[0] == "ask"
    router._asked_until = 0.0
    assert router.route("Yes.")[0] == "ignore"  # much too late


def test_repeating_the_running_request_is_not_a_new_one():
    from skydive.audio.handsfree import repeats_request

    task = "Okay, open the OBS studio and stop the recording"
    assert repeats_request("Open the OBS Studio.", task)
    assert repeats_request("and stop the recording.", task)
    assert not repeats_request("stop the streaming too", task)
    assert not repeats_request("next slide", "next slide")


@pytest.mark.parametrize(
    "passes, text, looks",
    [
        ([[("and open the door.", -2.1, 0.7)], [("you", -0.9, 0.3)]], "", 2),  # noise
        ([[("go to the next video", -1.9, 0.9)], [("we have to", -1.6, 0.9)]], "", 2),
        ([[("No", -1.2, 0.2)], [("No", -0.7, 0.2)]], "No", 2),  # a short word that the vocabulary hid
        ([[("open the chat", -0.3, 0.8)]], "open the chat", 1),
        ([[("go go go go", -0.2, 3.0)], [("Thank you.", -0.4, 0.6)]], "", 2),
        ([[]], "", 1),
    ],
)
def test_whisper_does_not_invent_requests(monkeypatch, passes, text, looks):
    import numpy as np

    from skydive.audio.stt import LocalFasterWhisperSTT

    calls = []

    class Segment:
        no_speech_prob = 0.0

        def __init__(self, text, logprob, ratio):
            self.text, self.avg_logprob, self.compression_ratio = text, logprob, ratio

    class Model:
        def transcribe(self, _audio, **options):
            calls.append(options)
            return iter([Segment(*s) for s in passes[len(calls) - 1]]), None

    backend = LocalFasterWhisperSTT("large-v3-turbo", "en")
    monkeypatch.setattr(backend, "_get_model", lambda: Model())
    pcm = (np.ones(16000) * 3000).astype("int16").tobytes()
    assert backend._transcribe_sync(pcm, 16000) == text
    assert len(calls) == looks and all(c["temperature"] == 0.0 for c in calls)


def test_a_quiet_voice_in_the_room_is_not_the_user():
    """From a recording: during a spoken task someone in the background, 17 dB quieter, said "Please don't be wrong"."""
    r = VoiceRouter()
    assert r.route("Hey Skydive, open Canva", loudness=0.17)[0] == "command"
    during = {"busy": True, "take_next": True}
    assert r.route("Please don't be wrong.", loudness=0.024, **during) == ("quiet", "")
    assert r.route("No, the other one.", loudness=0.024, **during)[0] == "quiet"  # nor may it correct the task
    assert r.route("Check the disk space", loudness=0.09, **during)[0] == "next"  # the user, a bit further away
    assert r.route("Stop.", loudness=0.024, **during)[0] == "stop"  # always safe
    r.follow(20)
    assert r.route("open the second video", loudness=0.024)[0] == "quiet"
    assert r.route("delete this repository", loudness=0.17)[0] == "ask"
    assert r.route("Yes.", loudness=0.024)[0] == "quiet"  # nobody else may agree to it
    assert r.route("Yes.", loudness=0.11) == ("command", "delete this repository")
    r.route("Hey Skydive, open Firefox and", loudness=0.17)
    assert r.route("what a day", loudness=0.024)[0] == "quiet"  # not a part of the request
    assert r.route("open YouTube", loudness=0.17) == ("command", "open Firefox and open YouTube")


def test_the_wake_phrase_works_at_any_volume_and_sets_the_level():
    r = VoiceRouter()
    r.follow(20)
    assert r.route("open YouTube", loudness=0.02)[0] == "command"  # nothing to compare with yet
    r.route("Hey Skydive, open Gmail", loudness=0.2)
    assert r.route("Hey Skydive, open Canva", loudness=0.02)[0] == "command"  # now sitting further away
    r.follow(20)
    assert r.route("open GitHub", loudness=0.02)[0] == "command"
    r.follow(20)
    assert r.route("open GitHub")[0] == "command"  # loudness unknown


def test_segmenter_measures_how_loud_an_utterance_was():
    seg = Segmenter(lambda f: 0.9 if any(f) else 0.0)
    levels = [seg.loudness for f in _frames([(1, 6000), (3, 0), (1, 600), (3, 0)]) if seg.feed(f)]
    assert len(levels) == 2 and levels[1] == pytest.approx(levels[0] / 10, rel=0.1) and levels[1] > 0


def test_a_noise_does_not_swallow_the_rest_of_a_reply(monkeypatch):
    """From a recording: the answer about the disk space stopped after a third, and nobody had said anything."""
    import time

    from skydive.audio import tts

    played = []
    monkeypatch.setattr(tts, "_find_audio_player", lambda *_: ["sh", "-c", "cat >/dev/null; sleep 30"])
    speaker = tts.LocalSpeaker(enabled=True)
    real = speaker._play

    def play(pcm, rate, gen):
        played.append(len(pcm))
        real(pcm, rate, gen)

    speaker._play = play
    speaker._gen = 1
    speaker._play(b"\1\0" * 24000 * 10, 24000, 1)
    speaker._playing = (*speaker._playing[:2], time.monotonic() - 4.0)  # four of ten seconds are said
    speaker.interrupt()
    assert not speaker.speaking
    speaker.resume()
    assert speaker.speaking
    time.sleep(0.3)
    assert len(played) == 2 and 6.4 < played[1] / 48000 < 6.7
    speaker.interrupt()
    speaker.stop()  # really stopped meanwhile
    speaker.resume()
    assert not speaker.speaking and len(played) == 2


@pytest.mark.parametrize("text, nothing", [("", 1), ("home", 1), ("open YouTube", 0)])
def test_the_listener_tells_when_it_was_only_a_noise(text, nothing):
    import threading

    from skydive.audio.handsfree import HandsFreeListener

    heard, noises = [], []
    lst = HandsFreeListener(
        transcribe=lambda *_: text, on_text=lambda t, *_: heard.append(t), on_nothing=lambda: noises.append(1), command=["true"]
    )
    lst._queue.put((1, b"", True, False, "Disk space: home is full", 0.1))
    worker = threading.Thread(target=lst._work, daemon=True)
    worker.start()
    worker.join(0.3)
    lst._stop.set()
    assert len(noises) == nothing and len(heard) == 1 - nothing


def test_so_stop_means_stop():
    from skydive.audio.handsfree import is_stop

    assert is_stop("So stop.") and is_stop("So, stop it now")
    assert not is_stop("so stop the recording")


def test_only_an_answer_counts_while_a_question_is_open():
    """The echo of "curl -sL https" was queued as the next request, once for each question."""

    def heard(text):
        return VoiceRouter().route(text, busy=True, confirming=True, take_next=True)[0]

    assert heard("and curl SLHTT.") == heard("Pearl SL HDT.") == "ignore"
    assert heard("yes") == "yes"
    assert heard("no") == "no"
    assert heard("no, use the other page") == "steer"
    assert heard("Hey TuxDive, open the terminal") == "steer"
    assert VoiceRouter().route("open the terminal", busy=True, take_next=True)[0] == "next"


def test_spoken_question_leaves_out_the_command():
    from skydive.audio.spoken import spoken_reason

    said = spoken_reason("dangerous shell command (curl -sL https://moodi.org/events | pyth)")
    assert "curl" not in said and "http" not in said and "dangerous" in said
    assert spoken_reason("runs as administrator (sudo)").startswith("runs as administrator")


@pytest.mark.parametrize("levels, interrupted", [([0x01], 0), ([0x20], 1), ([0x01, 0x20], 1)])
def test_only_a_voice_as_loud_as_the_user_interrupts_a_reply(monkeypatch, levels, interrupted):
    """From voice.log: ten quiet sounds in the room made one answer pause again and again."""

    class Voice:
        def __call__(self, frame):
            return 1.0 if max(frame) > 0 else 0.0

    monkeypatch.setattr("skydive.audio.handsfree._Silero", Voice)
    n = FRAME_BYTES
    sound = "+".join(f"bytes([0,{lvl}])*({n}//2)*30" for lvl in levels)
    code = f"import sys,time;w=sys.stdout.buffer;w.write(bytes({n}*10)+{sound}+bytes({n}*60));w.flush();time.sleep(20)"
    router = VoiceRouter()
    router.route("Hey TuxDive, open Canva", loudness=0.2)
    starts, heard = [], []
    listener = HandsFreeListener(
        transcribe=lambda *_: "what a nice day",
        on_text=lambda _t, _ms, _c, loudness: heard.append(loudness),
        on_speech_start=lambda: starts.append(1),
        is_quiet=router.is_quiet,
        own_speech=lambda: "The university has a good reputation",
        command=[sys.executable, "-c", code],
    )
    listener.start()
    end = time.monotonic() + 10
    while not heard and time.monotonic() < end:
        time.sleep(0.02)
    listener.stop()
    assert len(heard) == 1 and len(starts) == interrupted


def test_own_voice_does_not_keep_an_utterance_open():
    seg = Segmenter(lambda _f: 0.9)
    frame = b"\x00\x10" * (FRAME_BYTES // 2)
    for _ in range(12):
        seg.feed(frame, over_speech=True, user=True)
    assert seg.active
    assert any(seg.feed(frame, over_speech=True, user=False) for _ in range(40))
