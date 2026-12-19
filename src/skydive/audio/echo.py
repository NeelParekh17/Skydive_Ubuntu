"""Removes Skydive's own voice from the microphone, so that the user can talk over it.

The sound server's echo cancellation also mutes the user while both talk, and lets the start of each reply through.
This one only subtracts what the speakers are known to play: an adaptive filter learns the way from the speakers to
the microphone (Kellermann's partitioned block frequency domain filter, with a second filter that learns in the
background so that the user's voice cannot spoil the one in use).
"""

from __future__ import annotations

from collections import deque

import numpy as np

BLOCK = 512  # samples per frame, 32 ms at 16 kHz: the frames of handsfree.py
PARTS = 10  # 320 ms: delay between the two recordings, sound card and room
STEP = 0.5
QUIET = 1e-4  # RMS below which nothing is being played (-80 dB)
LOUD = 0.02  # RMS of clear speech from the speakers
WEAK_ECHO = 0.15  # the microphone hears less than this part of it: headphones, or speakers turned down


class EchoCanceller:
    def __init__(self) -> None:
        self._x = np.zeros((PARTS, BLOCK + 1), dtype=np.complex128)  # spectra of the last played blocks
        self._old = np.zeros(BLOCK)
        self._power = np.zeros(BLOCK + 1)
        self._used = np.zeros_like(self._x)
        self._learning = np.zeros_like(self._x)
        self._err_used = self._err_learning = self._mic = 0.0
        self._leak = 1.0  # what is left of the echo, as a part of the echo (RMS)
        self._trained = 0  # frames for which the filter has clearly worked
        self._played: deque[float] = deque([0.0] * PARTS, maxlen=PARTS)  # RMS of the last played blocks
        self._heard: deque[float] = deque(maxlen=200)  # RMS of the microphone as a part of that
        self.playing = False  # the speakers were on within the last PARTS blocks
        self.user = False  # this frame holds more than Skydive's own voice

    @property
    def ready(self) -> bool:
        """It has learned the room; until then the microphone cannot be trusted while Skydive speaks."""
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

    def process(self, mic: bytes, played: bytes) -> bytes:
        d = np.frombuffer(mic, dtype="<i2") / 32768.0
        ref = np.frombuffer(played, dtype="<i2") / 32768.0
        self._played.append(float(ref @ ref / BLOCK) ** 0.5)
        spec = np.fft.rfft(np.concatenate([self._old, ref]))
        self._old = ref
        self._x = np.roll(self._x, 1, axis=0)
        self._x[0] = spec
        now = np.abs(self._x) ** 2
        self.playing = bool(now.sum() > (QUIET * BLOCK) ** 2 * 2)
        if not self.playing:
            self.user = True
            return mic
        self._power = np.maximum(now.sum(axis=0), 0.9 * self._power)
        echo = np.fft.irfft((self._used * self._x).sum(axis=0))[BLOCK:]
        err = d - echo
        err_new = d - np.fft.irfft((self._learning * self._x).sum(axis=0))[BLOCK:]

        e_mic, e_used, e_new = float(d @ d), float(err @ err), float(err_new @ err_new)
        self._mic = 0.8 * self._mic + 0.2 * e_mic
        self._err_used = 0.8 * self._err_used + 0.2 * e_used
        self._err_learning = 0.8 * self._err_learning + 0.2 * e_new
        if self._err_learning < 0.7 * self._err_used and self._err_learning < 0.5 * self._mic:
            self._used = self._learning.copy()
            self._err_used = self._err_learning
        elif self._err_learning > 4 * self._err_used:
            self._learning = self._used.copy()  # the user's voice led it astray
            self._err_learning = self._err_used

        grad = np.fft.rfft(np.concatenate([np.zeros(BLOCK), err_new]))
        step = STEP * np.conj(self._x) * grad / (self._power + 1e-3 * self._power.mean() + 1e-6)
        w = np.fft.irfft(step, axis=1)
        w[:, BLOCK:] = 0.0
        self._learning = self._learning + np.fft.rfft(w, axis=1)

        e_echo = float(echo @ echo)
        left = (e_used / (e_echo + 1e-9)) ** 0.5
        if e_echo > BLOCK * QUIET**2 and left < 0.5:
            self._trained = min(self._trained + 1, 1000)
        if self.ready:
            self.user = left > max(0.35, 2.5 * self._leak) and e_used > BLOCK * (5 * QUIET) ** 2
            if not self.user and e_echo > BLOCK * QUIET**2:
                self._leak += 0.05 * (min(left, 1.0) - self._leak)
        else:
            self.user = False
        if (over := self._user_over_weak_echo((e_mic / BLOCK) ** 0.5)) is not None:
            self.user = over
        return (np.clip(err, -1, 1) * 32767).astype("<i2").tobytes()
