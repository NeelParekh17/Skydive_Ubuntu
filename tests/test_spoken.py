"""Tests for what Skydive says out loud and for the speech process itself."""

from __future__ import annotations

import time

import pytest

from skydive.audio.spoken import MAX_CHARS, spoken_result
from skydive.audio.tts import LocalSpeaker, _pick_lang, parse_voice_spec
from skydive.config import Config


@pytest.mark.parametrize(
    ("args", "kw", "line"),
    [
        ((True, "launched 'Firefox'"), {"seconds": 0.1, "by_voice": True}, ""),
        (
            (True, "Opened the user/skydive-ubuntu repository in Firefox."),
            {"seconds": 8},
            "Done.",
        ),
        (
            (True, "Opened Claude in ~/Desktop/Personal_Projects/Skydive_Ubuntu."),
            {"seconds": 18},
            "Done.",
        ),
        ((True, "x", "Logged in as user@example.com."), {"by_voice": True}, "Logged in as an email address."),
        ((True, "uploaded 4 files to https://github.com/a/b (branch main)"), {"seconds": 9}, "Done."),
        ((False, "FAILED: no folder named 'x'"), {"seconds": 1}, "Failed: no folder named 'x'"),
        ((False, "Paused — user moved mouse"), {"stop_reason": "Paused — user moved mouse"}, "Paused, because you used the mouse."),
        ((False, "Stopped by user"), {"stop_reason": "Stopped by user"}, ""),
        ((True, "Your OTP is 483920."), {"seconds": 9}, "Done. See the screen."),
        ((True, "x", "Which folder do you mean?"), {"by_voice": True}, "Which folder do you mean?"),
        ((True, "x", "## Usage\n- **Weekly**: 81%\n- Daily: 90%"), {"by_voice": True}, "Weekly: 81%."),
        ((True, "x", "Long text. More text."), {"by_voice": True, "said": "You have 81% left."}, "You have 81% left."),
        ((True, "x", "An answer."), {"by_voice": False, "seconds": 9}, ""),
        ((True, "x", "Searched for this and/or that."), {"by_voice": True}, "Searched for this and/or that."),
    ],
)
def test_spoken_result(args, kw, line):
    assert spoken_result(*args, **kw) == line


def test_spoken_result_is_short():
    assert len(spoken_result(True, "x", "word " * 200, by_voice=True)) <= MAX_CHARS + 1
    assert len(spoken_result(False, "word " * 200)) <= MAX_CHARS


def _fake_voice(tmp_path, monkeypatch, body):
    exe = tmp_path / "spd-say"
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")


def test_speaker_says_text_that_looks_like_an_option(tmp_path, monkeypatch):
    _fake_voice(tmp_path, monkeypatch, f'echo "$@" > {tmp_path}/out')
    LocalSpeaker(enabled=False).speak("no")
    sp = LocalSpeaker(enabled=True, backend="local")
    sp.speak("-x hello")
    sp._proc.wait(timeout=5)
    assert (tmp_path / "out").read_text().strip() == "--wait -- -x hello"


def test_hanging_voice_does_not_mute_the_microphone_forever(tmp_path, monkeypatch):
    _fake_voice(tmp_path, monkeypatch, "exec sleep 60")
    sp = LocalSpeaker(enabled=True, backend="local")
    sp.speak("hi")
    assert sp.speaking
    proc, sp._give_up_at = sp._proc, time.monotonic() - 1
    assert not sp.speaking
    assert proc.wait(timeout=5) is not None


def test_parse_voice_spec_and_lang():
    assert parse_voice_spec("af_heart") == [("af_heart", 1.0)]
    assert parse_voice_spec("") == [("af_heart", 1.0)]
    blend = parse_voice_spec("af_heart:0.75+hf_alpha:0.25")
    assert blend == [("af_heart", pytest.approx(0.75)), ("hf_alpha", pytest.approx(0.25))]
    equal = parse_voice_spec("af_heart + af_bella")
    assert equal == [("af_heart", pytest.approx(0.5)), ("af_bella", pytest.approx(0.5))]

    assert _pick_lang([("af_heart", 1.0)], "Done.") == "en-us"
    assert _pick_lang([("bf_emma", 1.0)], "Done.") == "en-gb"
    assert _pick_lang([("hf_alpha", 1.0)], "Opened Firefox.") == "en-us"
    assert _pick_lang([("hf_alpha", 1.0)], "नमस्ते") == "hi"


def test_kokoro_speaker_streams_pcm_to_paplay(tmp_path, monkeypatch):
    out_pcm = tmp_path / "played.pcm"
    fake_paplay = tmp_path / "paplay"
    fake_paplay.write_text(f"#!/bin/sh\ncat > {out_pcm}\n")
    fake_paplay.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    import skydive.audio.tts as tts_mod

    monkeypatch.setattr(tts_mod, "kokoro_available", lambda _d=None: True)
    monkeypatch.setattr(tts_mod, "synthesize_kokoro_pcm", lambda *a, **kw: (b"\x01\x02" * 400, 24000))

    sp = LocalSpeaker(enabled=True, backend="kokoro", voice="af_heart", speed=1.0)
    sp.speak("Hello from Kokoro.")
    deadline = time.monotonic() + 5.0
    while (sp.speaking or not out_pcm.exists()) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert out_pcm.read_bytes() == b"\x01\x02" * 400


def test_no_robotic_voice_when_the_gpu_fails(tmp_path, monkeypatch):
    _fake_voice(tmp_path, monkeypatch, f'echo "$@" > {tmp_path}/fallback')
    import skydive.audio.tts as tts_mod

    monkeypatch.setattr(tts_mod, "kokoro_available", lambda _d=None: True)

    def _boom(*_a, **_kw):
        raise RuntimeError("the GPU could not be used")

    monkeypatch.setattr(tts_mod, "synthesize_kokoro_pcm", _boom)
    errors = []
    sp = LocalSpeaker(enabled=True, on_error=errors.append)
    for _ in range(2):
        sp.speak("Done.")
        deadline = time.monotonic() + 5.0
        while sp.speaking and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.05)
    assert errors == ["Voice is silent: the GPU could not be used"]  # said once
    assert not (tmp_path / "fallback").exists()


def test_kokoro_stop_cancels_before_playback(tmp_path, monkeypatch):
    marker = tmp_path / "should_not_play"
    fake_paplay = tmp_path / "paplay"
    fake_paplay.write_text(f"#!/bin/sh\ntouch {marker}\n")
    fake_paplay.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    import threading
    import skydive.audio.tts as tts_mod

    gate = threading.Event()
    monkeypatch.setattr(tts_mod, "kokoro_available", lambda _d=None: True)

    def _slow(*_a, **_kw):
        gate.wait(timeout=2.0)
        return b"\x00\x00" * 100, 24000

    monkeypatch.setattr(tts_mod, "synthesize_kokoro_pcm", _slow)

    sp = LocalSpeaker(enabled=True, backend="kokoro", voice="af_heart")
    sp.speak("Interrupt me")
    assert sp.speaking
    sp.stop()
    assert not sp.speaking
    gate.set()
    time.sleep(0.1)
    assert not marker.exists()


def test_tts_config_roundtrip(tmp_path):
    p = tmp_path / "config.toml"
    cfg = Config(speak_replies=True, tts_backend="kokoro", tts_voice="af_heart:0.75+hf_alpha:0.25", tts_speed=1.1)
    cfg.save(p)
    loaded = Config.load(p)
    assert loaded.tts_backend == "kokoro"
    assert loaded.tts_voice == "af_heart:0.75+hf_alpha:0.25"
    assert loaded.tts_speed == pytest.approx(1.1)


def test_old_elevenlabs_setting_becomes_the_gpu_voice(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('tts_backend = "elevenlabs"\nelevenlabs_voice_id = "x"\nspeak_replies = true\n')
    cfg = Config.load(p)
    assert cfg.tts_backend == "kokoro" and "eleven" not in cfg.to_toml().lower()
    assert all("TTS" not in svc["role"] for svc in cfg.hosted_services())


def test_voice_falls_back_to_cpu_when_no_gpu(tmp_path, monkeypatch):
    import numpy as np

    ort = pytest.importorskip("onnxruntime")
    kokoro_mod = pytest.importorskip("kokoro_onnx")
    import skydive.audio.tts as tts_mod

    seen: dict[str, object] = {}

    class _FakeSession:
        def __init__(self, path, sess_options=None, providers=None):
            seen["providers"] = providers

        def get_providers(self):
            return ["CPUExecutionProvider"]

    class _FakeKokoro:
        voices = type("V", (), {"files": ("af_heart",)})()

        def get_voice_style(self, name):
            return name

        def create(self, text, voice, speed, lang):
            return np.zeros(120, dtype=np.float32), 24000

    tts_mod._ENGINE_CACHE.clear()
    monkeypatch.setattr(tts_mod, "ensure_kokoro_models", lambda *_a, **_kw: (tmp_path / "m.onnx", tmp_path / "v.bin"))
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    monkeypatch.setattr(ort, "InferenceSession", _FakeSession)
    monkeypatch.setattr(kokoro_mod.Kokoro, "from_session", staticmethod(lambda _s, _v: _FakeKokoro()))

    pcm, rate = tts_mod.synthesize_kokoro_pcm("Hi")
    assert rate == 24000 and len(pcm) == 240
    assert tts_mod.kokoro_device() == "cpu"
    assert seen["providers"] == ["CPUExecutionProvider"]
    tts_mod._ENGINE_CACHE.clear()


def test_two_replies_never_read_the_voice_file_at_once(monkeypatch):
    """Both read one open zip file: at the same time they get each other's bytes ("Bad CRC-32")."""
    import threading

    import numpy as np

    from skydive.audio import tts as tts_mod

    inside, most = [], []

    class Engine:
        voices = None

        def get_voice_style(self, _name):
            inside.append(1)
            most.append(len(inside))
            time.sleep(0.02)
            inside.pop()
            return np.zeros(1)

        def create(self, *_a, **_kw):
            return np.zeros(10), 24000

    monkeypatch.setattr(tts_mod, "_get_kokoro_engine", lambda *_a, **_kw: Engine())
    threads = [threading.Thread(target=tts_mod.synthesize_kokoro_pcm, args=("Hi",)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(most) == 4 and max(most) == 1


def test_a_quoted_question_in_a_list_is_not_asked_aloud():
    from skydive.audio.spoken import asks_user

    chats = "Here are your chats:\n1. Viraj: Video\n2. H12: Why is the portal not working?"
    assert not asks_user(chats)
    assert spoken_result(True, "Showing the chats.", chats, by_voice=True).startswith("Here are your chats")
    assert asks_user("1. Viraj\n2. Utkarsh\nWhich one should I open?")


def test_a_date_is_not_a_path():
    """Was spoken as "2 unread messages, 2026): 8."."""
    answer = "There is 1 unread chat (2 unread messages, 11/14/2026).\n- 8:29 AM: hello"
    assert spoken_result(True, answer, answer, by_voice=True) == "There is 1 unread chat (2 unread messages, 11/14/2026)."
    from skydive.audio.spoken import speakable

    assert speakable("Saved to /home/me/a/report.pdf") == "Saved to report.pdf"
