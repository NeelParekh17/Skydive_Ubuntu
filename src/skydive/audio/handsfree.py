"""Hands-free voice: listen continuously, find where speech starts and ends, act on "Hey Skydive …".

Everything here stays on this computer: speech is found by the Silero model bundled with
faster-whisper and transcribed by a local model. Speech that is not addressed to Skydive is
dropped right after the wake phrase check; it is never logged, saved or sent anywhere.
"""

from __future__ import annotations

import queue
import re
import subprocess
import threading
import time
from typing import Callable

from .recorder import (
    SAMPLE_RATE,
    _recorder_command,
    compute_rms_level,
    echo_cancel_sink,
    echo_cancel_source,
    load_echo_cancel_module,
    unload_echo_cancel_module,
)

FRAME_BYTES = 1024  # 512 samples (32 ms), the size the Silero model expects
FRAME_S = 0.032
START_FRAMES = 3  # ~100 ms of speech opens an utterance
PRE_ROLL_FRAMES = 14  # keep ~450 ms before that, so the first word is not clipped
END_SILENCE_S = 0.9  # a pause this long ends a request
END_SILENCE_SHORT_S = 0.45  # for "stop" / "yes" / "no"
MAX_UTTERANCE_S = 25.0
QUIETER_THAN_SPEAKER = 0.1  # 20 dB below the speaker: background voices do not keep a request open
ARMED_S = 10.0
UNFINISHED_S = 4.0

LOCAL_STT = {"parakeet", "local", "faster-whisper", "whisper", "whisper-local", "fake"}

_WAKE = re.compile(
    r"\b(?:hey|hay|hi|hello|ok|okay)[\s,.!-]*(?:sky[\s-]?(?:dive|dives|dived|diver|drive|dave)|skype dive)\b[\s,.!?:-]*",
    re.I,
)
_STOP = {"stop", "stop it", "stop now", "stop that", "stop stop", "cancel", "cancel that", "cancel it", "abort", "never mind", "nevermind"}  # fmt: skip
_STOP_MISHEARD = {"stab", "stub", "stopped", "stop it stop", "stopp"}  # one short word is easy to mishear
_YES = {"yes", "yeah", "yep", "yes please", "yes go ahead", "go ahead", "allow", "allow it", "allow now", "yes allow", "yes allow it", "yes do it", "do it", "confirm", "approve", "approved"}  # fmt: skip
_NO = {"no", "nope", "no thanks", "dont", "do not", "no dont", "deny", "dont do it", "no cancel", "no stop"} | _STOP
# "Stop" in the ways people say it: a stopping word, and around it only words that add nothing
_STOP_WORDS = frozenset("stop stopp cancel abort halt quiet silence enough".split())
_STOP_EXTRA = frozenset(
    "please now it that thats this everything all talking speaking reading task the your you are doing what okay ok hey oh no just wait"
    " right immediately be shut up skydive skydives sky dive and i said he hes here heres".split()
)
_LOOSE_STOP = re.compile(r"(?<!dont )(?<!not )\b(?:stop|cancel|shut up|be quiet)\b(?:\s+\w+){0,3}$")
_END = {"thats all", "that is all", "thats it", "thats all for now", "im done", "stop listening", "go to sleep", "goodbye"}
# Said without the wake phrase, these are small talk, not requests
_FILLER = set("ok okay yeah yes yep no nope thanks thank you hmm um uh so well right alright good great nice cool wow oh hey hi hello bye sure perfect very much i see it".split())
# One word is usually noise or small talk, except these
_ONE_WORD = set("enter return backspace escape delete undo redo copy paste cut save refresh reload back forward up down left right scroll next previous tab space play pause mute unmute maximize minimize close continue again more louder quieter".split())

# The wake phrase as the speech model sometimes hears it; only trusted as a whole utterance or in a conversation
_WAKE_MISHEARD = re.compile(r"^\W*(?:(?:here'?s|hey'?s|he'?s|hear)\s+)?sky[\s-]?dive\b[\s,.!?:-]*", re.I)

# Requests that could do harm if they were really background speech, so they take a "yes" first.
# The word must be what is asked for: "delete this" and "post it", not "close this post".
_SENDS = r"(?:send|submit|post|publish|reply|forward|tweet|share|broadcast|message|e-?mail|mail|text|call)"
_HARMS = (
    r"(?:delete|remove|erase|trash|purge|wipe|destroy|drop(?![\s-]?down)|uninstall|format|revoke|reset|"
    r"pay|purchase|buy|checkout|order|subscribe|donate|transfer|wire|"
    r"upload|push|commit|merge|install|shut\s?down|reboot|restart|power\s+off|empty|clear|(?:sign|log)\s+out)"
)
_THING = r"(?:it|this|that|these|those|them|the|my|all|every\w*)"
_RISKY = re.compile(
    rf"(?:^\W*|[,;.:]\s*|\b(?:and|then|please|now|also|just|to|you)\s+)(?:{_SENDS}|{_HARMS})\b"
    rf"|\b(?:send|{_HARMS})\s+{_THING}\b"
    rf"|\b(?:click|press|tap|hit|select|choose)\b.{{0,40}}?\b{_HARMS}\b"
    r"|\bcreate\s+(?:(?:new|pull|your|an?|the)\s+)*(?:repository|repo|account|organi[sz]ation|issue|request|release|event)\b"
    r"|\b(?:password|passcode|otp|cvv|credit\s+card)\b"
    r"|\b(?:enviar|eliminar|borrar|pagar|comprar|envoyer|supprimer|payer|acheter|senden|l[oö]schen|bezahlen|kaufen)\b",
    re.I,
)
_UNFINISHED = re.compile(r"(?:,|\b(?:and|then|to|in|on|the|a|an|with|for|from|of|into|called|named|that|or|my))[\s.…]*$", re.I)


def is_local_stt(spec: str) -> bool:
    return spec.split(":", 1)[0].strip().lower() in LOCAL_STT


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z\s]", " ", text.lower().replace("'", "").replace("’", "")).split())


def is_stop(text: str) -> bool:
    """True if this is only a wish to stop: "stop", "please stop talking", "Hey Skydive, stop it now"; not "stop the timer"."""
    words = _plain(text).split()
    if not words or len(words) > 10:
        return False
    core = bool(_STOP_WORDS & set(words)) or "shut up" in " ".join(words)
    return core and set(words) <= _STOP_WORDS | _STOP_EXTRA


class VoiceRouter:
    """Decides what a finished utterance means. No audio, no threads: easy to test."""

    def __init__(self) -> None:
        self.armed_until = 0.0  # the next words are a request, whatever they are
        self.follow_until = 0.0  # after a voice task: likely follow-ups count, risky ones need the phrase
        self._follow_cap = 0.0
        self._held = ""
        self._held_unaddressed = False
        self._asked = ""  # risky follow-up waiting for a yes

    def follow(self, seconds: float) -> None:
        self.follow_until = time.monotonic() + seconds
        self._follow_cap = self.follow_until + MAX_UTTERANCE_S

    def hold_open(self) -> None:
        """Someone is still talking: do not run out mid-sentence (but a TV cannot keep follow-ups open forever)."""
        soon = time.monotonic() + 2.0
        if self.armed_until:
            self.armed_until = max(self.armed_until, soon)
        if self.follow_until:
            self.follow_until = max(self.follow_until, min(soon, self._follow_cap))

    def arm(self, seconds: float = ARMED_S) -> None:
        self.armed_until = time.monotonic() + seconds

    def disarm(self) -> None:
        self.armed_until = self.follow_until = 0.0
        self._held = ""
        self._held_unaddressed = False
        self._asked = ""

    @property
    def armed(self) -> bool:
        return time.monotonic() < self.armed_until

    @property
    def following(self) -> bool:
        return time.monotonic() < self.follow_until

    @property
    def listening(self) -> bool:
        return self.armed or self.following

    def route(self, text: str, *, busy: bool = False, confirming: bool = False) -> tuple[str, str]:
        """Return (action, text); action is ignore | unsure | stop | yes | no | armed | ask | steer | command.

        "unsure" is speech during a conversation that is too short to act on; "ignore" was not for Skydive.
        When `busy=True`, an addressed utterance returns "steer" so the running task pivots cleanly."""
        wakes = list(_WAKE.finditer(text))
        if not wakes and (m := _WAKE_MISHEARD.match(text)) and (self.listening or (m.end() == len(text) and " " in m[0].strip())):
            wakes = [m]
        said = text[wakes[-1].end() :].strip() if wakes else text.strip()
        plain = _plain(said)
        stop = is_stop(text) or plain in _STOP
        if confirming and busy and stop and "stop" in plain.split():
            self.disarm()
            return "stop", ""  # the whole task, not only this step
        if confirming and (plain in _NO or stop):
            return "no", ""
        if confirming and plain in _YES:
            return "yes", ""
        if self._asked and not busy and self.listening:
            asked, self._asked = self._asked, ""
            if plain in _YES:
                self.disarm()
                return "command", asked
            if plain in _NO:
                return "no", ""
        if not busy and plain in _END and (wakes or self.listening):
            self.disarm()
            return "stop", ""
        if (stop and (busy or wakes or self.listening)) or (busy and plain in _STOP_MISHEARD):
            self.disarm()
            return "stop", ""
        unaddressed = not wakes and not self.armed
        if unaddressed:
            if busy or not self.following:
                return "ignore", ""
            if plain and set(plain.split()) <= _FILLER:
                return "ignore", ""
            if len(said.split()) < 2 and plain not in _ONE_WORD:
                return ("unsure", said) if plain else ("ignore", "")
        unaddressed = unaddressed or (self._held_unaddressed and not wakes)
        if not plain and not re.search(r"\w", said):
            if wakes:
                self.arm()
                return "armed", ""
            return "ignore", ""
        said = f"{self._held} {said}".strip()
        if unaddressed and _RISKY.search(said):
            self._held, self._held_unaddressed, self.armed_until = "", False, 0.0
            self._asked = said
            self.follow_until = max(self.follow_until, time.monotonic() + ARMED_S)
            return "ask", said
        if _UNFINISHED.search(said):  # "open Firefox and …": the speaker is still thinking
            self._held, self._held_unaddressed = said, unaddressed
            self.arm(UNFINISHED_S)
            return "armed", said
        self.disarm()
        if busy:
            return "steer", said
        return "command", said

    def expired(self) -> str | None:
        """Call regularly: the held unfinished request once its wait is over ('' = armed but nothing said)."""
        if self.armed or not (self.armed_until or self.follow_until):
            return None
        held = self._held
        if not held and self.following:
            self.armed_until = 0.0
            return None
        self.disarm()
        return re.sub(r"[\s,.…]+$", "", held)


class _Silero:
    """Streaming use of the voice detector that ships with faster-whisper (CPU, well under 1 ms per frame)."""

    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        import numpy as np

        self._h = np.zeros((1, 1, 128), dtype="float32")
        self._c = np.zeros((1, 1, 128), dtype="float32")
        self._context = np.zeros(64, dtype="float32")

    def __call__(self, frame: bytes) -> float:
        import numpy as np

        audio = np.frombuffer(frame, dtype=np.int16).astype("float32") / 32768.0
        x = np.concatenate([self._context, audio])[None, :]
        out, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = audio[-64:]
        return float(np.asarray(out).ravel()[0])


class Segmenter:
    """Feeds on fixed frames, returns the PCM of an utterance when the speaker has finished."""

    def __init__(self, speech_prob: Callable[[bytes], float]):
        self._prob = speech_prob
        self.end_silence_s = END_SILENCE_S
        self.reset()

    def reset(self) -> None:
        self._pre: list[bytes] = []
        self._buf: list[bytes] = []
        self._voiced = 0
        self._silent = 0
        self._peak = 0.0
        self.active = False
        if hasattr(self._prob, "reset"):
            self._prob.reset()

    def feed(self, frame: bytes) -> bytes | None:
        level = compute_rms_level(frame)
        prob = self._prob(frame)
        if not self.active:
            self._pre = (self._pre + [frame])[-PRE_ROLL_FRAMES:]
            self._voiced = self._voiced + 1 if prob >= 0.5 else 0
            self._peak = max(self._peak, level) if self._voiced else 0.0
            if self._voiced >= START_FRAMES:
                self.active, self._buf, self._silent = True, self._pre, 0
                self._pre = []
            return None
        self._buf.append(frame)
        # Once speaking, a lower score still counts as speech; much quieter sound does not
        if prob >= 0.35 and level >= self._peak * QUIETER_THAN_SPEAKER:
            self._silent = 0
            self._peak = max(self._peak, level)
        else:
            self._silent += 1
        if self._silent * FRAME_S >= self.end_silence_s or len(self._buf) * FRAME_S >= MAX_UTTERANCE_S:
            pcm = b"".join(self._buf)
            self.reset()
            return pcm
        return None


def stop_word_stt(fallback: Callable[[bytes, int], str]) -> Callable[[bytes, int], str]:
    """A small speech model for StopSpotter. It runs on the processor (~0.4 s per look): the graphics card is often
    full with the other voice models, and running out of memory there would take those down too."""
    model = None
    failed = False

    def transcribe(pcm: bytes, rate: int) -> str:
        nonlocal model, failed
        if not failed:
            try:
                import numpy as np
                from faster_whisper import WhisperModel

                model = model or WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=4)
                segments, _ = model.transcribe(
                    np.frombuffer(pcm, dtype=np.int16).astype("float32") / 32768.0,
                    language="en",
                    beam_size=1,
                    without_timestamps=True,
                    condition_on_previous_text=False,
                    max_new_tokens=24,
                )
                return " ".join(seg.text.strip() for seg in segments if seg.no_speech_prob < 0.8).strip()
            except Exception:
                failed = True  # not installed, or no internet for the first download
        return fallback(pcm, rate)

    return transcribe


class StopSpotter:
    """Hears "stop" while Skydive speaks or works, without waiting for a pause in the sound.

    The normal listener is deaf while Skydive speaks, and it only looks at finished utterances. This one looks at the
    last moments of sound several times a second and knows a single word. It listens to the echo-cancelled
    microphone if there is one, so it does not hear Skydive's own voice.
    """

    WINDOW_FRAMES = 60  # ~1.9 s
    MIN_VOICED = 5  # ~160 ms of speech
    EVERY_S = 0.1

    def __init__(
        self,
        *,
        transcribe: Callable[[bytes, int], str],
        on_stop: Callable[[], None],
        busy: Callable[[], bool],
        speaking: Callable[[], str],
        command: Callable[[], list[str]] | None = None,
        speech_prob: Callable[[bytes], float] | None = None,
    ):
        self._transcribe = transcribe
        self._on_stop = on_stop
        self._busy = busy
        self._speaking = speaking  # what is being said right now, or ""
        self._command = command or (lambda: _recorder_command(echo_cancel=bool(echo_cancel_source())))
        self._prob = speech_prob
        self._end = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="skydive-stop-spotter", daemon=True).start()

    def stop(self) -> None:
        self._end.set()
        if (proc := self._proc) is not None and proc.poll() is None:
            proc.terminate()

    def _needed(self) -> bool:
        return not self._end.is_set() and (self._busy() or bool(self._speaking()))

    def heard(self, text: str, speaking: str) -> bool:
        if is_stop(text):
            return not speaking or not _STOP_WORDS & set(_plain(text).split()) & set(_plain(speaking).split())
        if not speaking:
            return False
        # Mixed with remains of Skydive's own voice: the word counts unless Skydive is saying it itself
        m = _LOOSE_STOP.search(_plain(text))
        return bool(m) and m[0].split()[0] not in _plain(speaking).split()

    def _loop(self) -> None:
        try:
            self._prob = self._prob or _Silero()
            self._transcribe(b"\x40\x00\x40\xff" * (SAMPLE_RATE // 2), SAMPLE_RATE)  # loads the model before it is needed
        except Exception:
            return  # the normal listener reports this
        while not self._end.is_set():
            if not self._needed():
                self._end.wait(0.05)
                continue
            try:
                self._proc = subprocess.Popen(self._command(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self._watch(self._proc)
            except Exception:
                self._end.wait(1.0)
            finally:
                if self._proc is not None:
                    if self._proc.poll() is None:
                        self._proc.terminate()
                    self._proc.wait()
            if self._needed():
                self._end.wait(0.3)  # the microphone went away

    def _watch(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None and self._prob is not None
        if hasattr(self._prob, "reset"):
            self._prob.reset()
        window: list[tuple[bytes, bool]] = []
        fresh = 0  # frames with speech that were not looked at yet
        next_look = 0.0
        while self._needed():
            frame = proc.stdout.read(FRAME_BYTES)
            if len(frame) < FRAME_BYTES:
                return
            voiced = self._prob(frame) >= 0.4
            window = [*window, (frame, voiced)][-self.WINDOW_FRAMES :]
            fresh += voiced
            now = time.monotonic()
            if not fresh or now < next_look or sum(v for _, v in window) < self.MIN_VOICED:
                continue
            speaking = self._speaking()
            try:
                text = self._transcribe(b"".join(f for f, _ in window), SAMPLE_RATE)
            except Exception:
                text = ""
            fresh, took = 0, time.monotonic() - now
            next_look = time.monotonic() + max(self.EVERY_S, took / 4)  # slow computers look less often
            if text and self.heard(text, speaking) and self._needed():
                window = []
                self._on_stop()


class HandsFreeListener:
    """Microphone thread + transcription thread around Segmenter."""

    def __init__(
        self,
        *,
        transcribe: Callable[[bytes, int], str],
        on_text: Callable[[str, float], None],
        on_tick: Callable[[], None] = lambda: None,
        on_error: Callable[[str], None] = lambda _m: None,
        is_muted: Callable[[], bool] = lambda: False,
        quick_replies: Callable[[], bool] = lambda: False,
        on_level: Callable[[float], None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        echo_cancel: bool = False,
        use_cancelled: bool = True,
        command: list[str] | None = None,
    ):
        self._transcribe = transcribe
        self._on_text = on_text
        self._on_tick = on_tick
        self._on_error = on_error
        self._is_muted = is_muted
        self._quick = quick_replies
        self._on_level = on_level
        self._on_speech_start = on_speech_start
        self._echo_cancel = echo_cancel
        self._use_cancelled = use_cancelled  # False: set up echo cancellation, but listen to the plain microphone
        self.echo_cancel_sink = ""  # set by start() when echo cancellation works
        self._aec_module_id = ""
        self._command = command
        self._stop = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        self.speaking = False  # someone is talking right now
        self.pending = 0  # utterances waiting for a transcript
        self._started = False

    @property
    def running(self) -> bool:
        return self._started and not self._stop.is_set()

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if self._echo_cancel and self._command is None:
            self._aec_module_id = load_echo_cancel_module()
            self.echo_cancel_sink = (echo_cancel_sink() or "") if echo_cancel_source() else ""
        threading.Thread(target=self._listen, name="skydive-handsfree", daemon=True).start()
        threading.Thread(target=self._work, name="skydive-handsfree-stt", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if (proc := self._proc) is not None and proc.poll() is None:
            proc.terminate()
        if self._aec_module_id:
            unload_echo_cancel_module(self._aec_module_id)
            self._aec_module_id = ""

    def _listen(self) -> None:
        try:
            segmenter = Segmenter(_Silero())
        except Exception as exc:
            self._stop.set()
            self._on_error(f"Hands-free voice could not start: {exc}")
            return
        failures = 0
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(
                    self._command or _recorder_command(echo_cancel=self._echo_cancel and self._use_cancelled),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                self._stop.set()
                self._on_error(f"Microphone error: {exc}")
                return
            got_audio = self._read(self._proc, segmenter)
            if self._proc.poll() is None:
                self._proc.terminate()
            self._proc.wait()
            # Microphone unplugged or sound server restarted: try again
            failures = 0 if got_audio else failures + 1
            if failures == 3:
                self._on_error("No sound from the microphone; hands-free voice keeps retrying.")
            self._stop.wait(min(10.0, 1.0 + failures))

    def _read(self, proc: subprocess.Popen[bytes], segmenter: Segmenter) -> bool:
        assert proc.stdout is not None
        segmenter.reset()
        count, muted_until = 0, 0.0
        while not self._stop.is_set():
            frame = proc.stdout.read(FRAME_BYTES)
            if len(frame) < FRAME_BYTES:
                break
            count += 1
            if count % 8 == 0:
                self._on_tick()
            now = time.monotonic()
            if self._is_muted():
                muted_until = now + 0.3  # let the room echo of Skydive's own voice fade
            if now < muted_until:
                if segmenter.active or segmenter._pre:
                    segmenter.reset()
                self.speaking = False
                continue
            segmenter.end_silence_s = END_SILENCE_SHORT_S if self._quick() else END_SILENCE_S
            was_active = segmenter.active
            pcm = segmenter.feed(frame)
            if not was_active and segmenter.active and self._on_speech_start is not None:
                try:
                    self._on_speech_start()
                except Exception:
                    pass
            if pcm is not None:
                self.pending += 1
                try:
                    self._queue.put_nowait(pcm)
                except queue.Full:
                    self.pending -= 1
            self.speaking = segmenter.active
            if self._on_level and count % 2 == 0:
                self._on_level(compute_rms_level(frame) if segmenter.active else 0.0)
        self.speaking = False
        return count > 0

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                pcm = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            t0 = time.perf_counter()
            try:
                text = self._transcribe(pcm, SAMPLE_RATE)
                if text and not self._stop.is_set():
                    self._on_text(text, (time.perf_counter() - t0) * 1000)
            except Exception as exc:
                self._on_error(f"Voice error: {exc}")
            finally:
                self.pending -= 1


