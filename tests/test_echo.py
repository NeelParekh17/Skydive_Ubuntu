"""Skydive must hear the user while it talks, and never take its own voice for the user's."""

from __future__ import annotations

import numpy as np

from skydive.audio.echo import BLOCK, EchoCanceller
from skydive.audio.handsfree import FRAME_BYTES, Segmenter


def _talk(seconds: float, seed: int) -> np.ndarray:
    """Noise that comes and goes like syllables."""
    rng = np.random.default_rng(seed)
    n = int(seconds * 16000)
    noise = np.convolve(rng.standard_normal(n), np.ones(4) / 4)[:n]
    return noise * (0.25 + np.abs(np.sin(np.arange(n) / 16000 * 2 * np.pi * 2.3))) * 0.08


def _pcm(x: np.ndarray) -> bytes:
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()


def _room(played: np.ndarray, gain: float) -> np.ndarray:
    n = 3200
    path = np.random.default_rng(5).standard_normal(n) * np.exp(-6.9 * np.arange(n) / n) * 0.1
    path[0] = 1.0
    return np.convolve(played, np.concatenate([np.zeros(900), path]))[: len(played)] * gain


def _run(mic: np.ndarray, played: np.ndarray) -> tuple[np.ndarray, list[bool]]:
    ec, out, user = EchoCanceller(), [], []
    for i in range(0, len(mic) - BLOCK + 1, BLOCK):
        out.append(np.frombuffer(ec.process(_pcm(mic[i : i + BLOCK]), _pcm(played[i : i + BLOCK])), "<i2") / 32768)
        user.append(ec.user)
    return np.concatenate(out), user


def test_own_voice_is_removed_and_the_user_is_kept():
    played = _talk(8, 1)
    user = np.zeros_like(played)
    user[5 * 16000 : 7 * 16000] = _talk(2, 2)
    for gain in (0.2, 1.0):
        out, heard = _run(_room(played, gain) + user, played)
        frame = 16000 / BLOCK
        assert not any(heard[: int(4.9 * frame)])
        assert np.mean(heard[int(5.1 * frame) : int(6.9 * frame)]) > 0.6
        part = slice(5 * 16000, 7 * 16000)
        assert np.corrcoef(out[part], user[part])[0, 1] > 0.8


def test_silence_from_the_speakers_leaves_the_microphone_alone():
    mic = _talk(1, 3)
    out, heard = _run(mic, np.zeros_like(mic))
    assert all(heard) and np.abs(out - mic[: len(out)]).max() < 1e-3


def test_speech_over_skydive_needs_more_proof_than_usual():
    loud, quiet = b"\x00\x20" * (FRAME_BYTES // 2), b"\0" * FRAME_BYTES

    def prob(frame):
        return 1.0 if max(frame) else 0.0

    seg = Segmenter(prob)
    for _ in range(4):
        seg.feed(loud, over_speech=True)
    assert not seg.active  # a click
    for _ in range(12):
        seg.feed(quiet, over_speech=True)
    for _ in range(30):
        seg.feed(loud, over_speech=True, user=False)
    assert not seg.active  # its own voice
    for _ in range(6):
        seg.feed(loud, over_speech=True)
    assert seg.active


def test_the_user_is_heard_over_a_reply_with_hardly_any_echo():
    """Headphones, or speakers turned down: the filter never learned the room, so whatever was said over Skydive was lost."""
    played = _talk(8, 1)
    room = np.random.default_rng(4).standard_normal(len(played)) * 0.004
    user = np.zeros_like(played)
    user[5 * 16000 : 7 * 16000] = _talk(2, 2)
    frame = 16000 / BLOCK
    for gain in (0.0, 0.03, 0.06):
        _, alone = _run(_room(played, gain) + room, played)
        assert np.mean(alone) < 0.05
        _, heard = _run(_room(played, gain) + room + user, played)
        assert np.mean(heard[int(5.1 * frame) : int(6.9 * frame)]) > 0.6


def test_the_room_is_learned_within_a_short_reply():
    """The first filter needed about 8 s, longer than most replies, so TuxDive answered its own voice."""
    played = _talk(3, 1)
    mic = _room(played, 0.8) + np.random.default_rng(4).standard_normal(len(played)) * 0.004
    out, heard = _run(mic, played)
    late = slice(int(1.5 * 16000), len(out))
    assert np.mean(out[late] ** 2) < 0.1 * np.mean(mic[late] ** 2)
    assert np.mean(heard) < 0.05


def test_gaps_between_words_in_a_noisy_room_are_not_the_user():
    """With the filter trained, the noise of the room between two words was taken for the user."""
    played = _talk(8, 1)
    played[(np.arange(len(played)) // 3200) % 3 == 2] = 0.0  # a gap of 0.2 s after every 0.4 s
    played = np.concatenate([np.zeros(16000), played])
    noise = np.random.default_rng(4).standard_normal(len(played)) * 0.014
    _, heard = _run(_room(played, 0.7) + noise, played)
    assert np.mean(heard[40:]) < 0.05
