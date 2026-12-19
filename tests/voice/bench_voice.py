"""Measure Skydive's hands-free voice on this computer: what it hears, what it ignores and how long it takes.

    .venv/bin/python tests/voice/bench_voice.py --stt local:large-v3-turbo --out /tmp/voice.json

Speech comes from Kokoro voices (or --recordings DIR with NN.wav files of the numbered COMMANDS, in your own voice) and
goes through the real speech detector, pause detection, speech-to-text and wake phrase router. Nothing is played aloud,
the microphone is not used and nothing on the desktop is touched. Synthetic speech is clearer than people in a room.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from skydive.audio.handsfree import (
    FRAME_BYTES, HandsFreeListener, Segmenter, StopSpotter, VoiceRouter, _Silero, stop_word_stt,
)  # fmt: skip
from skydive.audio.stt import _pcm_to_float32_16k, get_stt, read_wav_file
from skydive.audio.tts import kokoro_device, synthesize_kokoro_pcm
from skydive.config import Config

RATE = 16000
VOICES = ["af_heart", "am_michael", "bf_emma", "bm_george", "hf_alpha", "hm_omega"]  # US, UK and Indian speakers
# (request, details that must survive; alternatives separated by |)
COMMANDS: list[tuple[str, list[str]]] = [
    ("scroll down", ["scroll down"]),
    ("open Firefox", ["firefox"]),
    ("next tab", ["next tab"]),
    ("zoom in", ["zoom in"]),
    ("go back", ["go back"]),
    ("close this window", ["close", "window"]),
    ("show numbers", ["show numbers"]),
    ("click twelve", ["click", "12|twelve"]),
    ("open YouTube in Chrome", ["youtube", "chrome"]),
    ("open the terminal", ["terminal"]),
    ("take a screenshot", ["screenshot|screen shot"]),
    ("undo last step", ["undo", "last step"]),
    ("search for Ubuntu twenty four point zero four release notes", ["ubuntu", "24 ?04", "release notes"]),
    ("play the video about the solar system", ["play", "video", "solar system"]),
    ("set the volume to thirty percent", ["volume", "30|thirty"]),
    ("write an email to Rahul saying I will be ten minutes late", ["e ?mail", "rahul", "10|ten", "late"]),
    ("open the Downloads folder and sort it by date", ["downloads?", "sort", "date"]),
    ("rename this file to final report", ["rename", "final report"]),
    ("create a folder called holiday photos on the desktop", ["folder", "holiday photos", "desktop"]),
    ("open LibreOffice Writer and start a new letter", ["libre ?office", "writer", "letter"]),
    ("sum column B and put the total in cell B twenty", ["sum", "column b", "b ?20|b twenty"]),
    ("make the first paragraph bold", ["first paragraph", "bold"]),
    ("find the cheapest flight from Mumbai to Delhi next Friday", ["cheapest", "mumbai", "delhi", "friday"]),
    ("add milk, eggs and bread to my shopping list", ["milk", "eggs", "bread", "shopping list"]),
    ("turn on dark mode in settings", ["dark mode", "settings"]),
    ("ask Claude Code to fix the tests in my project", ["claude code", "fix", "tests?"]),
    ("run git status in the terminal", ["git status", "terminal"]),
    ("switch to the second workspace", ["second|2nd", "work ?space"]),
    ("download the PDF and open it", ["download", "pdf", "open"]),
    ("reply to Priya that the meeting moved to three thirty", ["priya", "meeting", "3 ?30|three thirty"]),
    ("set a timer for fifteen minutes", ["timer", "15|fifteen"]),
    ("convert this song to an MP3 file", ["convert", "mp ?3"]),
    ("change all the places that say text to test", ["text", "test"]),
    ("mute the microphone", ["mute", "microphone"]),
    ("compare the prices of these two laptops", ["compare", "prices", "laptops"]),
    ("open Visual Studio Code in the skydive folder", ["visual studio code|vs ?code", "folder"]),
]  # fmt: skip
NOT_FOR_US = [
    "I went skydiving last summer and it was great.", "Hey Siri, what is the weather today?", "Okay Google, play some music.",
    "The sky dived into darkness after sunset.", "Can you pass me the salt please?", "We should open the window, it is hot in here.",
    "He said he would close the deal on Friday.", "Let's go back to the hotel.", "Scroll down a little, I want to read that.",
    "She wants to skydive for her birthday.", "Hey, are you coming to dinner tonight?", "Delete that photo, it looks terrible.",
    "The next train leaves at ten past five.", "Breaking news, the minister has resigned this morning.", "Yes, I think that is a good idea.",
    "Hi Sky, how was your drive?", "Okay, so the sky was clear and we drove home.", "Alexa, set a timer for ten minutes.",
    "Skype keeps crashing on my old laptop.", "Hello everyone and welcome back to the channel.",
]  # fmt: skip
BUSY_TALK = [
    "Did the bus stop near the station?", "Don't stop me now, I am having a good time.", "We can cancel the subscription next month.",
    "The bus stop is across the road.", "I could not stop laughing.", "He works as a quality manager.",
    "Please do not cancel the meeting.", "The rain should stop by evening.",
]  # fmt: skip
STOPS = ["stop", "Hey Skydive, stop", "please stop", "cancel that"]
PAUSED = [
    ("Hey Skydive, open the Downloads folder", "then sort the files by date", "date"),
    ("Hey Skydive, search for flights to Delhi", "leaving next Friday", "friday"),
    ("Hey Skydive, write an email to Rahul", "saying the meeting is tomorrow", "tomorrow"),
    ("Hey Skydive, make a new folder", "call it holiday photos", "holiday"),
    ("Hey Skydive, play the video", "the one about the solar system", "solar"),
]
NUM = {"zero": "0", "four": "4", "ten": "10", "twelve": "12", "fifteen": "15", "twenty": "20", "thirty": "30", "three": "3"}


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def words(text: str) -> list[str]:
    out = [NUM.get(w, w) for w in norm(text).split()]
    return norm(" ".join(out).replace("20 4 point 0 4", "24 04").replace("3 30", "330")).split()


def word_errors(want: str, got: str) -> tuple[int, int]:
    a, b = words(want), words(got)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1], len(a)


def details_ok(details: list[str], got: str) -> bool:
    return all(re.search(rf"\b(?:{d})\b", norm(got)) for d in details)


_said: dict[tuple[str, str], np.ndarray] = {}


def say(text: str, voice: str) -> np.ndarray:
    if (key := (text, voice)) not in _said:
        x = _pcm_to_float32_16k(*synthesize_kokoro_pcm(text, voice=voice))
        loud = np.flatnonzero(np.abs(x) > 0.01 * np.abs(x).max())
        x = x[loud[0] : loud[-1] + 1]  # the true end of the speech, for timing
        _said[key] = (x * (0.06 / np.sqrt((x**2).mean()))).astype("float32")
    return _said[key]


class Room:
    """Echo of a small room plus other people talking in the background."""

    def __init__(self) -> None:
        rng = np.random.default_rng(7)
        n = int(0.35 * RATE)
        ir = rng.standard_normal(n) * np.exp(-6.9 * np.arange(n) / n) * 0.06
        ir[0] = 1.0
        self.ir = ir
        talk = [np.concatenate([say(t, v) for t in NOT_FOR_US[i::4]] * 4) for i, v in enumerate(["af_bella", "am_adam", "bf_isabella", "am_puck"])]
        n = min(map(len, talk))
        b = sum(t[:n] for t in talk)
        self.babble = b / np.sqrt((b**2).mean())
        self.rng = rng

    def __call__(self, x: np.ndarray, snr: float | None, lead: float = 0.7, tail: float = 1.6) -> bytes:
        speech = np.sqrt((x**2).mean())
        if snr is not None:
            x = np.convolve(x, self.ir)[: len(x)]
        x = np.concatenate([np.zeros(int(lead * RATE)), x, np.zeros(int(tail * RATE))])
        if snr is None:
            x = x + self.rng.standard_normal(len(x)) * 0.0004
        else:
            at = int(self.rng.integers(0, len(self.babble) - len(x)))
            x = x + self.babble[at : at + len(x)] * speech * 10 ** (-snr / 20)
        return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


closed_at: list[float] = []  # when each utterance of the last clip was taken as finished, in seconds


def utterances(pcm: bytes, detector: Segmenter) -> list[tuple[bytes, bool, float]]:
    detector.reset()
    closed_at.clear()
    pcm += b"\0" * (-len(pcm) % FRAME_BYTES)
    out = []
    for i in range(0, len(pcm), FRAME_BYTES):
        if u := detector.feed(pcm[i : i + FRAME_BYTES]):
            out.append((u, detector.continued, detector.loudness))
            closed_at.append((i + FRAME_BYTES) / 32000)
    return out


def hear(pcm: bytes, detector: Segmenter, stt, *, busy: bool = False, working: bool = False) -> tuple[list[tuple[str, str]], list[str]]:
    router, acts, texts = VoiceRouter(), [], []
    for u, continues, loudness in utterances(pcm, detector):
        if text := stt(u, RATE):
            texts.append(text)
            now_busy = busy or (working and any(a == "command" for a, _ in acts))
            acts.append(router.route(text, busy=now_busy, continues=continues, loudness=loudness))
    if router.armed and (held := router._held):
        acts.append(("command", held))
    return acts, texts


def pct(values: list[float], p: float) -> float:
    return round(sorted(values)[round(p * (len(values) - 1))], 1) if values else 0.0


def summary(ms: list[float]) -> dict[str, float]:
    return {"n": len(ms), "median_ms": round(statistics.median(ms), 1) if ms else 0.0, "p95_ms": pct(ms, 0.95)}


PACED = """
import sys, time
d = open(sys.argv[1], 'rb').read(); t = time.monotonic(); n = 1024
for i in range(0, len(d), n):
    time.sleep(max(0, t + (i + n) / 32000 - time.monotonic()))
    sys.stdout.buffer.write(d[i:i + n].ljust(n, b'\\0')); sys.stdout.buffer.flush()
time.sleep(60)
"""


def live(pcm: bytes, speech_end_s: float, start) -> float | None:
    """Play PCM to the real listener at normal speed; ms from the end of speech until `start`'s callback fires."""
    with tempfile.NamedTemporaryFile(suffix=".raw") as f:
        f.write(pcm)
        f.flush()
        fired, done = [], threading.Event()
        first = [0.0]

        def callback(*_a) -> None:
            fired.append(time.monotonic())
            done.set()

        worker = start([sys.executable, "-c", PACED, f.name], callback, first)
        done.wait(len(pcm) / 32000 + 8)
        worker.stop()
        return (fired[0] - first[0] - speech_end_s) * 1000 if fired and first[0] else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stt", default="local:base")
    ap.add_argument("--out", default="")
    ap.add_argument("--recordings", default="", help="folder with 01.wav ... 36.wav: you saying 'Hey Skydive, <command>'")
    a = ap.parse_args()
    backend = get_stt(a.stt, Config(stt=a.stt, stt_language="en"))
    stt_ms: list[float] = []

    def stt(pcm: bytes, rate: int) -> str:
        t = time.perf_counter()
        text = asyncio.run(backend.transcribe(pcm, rate))
        stt_ms.append((time.perf_counter() - t) * 1000)
        return text

    detector, room = Segmenter(_Silero()), Room()
    stt(room(say("warm up please", "af_heart"), None), RATE)
    stt_ms.clear()
    res: dict = {"stt": a.stt, "device": getattr(backend, "active_device", "cpu"), "tts_device": kokoro_device(), "commands": {}}
    misses = []

    speakers: list[str] = ["recordings"] if a.recordings else VOICES
    for label, snr in (("quiet", None), ("people talking, 15 dB", 15.0), ("people talking, 8 dB", 8.0)):
        row = {"tried": 0, "answered": 0, "details_right": 0, "errors": 0, "words": 0, "by_voice": {}}
        waits = []
        for voice in speakers:
            ok = 0
            for i, (text, details) in enumerate(COMMANDS, 1):
                if a.recordings:
                    if not (wav := Path(a.recordings) / f"{i:02d}.wav").exists():
                        continue
                    speech = _pcm_to_float32_16k(*read_wav_file(wav))
                else:
                    speech = say(f"Hey Skydive, {text}.", voice)
                acts, texts = hear(room(speech, snr, tail=27.0 if snr else 1.6), detector, stt)  # an utterance may last 25 s
                if closed_at:
                    waits.append(closed_at[0] - 0.7 - len(speech) / RATE)
                got = next((s for act, s in acts if act in {"command", "ask"}), "")
                e, n = word_errors(text, got)
                good = details_ok(details, got)
                row["tried"] += 1
                row["answered"] += bool(got)
                row["details_right"] += good
                row["errors"] += min(e, n)
                row["words"] += n
                ok += good
                if not good:
                    misses.append({"where": label, "voice": voice, "said": text, "heard": texts, "actions": acts})
            row["by_voice"][voice] = ok
        row["word_error_pct"] = round(100 * row["errors"] / max(1, row["words"]), 1)
        row["wait_after_speech_s"] = {"median": round(statistics.median(waits), 2), "p95": pct(waits, 0.95), "over_3_s": sum(w > 3 for w in waits)} if waits else {}
        res["commands"][label] = row
        print(label, {k: v for k, v in row.items()}, flush=True)
    res["stt_time"] = summary(stt_ms)
    if a.recordings:
        res["misses"] = misses
        if a.out:
            Path(a.out).write_text(json.dumps(res, indent=1))
        return

    for name, lines, busy in (("idle_talk", NOT_FOR_US, False), ("busy_talk", BUSY_TALK, True)):
        wrong = []
        for voice in VOICES:
            for text in lines:
                acts, texts = hear(room(say(text, voice), None), detector, stt, busy=busy)
                if any(act != "ignore" for act, _ in acts):
                    wrong.append({"voice": voice, "said": text, "heard": texts, "actions": acts})
        res[name] = {"tried": len(VOICES) * len(lines), "wrongly_acted": len(wrong), "cases": wrong}
        print(name, len(wrong), "of", res[name]["tried"], flush=True)

    res["pauses"] = {}
    for gap in (0.4, 0.7, 1.0, 1.5):
        whole = 0
        for voice in VOICES:
            for one, two, key in PAUSED:
                x = np.concatenate([say(one, voice), np.zeros(int(gap * RATE), "float32"), say(two, voice)])
                acts, _ = hear(room(x, None), detector, stt, working=True)
                whole += key in norm(" ".join(s for act, s in acts if act in {"command", "ask", "steer"}))
        res["pauses"][f"{gap:.1f} s"] = {"tried": len(VOICES) * len(PAUSED), "kept_whole": whole}
    print("pauses", res["pauses"], flush=True)
    whole = 0
    for voice in VOICES:  # people often end a sentence much more quietly than they began it
        for text, details in COMMANDS[18:]:
            x = say(f"Hey Skydive, {text}.", voice).copy()
            x *= np.interp(np.arange(len(x)) / len(x), [0, 0.5, 1], [1, 1, 0.3])
            acts, _ = hear(room(x, None), detector, stt)
            whole += details_ok(details, next((s for act, s in acts if act in {"command", "ask"}), ""))
    res["fading_voice"] = {"tried": len(VOICES) * len(COMMANDS[18:]), "details_right": whole}
    print("fading voice", res["fading_voice"], flush=True)

    lead, times, gone = 0.7, [], 0

    def listener(cmd, callback, first):
        def tick() -> None:
            first[0] = first[0] or time.monotonic() - 8 * FRAME_BYTES / 32000  # the first tick comes after 8 frames

        h = HandsFreeListener(transcribe=stt, on_text=callback, on_tick=tick, command=cmd, is_complete=VoiceRouter().complete)
        h.start()
        return h

    for n, (text, _d) in enumerate(COMMANDS[:18]):
        x = say(f"Hey Skydive, {text}.", VOICES[n % 6])
        ms = live(room(x, None, lead=lead), lead + len(x) / RATE, listener)
        times.append(ms) if ms is not None else None
        gone += ms is None
    res["speech_end_to_text"] = {**summary(times), "missed": gone}
    print("speech end -> text", res["speech_end_to_text"], flush=True)

    spot = stop_word_stt(stt)
    spot(room(say("warm up", "af_heart"), None), RATE)
    res["stop"] = {}
    for phrase in STOPS:
        times, gone = [], 0
        for voice in VOICES:
            x = say(phrase, voice)

            def spotter(cmd, callback, first):
                silero = _Silero()

                def prob(frame: bytes) -> float:
                    first[0] = first[0] or time.monotonic() - FRAME_BYTES / 32000
                    return silero(frame)

                ready = threading.Event()

                def look(pcm: bytes, rate: int) -> str:
                    ready.set()
                    return spot(pcm, rate)

                s = StopSpotter(transcribe=look, on_stop=callback, busy=lambda: True, speaking=lambda: "", command=lambda: cmd, speech_prob=prob)
                s.start()
                return s

            ms = live(room(x, None, lead=1.5), 1.5 + len(x) / RATE, spotter)
            times.append(ms) if ms is not None else None
            gone += ms is None
        res["stop"][phrase] = {**summary(times), "missed": gone}
    print("stop", res["stop"], flush=True)

    res["reply_speech"] = {}
    for text in ("Done.", "Opened Firefox.", "I found three flights to Delhi, the cheapest one leaves at nine in the morning."):
        ms = []
        for _ in range(8):
            t = time.perf_counter()
            synthesize_kokoro_pcm(text, voice="af_heart")
            ms.append((time.perf_counter() - t) * 1000)
        res["reply_speech"][text] = summary(ms)
    print("reply", res["reply_speech"], flush=True)
    res["misses"] = misses
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
