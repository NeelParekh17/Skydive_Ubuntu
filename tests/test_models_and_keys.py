"""Keys are saved where they are looked for, the setup screens lose nothing, and thinking models get room to answer."""

from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from skydive import cli, secrets
from skydive.config import Config
from skydive.gui import model_browser, onboarding, settings
from skydive.gui.qt_compat import QtWidgets
from skydive.providers import openai as openai_mod
from skydive.providers.anthropic import build_payload as anthropic_payload
from skydive.providers.base import ProviderError, is_usage_limit
from skydive.providers.openai_compat import build_payload as compat_payload
from skydive.types import Message

MSGS = [Message("user", "hi")]


class FakeItem:
    def __init__(self, store, attrs, secret):
        self.store, self.attrs, self.secret = store, attrs, secret

    def get_secret(self):
        return self.secret

    def delete(self):
        self.store.remove(self)


class FakeKeyring(list):
    def search_items(self, attrs):
        return [i for i in self if i.attrs == attrs]

    def create_item(self, _label, attrs, secret, replace=False):
        self.append(FakeItem(self, attrs, secret))


@pytest.fixture
def keyring(monkeypatch):
    ring = FakeKeyring()
    monkeypatch.setattr(secrets, "_secretstorage_collection", lambda: ring)
    for env in set(secrets.VENDOR_KEY_ENVS.values()):
        monkeypatch.delenv(env, raising=False)
    return ring


@pytest.fixture
def qt(monkeypatch, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    shown: list[str] = []
    for kind in ("information", "warning"):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind, lambda _p, title, *_a: shown.append(title))
    yield shown
    app.processEvents()


@pytest.mark.parametrize("alias, name", [("claude", "anthropic"), ("google", "gemini"), ("Claude", "anthropic")])
def test_key_saved_under_an_alias_is_found(keyring, alias, name):
    assert secrets.keyring_set(alias, "test-key-12345")
    assert secrets.resolve_api_key(name) == secrets.resolve_api_key(alias) == "test-key-12345"
    assert secrets.list_available_keys() == {name: "gnome-keyring"}
    assert secrets.keyring_delete(alias) and not keyring


def test_misspelled_vendor_is_refused(keyring, capsys):
    args = cli.build_parser().parse_args(["key", "set", "antropic"])
    assert cli._cmd_key(args) == 2
    assert "anthropic" in capsys.readouterr().err and not keyring


def test_settings_saves_a_key_that_was_only_typed(keyring, qt):
    dlg = settings.SettingsDialog(Config(provider="agy:gemini-helium"))
    dlg.cmb_model.setCurrentIndex(dlg.cmb_model.findData("anthropic:claude-haiku-5-5"))
    assert dlg.cmb_key_vendor.currentData() == "anthropic"
    dlg.txt_api_key.setText("test-key-12345")
    dlg._save()
    assert secrets.resolve_api_key("anthropic") == "test-key-12345"
    assert Config.load().provider == "anthropic:claude-haiku-5-5"


def test_settings_stays_open_when_the_key_cannot_be_saved(monkeypatch, qt):
    monkeypatch.setattr(secrets, "_secretstorage_collection", lambda: None)
    dlg = settings.SettingsDialog(Config(provider="agy:gemini-helium"))
    dlg.txt_api_key.setText("test-key-12345")
    dlg._save()
    assert qt == ["Keyring unavailable"] and dlg.txt_api_key.text() == "test-key-12345"


@pytest.mark.parametrize("provider", ["fake:demo", "chatgpt:default", "agy:gemini-helium"])
def test_first_run_shows_the_model_it_uses(keyring, qt, provider):
    dlg = onboarding.OnboardingWizard(Config(provider=provider))
    assert dlg.cmb_model.currentData() == dlg.txt_custom.text() == provider


def test_first_run_asks_for_a_missing_key(keyring, qt):
    dlg = onboarding.OnboardingWizard(Config(provider="agy:gemini-helium"))
    dlg.stack.setCurrentIndex(1)
    dlg.cmb_model.setCurrentIndex(dlg.cmb_model.findData("openai:gpt-6-luna"))
    dlg._next()
    assert qt == ["API key needed"] and dlg.stack.currentIndex() == 1
    dlg.txt_key.setText("test-key-12345")
    dlg._next()
    assert dlg.stack.currentIndex() == 2 and secrets.resolve_api_key("openai") == "test-key-12345"


def test_empty_reply_is_not_called_connected(qt, monkeypatch):
    class Silent:
        async def stream(self, *_a, **_k):
            return
            yield

        from skydive.providers.base import StreamTiming

        timing = StreamTiming()

    class Now:
        def __init__(self, target, daemon=None):
            self.start = target

    monkeypatch.setattr(model_browser.threading, "Thread", lambda **_k: type("T", (), {"start": lambda s: None})())
    dlg = model_browser.ModelBrowserDialog(Config(provider="fake:demo"))
    monkeypatch.setattr(model_browser.threading, "Thread", Now)
    monkeypatch.setattr(model_browser, "get_provider", lambda *_a: Silent())
    dlg.txt_spec.setText("openai:x")
    dlg._ping_current()
    QtWidgets.QApplication.processEvents()
    assert "empty reply" in dlg.lbl_ping.text() and "Connected" not in dlg.lbl_ping.text()


def test_thinking_models_get_low_effort_and_room():
    sonnet = anthropic_payload("claude-sonnet-5-5", MSGS, [], 120)
    assert sonnet["output_config"] == {"effort": "low"} and sonnet["max_tokens"] > 1000
    assert "output_config" not in anthropic_payload("claude-sonnet-4-5", MSGS, [], 120)
    luna = openai_mod.build_responses_payload("gpt-6-luna", MSGS, [], 120)
    assert luna["reasoning"] == {"effort": "low"} and luna["max_output_tokens"] > 1000
    assert "reasoning" not in openai_mod.build_responses_payload("gpt-4.1", MSGS, [], 120)
    routed = compat_payload("openai/gpt-6-luna", MSGS, [], 120, low_effort=True)
    assert routed["reasoning"] == {"effort": "low"} and "temperature" not in routed


def test_openai_reply_that_hits_the_limit_is_kept(monkeypatch):
    reason = "max_output_tokens"

    async def events(*_a, **_k):
        yield {"type": "response.output_text.delta", "delta": "click 1 2"}
        yield {"type": "response.incomplete", "response": {"incomplete_details": {"reason": reason}}}

    monkeypatch.setattr(openai_mod, "sse_json", events)
    p = openai_mod.OpenAIProvider("gpt-6-luna", "test-key-12345")

    async def ask():
        return "".join([c async for c in p.stream(MSGS)])

    assert asyncio.run(ask()) == "click 1 2" and p.timing.truncated
    reason = "content_filter"
    with pytest.raises(ProviderError):
        asyncio.run(ask())


def test_missing_openrouter_credit_is_a_usage_limit():
    assert is_usage_limit(ProviderError("HTTP 402 from openrouter.ai: Insufficient credits", status=402))


@pytest.mark.parametrize("spec", ["agy:gemini-helium", "chatgpt:default"])
def test_a_decider_behind_a_cli_is_disclosed(spec):
    cfg = Config(provider="ollama:x", decider=f"structured:{spec}")
    (svc,) = cfg.hosted_services()
    assert svc["role"] == "Decider" and "CLI ->" in svc["url"]
    assert Config(provider="ollama:x", decider="local").hosted_services() == []


def test_speech_language_auto_selects_multilingual_checkpoint(keyring, qt):
    cfg = Config(provider="agy:gemini-helium", stt="local:tiny.en", stt_language="en")
    dialog = settings.SettingsDialog(cfg)
    assert dialog.language.currentData() == "en"
    dialog.language.setCurrentIndex(dialog.language.findData("auto"))
    dialog._save()
    saved = Config.load()
    assert saved.stt == "local:tiny" and saved.stt_language == "auto"
    assert saved.provider == cfg.provider
    dialog = settings.SettingsDialog(saved)
    dialog.language.setEditText("nl")
    dialog._save()
    assert Config.load().stt_language == "nl"
