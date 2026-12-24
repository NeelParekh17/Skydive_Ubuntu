"""No live apps, audio devices, downloads or API calls."""

from types import SimpleNamespace

import pytest

from skydive.audio.handsfree import VoiceRouter, is_stop
from skydive.audio.stt import get_stt, speech_model
from skydive.brain.live import live_intent
from skydive.brain.loop import BrainAgent
from skydive.brain.prompt import build_system_prompt
from skydive.config import Config
from skydive.providers.fake import FakeProvider
from skydive.types import Mode


async def test_update_preserves_the_same_task_and_valid_steps(monkeypatch):
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False), fake=True)
    prompts = []

    async def stream(messages, **kwargs):
        prompts.append(messages[-1].content)
        if len(prompts) == 1:
            agent.steer("also check the date")
            assert not agent.executor.action_changed()
            yield 'wait 10\ndone "premature"\n'
        elif len(prompts) == 2:
            agent.steer("actually, the second tab")
            assert agent.executor.action_changed()
            yield 'open "stale"\ndone "stale"\n'
        else:
            yield 'done "all requirements checked"\n'

    agent.provider = FakeProvider()
    monkeypatch.setattr(agent.provider, "stream", stream)
    result = await agent.run("inspect the tabs and compare titles", mode=Mode.DRIVE)
    assert result.ok and result.summary == "all requirements checked"
    assert len(agent.tasks) == 1 and len(prompts) == 3
    assert len(result.steps_executed) == 1 and result.steps_executed[0].startswith("wait 10")
    for part in ("inspect the tabs", "also check the date", "actually, the second tab", "Already performed"):
        assert part in prompts[-1]
    assert not agent.take_unread_steering()


def test_corrections_never_look_additive():
    assert live_intent("also don't close the window")[0] == "correct"
    assert live_intent("also check the date")[0] == "add"
    assert live_intent("forget that, open Calendar")[0] == "replace"


@pytest.mark.parametrize("lang, code", [("auto", None), ("hi-IN", "hi"), ("es", "es")])
def test_local_speech_preserves_language(lang, code, monkeypatch):
    import numpy as np

    backend = get_stt("local:base.en", Config(stt_language=lang))
    assert backend.model_size == "base"
    text = "दूसरा टैब खोलो" if code == "hi" else "Abre la otra pestaña"

    def transcribe(audio, **opts):
        assert opts["language"] == code and opts["task"] == "transcribe"
        assert opts["hotwords"] is None
        return [SimpleNamespace(text=text, no_speech_prob=0, avg_logprob=-0.1, compression_ratio=1)], None

    monkeypatch.setattr(backend, "_get_model", lambda: SimpleNamespace(transcribe=transcribe))
    assert backend._transcribe_sync(np.full(4000, 2000, dtype=np.int16).tobytes(), 16000) == text


def test_auto_language_keeps_existing_english_settings_and_non_latin_text():
    assert speech_model("local:tiny.en", "en") == "local:tiny.en"
    assert speech_model("local:base", "auto") == "local:base"
    assert speech_model("groq:whisper-large-v3", "auto") == "groq:whisper-large-v3"
    assert not is_stop("stop नहीं")
    router = VoiceRouter()
    assert router.route("yes लेकिन अभी नहीं", confirming=True, busy=True)[0] != "yes"
    assert router.route("Hey TuxDive, दूसरा टैब खोलो", busy=True)[0] == "steer"
    assert "speaks 'auto'" not in build_system_prompt(mode=Mode.DRIVE, coord_space="pixels", language="auto")
