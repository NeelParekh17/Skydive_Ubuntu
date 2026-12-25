"""Removes TuxDive's own voice from the microphone, so that the user can talk over it.

The sound server's echo cancellation also mutes the user while both talk, and lets the start of each reply through.
This one only subtracts what the speakers are known to play: an adaptive filter learns the way from the speakers to
the microphone. It is a partitioned block frequency domain Kalman filter (Enzner and Vary), which knows how sure it is
of what it has learned: it learns a room within a second or two, and hardly learns from the user's voice.
"""

from __future__ import annotations

from collections import deque

import numpy as np

BLOCK = 512  # samples per frame, 32 ms at 16 kHz: the frames of handsfree.py
PARTS = 10  # 320 ms: delay between the two recordings, sound card and room
SUB = 128  # the filter learns after every 8 ms
SUB_PARTS = PARTS * BLOCK // SUB
KEEP = 0.99  # how much of the learned path still holds 8 ms later: people move, and the two recordings drift
QUIET = 1e-4  # RMS below which nothing is being played (-80 dB)
TAIL = 0.2  # reverberation that is left, as a part of the loudest echo of the last moments
ABOVE_ROOM = 1.5  # the user is at least this much louder than the noise of the room
LOUD = 0.02  # RMS of clear speech from the speakers
WEAK_ECHO = 0.15  # the microphone hears less than this part of it: headphones, or speakers turned down


class EchoCanceller:
    def __init__(self) -> None:
        self._x = np.zeros((SUB_PARTS, SUB + 1), dtype=np.complex128)  # spectra of the last played blocks
        self._old = np.zeros(SUB)
        self._path = np.zeros_like(self._x)  # from the speakers to the microphone, as learned
        self._unsure = np.ones((SUB_PARTS, SUB + 1))  # expected squared error of that
        self._other = np.full(SUB + 1, 1e-3)  # power of what is not echo: the room and the user
        self._leak = 1.0  # what is left of the echo, as a part of the echo (RMS)
        self._trained = 0  # frames for which the filter has clearly worked
        self._played: deque[float] = deque([0.0] * PARTS, maxlen=PARTS)  # RMS of the last played blocks
        self._heard: deque[float] = deque(maxlen=200)  # RMS of the microphone as a part of that
        self._echoes: deque[float] = deque([0.0] * 6, maxlen=6)  # RMS of the echo in the last ~200 ms
        self._room: deque[float] = deque(maxlen=150)  # RMS of the microphone while nothing is played
        self.playing = False  # the speakers were on within the last PARTS blocks
        self.user = False  # this frame holds more than TuxDive's own voice

    @property
    def ready(self) -> bool:
        """It has learned the room; until then the microphone cannot be trusted while TuxDive speaks."""
        return self._trained >= 10

    def _user_over_weak_echo(self, mic_rms: float) -> bool | None:
        """With hardly any echo the filter has nothing to learn from, and nothing is needed: the user is simply much
        louder than the rest. None: the echo is strong, or not known yet."""
        loudest = max(self._played)
        if loudest > LOUD:
            self._heard.append(mic_rms / loudest)
        if len(self._heard) < 15:
            return None
        usual = float(np.quantile(self._heard, 0.4))
        if usual > WEAK_ECHO:
            return None
        return mic_rms > max(3 * usual * max(loudest, LOUD), 0.006)

    def _subtract(self, mic: np.ndarray, played: np.ndarray) -> np.ndarray:
        """SUB samples of the microphone without the echo; learns from them."""
        self._x = np.roll(self._x, 1, axis=0)
        self._x[0] = np.fft.rfft(np.concatenate([self._old, played]))
        self._old = played
        power = np.abs(self._x) ** 2
        if power.sum() < 1e-3:
            return mic
        err = mic - np.fft.irfft((self._path * self._x).sum(axis=0))[SUB:]
        spec = np.fft.rfft(np.concatenate([np.zeros(SUB), err]))
        self._other = 0.8 * self._other + 0.2 * np.abs(spec) ** 2
        gain = self._unsure / (0.5 * (self._unsure * power).sum(axis=0) + self._other + 1e-8)
        w = np.fft.irfft(gain * self._x.conj() * spec, axis=1)
        w[:, SUB:] = 0.0
        self._path = self._path + np.fft.rfft(w, axis=1)
        self._unsure = np.maximum(self._unsure * (1 - 0.5 * gain * power), 0.0)
        self._unsure = KEEP**2 * self._unsure + (1 - KEEP**2) * np.abs(self._path) ** 2 + 1e-10
        return mic - np.fft.irfft((self._path * self._x).sum(axis=0))[SUB:]

    def process(self, mic: bytes, played: bytes) -> bytes:
        d = np.frombuffer(mic, dtype="<i2") / 32768.0
        ref = np.frombuffer(played, dtype="<i2") / 32768.0
        self._played.append(float(ref @ ref / BLOCK) ** 0.5)
        err = np.concatenate([self._subtract(d[i : i + SUB], ref[i : i + SUB]) for i in range(0, BLOCK, SUB)])
        self.playing = max(self._played) > QUIET
        if not self.playing:
            self.user = True
            self._room.append(float(d @ d / BLOCK) ** 0.5)
            return mic
        echo = d - err
        e_mic, e_used = float(d @ d), float(err @ err)
        e_echo = float(echo @ echo)
        left = (e_used / (e_echo + 1e-9)) ** 0.5
        self._echoes.append((e_echo / BLOCK) ** 0.5)
        if e_echo > BLOCK * QUIET**2 and left < 0.5:
            self._trained = min(self._trained + 1, 1000)
        if self.ready:
            # Between two words there is hardly any echo, and then the reverberation of the last one and the noise of
            # the room would look like the user
            rest = (e_used / BLOCK) ** 0.5
            room = float(np.quantile(self._room, 0.5)) if len(self._room) >= 10 else 0.0
            self.user = left > max(0.35, 2.5 * self._leak) and rest > max(TAIL * max(self._echoes), ABOVE_ROOM * room, 5 * QUIET)
            if not self.user and e_echo > BLOCK * QUIET**2:
                self._leak += 0.05 * (min(left, 1.0) - self._leak)
        else:
            self.user = False
        if (over := self._user_over_weak_echo((e_mic / BLOCK) ** 0.5)) is not None:
            self.user = over
        return (np.clip(err, -1, 1) * 32767).astype("<i2").tobytes()
