"""Hands-free voice: listen continuously, find where speech starts and ends, act on "Hey TuxDive …".

Everything here stays on this computer: speech is found by the Silero model bundled with
faster-whisper and transcribed by a local model. Speech that is not addressed to TuxDive is
dropped right after the wake phrase check; it is never logged, saved or sent anywhere.
"""

from __future__ import annotations

import queue
import re
import subprocess
import threading
import time
from difflib import SequenceMatcher
from typing import Any, Callable

from ..instant import match_instant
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
START_OVER_SPEECH = (6, 12)  # while TuxDive talks: 6 of the last 12 frames, so that a click does not cut it off
PRE_ROLL_OVER_SPEECH = 26  # ~830 ms: it takes longer to be sure then, and the first word still counts
OWN_TAIL_S = 1.0  # the echo of TuxDive's last word arrives after it has finished
MIC_DELAY_FRAMES = 2  # the microphone waits this long, so that what was played is always known before its echo
PRE_ROLL_FRAMES = 14  # keep ~450 ms before that, so the first word is not clipped
END_SILENCE_S = 0.9  # a pause this long ends a request
END_SILENCE_SHORT_S = 0.45  # for "stop" / "yes" / "no"
MAX_UTTERANCE_S = 25.0
QUIETER_THAN_SPEAKER = 0.1  # 20 dB below the speaker: background voices do not keep a request open
BACKGROUND_LEVEL = 0.4  # sound that stays 8 dB below the speaker is other people talking, or a TV
QUIETER_THAN_USER = 0.3  # 10 dB below the user's own voice: someone else in the room, or a TV
LEVEL_FRAMES = 8  # ~250 ms, so that the short gaps between words do not count
EARLY_LOOK_S = 0.3  # transcribe during the pause already: the text is then ready when the request ends
CONTINUES_S = 2.0  # speech this soon after a request still belongs to it
ARMED_S = 10.0
UNFINISHED_S = 4.0
# Spoken before a risky step. It must not hold a word that means yes: the microphone is on and may catch an echo of it.
ASK = "Should I do that?"
ASK_S = 15.0  # a yes or no to "Should I do that?" counts this long
MAYBE_UNFINISHED_S = 1.2  # "open it in …" may go on, but may also be all

OWN_VOICE_MATCH = 0.8  # words heard while TuxDive speaks that are this similar to its own are its echo
# One of these that TuxDive is not saying itself shows that the user talks: "open the events page" over "Opened the events page"
_COMMAND_WORDS = frozenset("open close click press type go show list find search play pause scroll run send write read delete stop no not dont wait instead yes tell switch select choose".split())

LOCAL_STT = {"parakeet", "local", "faster-whisper", "whisper", "whisper-local", "fake"}

_TUX = r"(?:tux|tucks|tuck'?s|tuks|tuk|tuck|tax|tusk|tusks|dux|ducks)"  # "Tux" as speech models write it
_WAKE = re.compile(
    # "Skydive" was the name before TuxDive and still works
    rf"\b(?:hey|hay|hi|hello|ok|okay)[\s,.!-]*(?:{_TUX}[\s-]?(?:dive|dives|dived|diver|drive|dave)"
    r"|sky[\s-]?(?:dive|dives|dived|diver|drive|dave)|skype dive)\b[\s,.!?:-]*",
    re.I,
)
_STOP = {"stop", "stop it", "stop now", "stop that", "stop stop", "cancel", "cancel that", "cancel it", "abort", "never mind", "nevermind"}  # fmt: skip
_STOP_MISHEARD = {"stab", "stub", "stopped", "stop it stop", "stopp"}  # one short word is easy to mishear
_YES = {"yes", "yeah", "yep", "yes please", "yes go ahead", "go ahead", "allow", "allow it", "allow now", "yes allow", "yes allow it", "yes do it", "do it", "confirm", "approve", "approved", "yes do that", "yeah do that", "yeah do it", "yes please do it", "yes please do"}  # fmt: skip
_NO = {"no", "nope", "no thanks", "dont", "do not", "no dont", "deny", "dont do it", "no cancel", "no stop"} | _STOP
# "Stop" in the ways people say it: a stopping word, and around it only words that add nothing
_STOP_WORDS = frozenset("stop stopp cancel abort halt quiet silence enough".split())
_STOP_EXTRA = frozenset(
    "please now it that thats this everything all talking speaking reading task the your you are doing what okay ok hey oh no just wait so"
    " right immediately not wrong be shut up skydive skydives sky dive tuxdive tuxdives tux tucks dive and i said he hes here heres".split()
)
_KEEP_GOING = re.compile(r"\b(?:not|never)\s+(?:to\s+|just\s+)?(?:stop|cancel|abort|halt)\b")  # "do not stop"
_LOOSE_STOP = re.compile(r"(?<!dont )(?<!not )\b(?:stop|cancel|shut up|be quiet)\b(?:\s+\w+){0,3}$")
_END = {"thats all", "that is all", "thats it", "thats all for now", "im done", "stop listening", "go to sleep", "goodbye"}
# Said without the wake phrase, these are small talk, not requests
_FILLER = set("ok okay yeah yes yep no nope thanks thank you hmm um uh so well right alright good great nice cool wow oh hey hi hello bye sure perfect very much i see it fine done acha achha accha".split())
# One word is usually noise or small talk, except these
_ONE_WORD = set("enter return backspace escape delete undo redo copy paste cut save refresh reload back forward up down left right scroll next previous tab space play pause mute unmute maximize minimize close continue again more louder quieter".split())

# The wake phrase as the speech model sometimes hears it; only trusted as a whole utterance or in a conversation
_WAKE_MISHEARD = re.compile(r"^\W*(?:(?:here'?s|hey'?s|he'?s|hear)\s+)?(?:sky|tux|tucks)[\s-]?dive\b[\s,.!?:-]*", re.I)

# Asked about first when said without the wake phrase, in case it was someone else in the room. Asking is a nuisance, so
# only what cannot be undone counts: losing data, paying, publishing, turning the computer off. Not messages: people
# dictate those one after the other. The word must be what is asked for: "delete this", not "close the delete window".
_HARMS = (
    r"(?:delete|remove|erase|trash|purge|wipe|destroy|uninstall|format|revoke|reset|"
    r"pay|purchase|buy|checkout|order|donate|wire|publish|tweet|shut\s?down|reboot|restart|power\s+off)"
)
_THING = r"(?:it|this|that|these|those|them|the|my|all|every\w*)"
_RISKY = re.compile(
    rf"(?:^\W*|[,;.:]\s*|\b(?:and|then|please|now|also|just|to|you)\s+)(?:{_HARMS}\b|(?:post|transfer|empty)\s+{_THING}\b)"
    rf"|\b{_HARMS}\s+{_THING}\b"
    rf"|\b(?:click|press|tap|hit|select|choose)\b.{{0,40}}?\b{_HARMS}\b"
    r"|\b(?:password|passcode|otp|cvv|credit\s+card)\b"
    r"|\b(?:eliminar|borrar|pagar|comprar|supprimer|payer|acheter|l[oö]schen|bezahlen|kaufen)\b",
    re.I,
)
_UNFINISHED = re.compile(r"(?:,|\b(?:and|then|to|in|on|the|a|an|with|for|from|of|into|called|named|that|or|my))[\s.…]*$", re.I)
_MAYBE_UNFINISHED = re.compile(r"\b(?:in|on|for|that|to)[\s.…]*$", re.I)
# These end in such a word and are complete: "log in", "turn the wifi on", "open that", "what is this for"
_COMPLETE = re.compile(
    r"\b(?:(?:log|sign|zoom|check|plug)(?:\s+(?:me|it))?\s+in|(?:turn|switch|put)\s+(?:\w+\s+){1,3}on|(?:go|carry|come|move)\s+on"
    r"|(?:do|open|close|play|stop|read|click|press|copy|save|run|send|delete|undo|show|like|want|try|repeat)(?:\s+(?:me|to|on))?\s+that"
    r"|what\b.*\bfor)[\s.…]*$",
    re.I,
)
# Said during a task, this is about that task and not the next one
_CORRECTS = re.compile(r"^\W*(?:(?:no|wait|sorry|oh)\b[\s,.]*)*(?:no|wait|actually|instead|i\s+(?:meant|mean|said)|not\s+(?:this|that|the|in|on))\b", re.I)


def is_local_stt(spec: str) -> bool:
    return spec.split(":", 1)[0].strip().lower() in LOCAL_STT


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z\s]", " ", text.lower().replace("'", "").replace("’", "")).split())


def is_stop(text: str) -> bool:
    """True if this is only a wish to stop: "stop", "please stop talking", "Hey TuxDive, stop it now"; not "stop the timer"."""
    words = _plain(text).split()
    if not words or len(words) > 10 or _KEEP_GOING.search(" ".join(words)):
        return False
    core = bool(_STOP_WORDS & set(words)) or "shut up" in " ".join(words)
    return core and set(words) <= _STOP_WORDS | _STOP_EXTRA


def repeats_request(text: str, task: str) -> bool:
    """True if `text` only says (a longer part of) the running `task` again, as people do when it seems slow."""
    said, doing = _plain(text).split(), _plain(task).split()
    while said and said[0] in _FILLER | {"please"}:
        said = said[1:]
    return len(said) >= 4 and len(doing) >= 6 and f" {' '.join(said)} " in f" {' '.join(doing)} "


def _words(text: str) -> list[str]:
    """Like _plain, but with the numbers."""
    return re.sub(r"[^a-z0-9\s]", " ", text.lower().replace("'", "").replace("’", "")).split()


def is_own_voice(text: str, spoken: str) -> bool:
    """True if `text`, heard while TuxDive was saying `spoken`, is only a piece of that: a trace of echo, not the user."""
    if not spoken:
        return False
    if f" {_plain(text)} " in f" {_plain(spoken)} ":
        return True
    # An echo is easily misheard by a word: "food indigo 2026" for "Mood Indigo 2026"
    heard, said = _words(text), _words(spoken)
    if len(heard) < 3 or (_COMMAND_WORDS & set(heard)) - set(said):
        return False
    # The fewest changes that turn a piece of `said` into `heard`: a word more or less counts 1, a similar one a part of it
    costs = [0.0] * (len(said) + 1)
    for n, word in enumerate(heard, 1):
        row = [float(n)]
        for i, own in enumerate(said):
            other = 0.0 if word == own else 1 - SequenceMatcher(None, word, own).ratio()
            row.append(min(costs[i] + other, costs[i + 1] + 1, row[i] + 1))
        costs = row
    return min(costs) <= (1 - OWN_VOICE_MATCH) * len(heard) + 1e-9


def _answer(plain: str) -> str:
    """The reply to ASK without the end of that question, which the microphone may have caught: "that yes" is "yes"."""
    said, asked = plain.split(), _plain(ASK).split()
    for n in range(min(len(asked), len(said) - 1), 0, -1):
        if said[:n] == asked[-n:]:
            return " ".join(said[n:])
    return plain


class VoiceRouter:
    """Decides what a finished utterance means. No audio, no threads: easy to test."""

    def __init__(self) -> None:
        self.armed_until = 0.0  # the next words are a request, whatever they are
        self.follow_until = 0.0  # after a voice task: likely follow-ups count, risky ones need the phrase
        self._follow_cap = 0.0
        self._held = ""
        self._held_unaddressed = False
        self._asked = ""  # risky follow-up waiting for a yes
        self._asked_until = 0.0
        self._just_asked = ""  # what the last thing heard was, if it was a request for TuxDive
        self._user_level = 0.0  # how loud the user talks to TuxDive; 0: not known yet

    def complete(self, text: str) -> bool:
        """True if nothing more can be expected: a short built-in command such as "scroll down" or "next tab"."""
        wakes = list(_WAKE.finditer(text))
        said = (text[wakes[-1].end() :] if wakes else text).strip()
        if not (wakes or self.armed) or self._held or (_UNFINISHED.search(said) and not _COMPLETE.search(said)):
            return False
        intent = match_instant(said)
        return is_stop(said) or (intent is not None and intent.kind in {"scroll", "press", "repeat"})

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
    def mid_request(self) -> bool:
        """The user stopped in the middle of a sentence, and the rest is awaited."""
        return bool(self._held) and self.armed

    @property
    def armed(self) -> bool:
        return time.monotonic() < self.armed_until

    @property
    def following(self) -> bool:
        return time.monotonic() < self.follow_until

    @property
    def listening(self) -> bool:
        return self.armed or self.following

    def route(
        self,
        text: str,
        *,
        busy: bool = False,
        confirming: bool = False,
        continues: bool = False,
        take_next: bool = False,
        loudness: float = 0.0,
    ) -> tuple[str, str]:
        """See _route. `continues`: the same voice went on right after the last utterance. `loudness`: 0 if unknown.

        "quiet" is speech far quieter than the user's. Without the wake phrase it is someone else, and not for TuxDive."""
        addressed = bool(_WAKE.search(text))
        invited = self.armed and not self._held  # "Hey TuxDive" was just said, or the microphone button pressed
        if not (addressed or invited or _WAKE_MISHEARD.match(text) or self._stops(text)) and self.is_quiet(loudness):
            return "quiet", ""
        after_request, self._just_asked = self._just_asked, ""
        action, said = self._route(text, busy=busy, confirming=confirming, take_next=take_next)
        if action in {"ignore", "unsure"} and continues and after_request == "next" and busy and not confirming:
            if set(_plain(text).split()) - _FILLER and not _RISKY.search(text):
                action, said = "next", text.strip()
        elif action in {"ignore", "unsure", "next"} and continues and after_request not in {"", "next"} and not confirming:
            more = text.strip()
            words = _plain(more).split()
            if len(words) >= 2 and not set(words) <= _FILLER and not _RISKY.search(more):
                action, said = ("steer" if busy else "command"), more
                if busy:
                    said = f'The request went on: "{more}". Do all of it.'
        self._just_asked = action if action in {"command", "steer", "next"} else ""
        if loudness > 0 and (addressed or action in {"command", "steer", "next", "ask", "yes"}):
            # With the wake phrase it is surely the user, who may have moved or changed the microphone
            known = 0.0 if addressed else self._user_level
            self._user_level = 0.7 * known + 0.3 * loudness if known else loudness
        return action, said

    def is_quiet(self, loudness: float) -> bool:
        """Far quieter than the user: someone else, a TV, or what is left of TuxDive's own echo."""
        return 0 < loudness < self._user_level * QUIETER_THAN_USER

    @staticmethod
    def _stops(text: str) -> bool:
        """Stopping and refusing are always safe, so they count however quietly they are said."""
        answer = _answer(_plain(text))
        return is_stop(text) or is_stop(answer) or answer in _NO or answer in _STOP_MISHEARD

    def _route(
        self, text: str, *, busy: bool = False, confirming: bool = False, take_next: bool = False
    ) -> tuple[str, str]:
        """Return (action, text); action is ignore | unsure | stop | yes | no | armed | ask | steer | next | command.

        "unsure" is speech during a conversation that is too short to act on; "ignore" was not for TuxDive.
        When `busy=True`, an addressed utterance returns "steer" so the running task pivots cleanly.
        `take_next`: the running task was spoken, so the conversation is open and follow-ups need no wake phrase.
        They are judged like those after a task and return "next": to be started when the task ends. A correction
        ("no, the other one") returns "steer"."""
        wakes = list(_WAKE.finditer(text))
        if not wakes and (m := _WAKE_MISHEARD.match(text)) and (self.listening or (m.end() == len(text) and " " in m[0].strip())):
            wakes = [m]
        said = text[wakes[-1].end() :].strip() if wakes else text.strip()
        plain = _plain(said)
        answer = _answer(plain) if confirming or self._asked else plain
        stop = is_stop(text) or is_stop(answer) or answer in _STOP
        if confirming and busy and stop and "stop" in answer.split():
            self.disarm()
            return "stop", ""  # the whole task, not only this step
        if confirming and (answer in _NO or stop):
            return "no", ""
        if confirming and answer in _YES:
            return "yes", ""
        if self._asked and (take_next or not busy) and not (busy and stop) and self.listening:
            if time.monotonic() > self._asked_until:
                self._asked = ""
            elif answer in _YES:
                asked = self._asked
                self.disarm()
                return ("next" if busy else "command"), asked
            elif answer in _NO:
                self._asked = ""
                return "no", ""
            # Anything else leaves the question open, unless it is a new request: noise must not take its place
        if not busy and plain in _END and (wakes or self.listening):
            self.disarm()
            return "stop", ""
        if (stop and (busy or wakes or self.listening)) or (busy and plain in _STOP_MISHEARD):
            self.disarm()
            return "stop", ""
        unaddressed = not wakes and not self.armed
        if unaddressed:
            if not (take_next if busy else self.following):
                return "ignore", ""
            if busy and plain in _END:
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
        if confirming and unaddressed and not _CORRECTS.search(said):
            return "ignore", ""  # only a yes, a no or a correction answers the question; the rest is often its echo
        said = f"{self._held} {said}".strip()
        if unaddressed and _RISKY.search(said):
            self._held, self._held_unaddressed, self.armed_until = "", False, 0.0
            self._asked, self._asked_until = said, time.monotonic() + ASK_S
            self.follow_until = max(self.follow_until, time.monotonic() + ARMED_S)
            return "ask", said
        if _UNFINISHED.search(said) and not _COMPLETE.search(said):  # "open Firefox and …": the speaker is still thinking
            self._held, self._held_unaddressed = said, unaddressed
            self.arm(MAYBE_UNFINISHED_S if _MAYBE_UNFINISHED.search(said) else UNFINISHED_S)
            return "armed", said
        self.disarm()
        if busy:
            return ("next" if unaddressed and not _CORRECTS.search(said) else "steer"), said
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
    """Streaming use of the voice detector that ships with faster-whisper (CPU, well under 1 ms per frame).

    It remembers what it heard, and after a long silence that memory makes it miss a short word such as "stop".
    So in silence the memory is renewed: a new one first listens along, as it is unsure about its first frames.
    """

    RENEW_FRAMES = 94  # ~3 s
    WARM_UP_FRAMES = 31  # ~1 s
    QUIET_PROB = 0.2  # never renewed in the middle of a word

    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        import numpy as np

        self._context = np.zeros(64, dtype="float32")
        self._memory = self._blank()
        self._next_memory: Any = None
        self._age = 0  # frames that the memory in use has heard
        self._next_age = 0

    @staticmethod
    def _blank() -> Any:
        import numpy as np

        return np.zeros((1, 1, 128), dtype="float32"), np.zeros((1, 1, 128), dtype="float32")

    def _run(self, x: Any, memory: Any) -> tuple[float, Any]:
        import numpy as np

        out, h, c = self._session.run(None, {"input": x, "h": memory[0], "c": memory[1]})
        return float(np.asarray(out).ravel()[0]), (h, c)

    def __call__(self, frame: bytes) -> float:
        import numpy as np

        audio = np.frombuffer(frame, dtype=np.int16).astype("float32") / 32768.0
        x = np.concatenate([self._context, audio])[None, :]
        self._context = audio[-64:]
        prob, self._memory = self._run(x, self._memory)
        self._age += 1
        if self._next_memory is None:
            if self._age >= self.RENEW_FRAMES and prob < self.QUIET_PROB:
                self._next_memory, self._next_age = self._blank(), 0
            return prob
        next_prob, self._next_memory = self._run(x, self._next_memory)
        self._next_age += 1
        if self._next_age >= self.WARM_UP_FRAMES and max(prob, next_prob) < self.QUIET_PROB:
            self._memory, self._age, self._next_memory = self._next_memory, self._next_age, None
        return prob


class Segmenter:
    """Feeds on fixed frames, returns the PCM of an utterance when the speaker has finished."""

    def __init__(self, speech_prob: Callable[[bytes], float]):
        self._prob = speech_prob
        self.end_silence_s = END_SILENCE_S
        self.reset()

    def reset(self) -> None:
        self._clock = 0
        self._ended_at: int | None = None  # when the last utterance stopped, in frames
        self._ended_level = 0.0
        self.continued = False  # the utterance returned last went on from the one before it
        self.loudness = 0.0  # of the utterance returned last
        self._next()

    def _next(self) -> None:
        self._pre: list[bytes] = []
        self._buf: list[bytes] = []
        self._voiced = 0
        self._over: list[bool] = []  # frames that held the user's voice while TuxDive was talking
        self._silent = 0
        self._peak = 0.0
        self._levels: list[float] = []
        self._loud = 0.0  # how loud the speaker is, over LEVEL_FRAMES
        self._goes_on = False
        self.active = False
        if hasattr(self._prob, "reset"):
            self._prob.reset()

    @property
    def silent_s(self) -> float:
        return self._silent * FRAME_S if self.active else 0.0

    @property
    def level(self) -> float:
        """How loud it is right now, over LEVEL_FRAMES."""
        return sum(self._levels) / len(self._levels) if self._levels else 0.0

    @property
    def so_far(self) -> bytes:
        return b"".join(self._buf)

    def finish(self) -> bytes:
        """End the utterance now."""
        pcm = self.so_far
        self.continued = self._goes_on and self._loud >= self._ended_level * 0.5  # much quieter: someone else
        self.loudness = self._loud
        self._ended_at, self._ended_level = self._clock - self._silent, self._loud
        self._next()
        return pcm

    def feed(self, frame: bytes, *, over_speech: bool = False, user: bool = True) -> bytes | None:
        """`over_speech`: TuxDive is talking; `user`: the frame holds more than TuxDive's own voice."""
        self._clock += 1
        level = compute_rms_level(frame)
        self._levels = [*self._levels, level][-LEVEL_FRAMES:]
        steady = self.level
        prob = self._prob(frame)
        if not self.active:
            self._pre = (self._pre + [frame])[-(PRE_ROLL_OVER_SPEECH if over_speech else PRE_ROLL_FRAMES) :]
            voiced = prob >= 0.5 and user
            need, among = START_OVER_SPEECH
            self._over = [*self._over, voiced][-among:] if over_speech else []
            self._voiced = self._voiced + 1 if voiced else 0
            self._peak = max(self._peak, level) if self._voiced else 0.0
            if sum(self._over) >= need or (not over_speech and self._voiced >= START_FRAMES):
                self.active, self._buf, self._silent = True, self._pre, 0
                self._pre = []
                self._goes_on = self._ended_at is not None and (self._clock - self._ended_at) * FRAME_S <= CONTINUES_S
            return None
        self._buf.append(frame)
        # Once speaking, a lower score still counts as speech; much quieter sound does not, nor does TuxDive's own voice
        if over_speech and not user:
            prob = 0.0
        if prob >= 0.35 and len(self._levels) == LEVEL_FRAMES:
            self._loud = max(self._loud, steady)
        if prob >= 0.35 and level >= self._peak * QUIETER_THAN_SPEAKER and steady >= self._loud * BACKGROUND_LEVEL:
            self._silent = 0
            self._peak = max(self._peak, level)
        else:
            self._silent += 1
        if self._silent * FRAME_S >= self.end_silence_s or len(self._buf) * FRAME_S >= MAX_UTTERANCE_S:
            return self.finish()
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
                    temperature=0.0,  # no random guesses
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
    """Hears "stop" while TuxDive speaks or works, without waiting for a pause in the sound.

    The normal listener is deaf while TuxDive speaks, and it only looks at finished utterances. This one looks at the
    last moments of sound several times a second and knows a single word. It listens to the echo-cancelled
    microphone if there is one, so it does not hear TuxDive's own voice.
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
        # Mixed with remains of TuxDive's own voice: the word counts unless TuxDive is saying it itself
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


class PlaybackTap:
    """What the speakers play, frame by frame in step with the microphone."""

    MAX_BEHIND = 8  # frames; more than this and the two recordings have slipped apart

    def __init__(self, command: list[str]):
        self._proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._frames: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, name="skydive-playback-tap", daemon=True).start()

    def _read(self) -> None:
        assert self._proc.stdout is not None
        while len(frame := self._proc.stdout.read(FRAME_BYTES)) == FRAME_BYTES:
            self._frames.put(frame)

    @property
    def running(self) -> bool:
        return self._proc.poll() is None

    def next(self) -> tuple[bytes | None, bool]:
        """(frame, slipped). None: nothing came in time."""
        slipped = False
        while self._frames.qsize() > self.MAX_BEHIND:
            self._frames.get_nowait()
            slipped = True
        try:
            return self._frames.get(timeout=0.1 if self.running else 0.0), slipped
        except queue.Empty:
            return None, slipped

    def stop(self) -> None:
        if self._proc.poll() is None:
            self._proc.terminate()
        self._proc.wait()


class HandsFreeListener:
    """Microphone thread + transcription thread around Segmenter."""

    def __init__(
        self,
        *,
        transcribe: Callable[[bytes, int], str],
        on_text: Callable[[str, float, bool, float], None],
        on_tick: Callable[[], None] = lambda: None,
        on_error: Callable[[str], None] = lambda _m: None,
        is_muted: Callable[[], bool] = lambda: False,
        quick_replies: Callable[[], bool] = lambda: False,
        is_complete: Callable[[str], bool] = lambda _text: False,
        on_level: Callable[[float], None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        is_quiet: Callable[[float], bool] = lambda _level: False,
        on_nothing: Callable[[], None] = lambda: None,
        own_speech: Callable[[], str] = lambda: "",
        own_audible: Callable[[], bool] = lambda: False,
        playback: list[str] | None = None,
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
        self._is_complete = is_complete
        self._pause = 0  # counts pauses, so that a transcript is only used for the pause it was made in
        self._early = (0, "", 0.0)  # (pause, text, ms it took) of the last look during a pause
        self._on_level = on_level
        self._on_speech_start = on_speech_start
        self._is_quiet = is_quiet  # too quiet to be the user: no reason for TuxDive to fall silent
        self._on_nothing = on_nothing  # what seemed to be speech held no words, or only TuxDive's own
        self._own_speech = own_speech  # what TuxDive is saying right now, or ""
        self._own_audible = own_audible  # and whether that can be heard already
        self._playback = playback  # command that records the speakers: makes it possible to listen while TuxDive talks
        self._canceller: Any = None  # kept when the microphone restarts: the room stays the same
        self._echo_cancel = echo_cancel
        self._use_cancelled = use_cancelled  # False: set up echo cancellation, but listen to the plain microphone
        self.echo_cancel_sink = ""  # set by start() when echo cancellation works
        self._aec_module_id = ""
        self._command = command
        self._stop = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._queue: queue.Queue[tuple[Any, ...]] = queue.Queue(maxsize=8)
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
        tap: PlaybackTap | None = None
        if self._playback:
            try:
                tap = PlaybackTap(self._playback)
            except OSError:
                pass
        try:
            return self._read_frames(proc, segmenter, tap)
        finally:
            if tap is not None:
                tap.stop()

    def _without_own_voice(self, frame: bytes, tap: PlaybackTap | None) -> tuple[bytes, bool]:
        """(the frame without what the speakers play, whether the user may be in it)."""
        audible = self._own_audible()
        if tap is None:
            return frame, not audible
        played, slipped = tap.next()
        if slipped or self._canceller is None:
            from .echo import EchoCanceller  # needs numpy, which comes with the voice packages

            self._canceller = EchoCanceller()
        if played is None:
            return frame, not audible
        clean = self._canceller.process(frame, played)
        if not audible:
            return clean, True
        return clean, self._canceller.playing and self._canceller.user

    def _read_frames(self, proc: subprocess.Popen[bytes], segmenter: Segmenter, tap: PlaybackTap | None) -> bool:
        assert proc.stdout is not None
        count, muted_until = 0, 0.0
        looked = False  # this pause was already sent for a first transcript
        announced = False  # on_speech_start was called for this utterance
        delayed: list[bytes] = []
        over = own = ""  # what TuxDive was saying when the user began to talk
        recent, recent_until = "", 0.0  # the same, and for a moment after it
        while not self._stop.is_set():
            frame = proc.stdout.read(FRAME_BYTES)
            if len(frame) < FRAME_BYTES:
                break
            count += 1
            user = True
            if self._playback:
                delayed.append(frame)
                if len(delayed) <= MIC_DELAY_FRAMES:
                    continue
                frame, user = self._without_own_voice(delayed.pop(0), tap)
            if count % 8 == 0:
                self._on_tick()
            now = time.monotonic()
            if self._is_muted():
                muted_until = now + 0.3  # let the room echo of TuxDive's own voice fade
            if now < muted_until:
                if segmenter.active or segmenter._pre:
                    segmenter.reset()
                self.speaking = False
                continue
            segmenter.end_silence_s = END_SILENCE_SHORT_S if self._quick() else END_SILENCE_S
            was_active = segmenter.active
            if not was_active:
                own = self._own_speech()
                if own:
                    recent, recent_until = own, now + OWN_TAIL_S
            pcm = segmenter.feed(frame, over_speech=bool(own), user=user)
            if pcm is None and segmenter.active:
                if segmenter.silent_s == 0.0:
                    looked = False
                elif not looked and segmenter.silent_s >= EARLY_LOOK_S:
                    looked = True
                    self._pause += 1
                    try:
                        self._queue.put_nowait((self._pause, segmenter.so_far, False, False, "", 0.0))
                    except queue.Full:
                        pass
                elif looked and segmenter.silent_s >= END_SILENCE_SHORT_S and self._early[0] == self._pause:
                    if self._is_complete(self._early[1]):
                        pcm = segmenter.finish()
            if not was_active and segmenter.active:
                over = own or (recent if now < recent_until else "")
                announced = False
            talking = segmenter.active and segmenter.silent_s == 0.0 and user
            if talking and not announced and not self._is_quiet(segmenter.level):
                announced = True
                self.speaking = True  # before TuxDive falls silent, so that nothing else starts to talk in between
                if self._on_speech_start is not None:
                    try:
                        self._on_speech_start()
                    except Exception:
                        pass
            if pcm is not None:
                self.pending += 1
                try:
                    if not looked:
                        self._pause += 1
                    self._queue.put_nowait((self._pause, pcm, True, segmenter.continued, over, segmenter.loudness))
                except queue.Full:
                    self.pending -= 1
                looked = False
            self.speaking = segmenter.active
            if self._on_level and count % 2 == 0:
                self._on_level(compute_rms_level(frame) if segmenter.active else 0.0)
        self.speaking = False
        return count > 0

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                pause, pcm, final, continued, over, loudness = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if not final and pause != self._pause:
                continue  # the speaker went on meanwhile
            t0 = time.perf_counter()
            try:
                if self._early[0] == pause:
                    _, text, ms = self._early
                else:
                    text = self._transcribe(pcm, SAMPLE_RATE)
                    ms = (time.perf_counter() - t0) * 1000
                if not final:
                    self._early = (pause, text, ms)
                elif text and not self._stop.is_set() and not is_own_voice(text, over):
                    self._on_text(text, ms, continued, loudness)
                elif not self._stop.is_set():
                    self._on_nothing()
            except Exception as exc:
                if final:
                    self._on_error(f"Voice error: {exc}")
            finally:
                if final:
                    self.pending -= 1


