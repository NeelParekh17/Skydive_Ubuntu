"""Tests for model-agnostic providers, payloads, secret redaction, and deciders."""

from __future__ import annotations

import pytest

from skydive.commands import NORM1000
from skydive.config import Config
from skydive.decide import get_decider
from skydive.decide.structured import StructuredDecider
from skydive.providers import get_provider
from skydive.providers.anthropic import build_payload as anthropic_payload
from skydive.providers.fake import FakeProvider
from skydive.providers.gemini import build_payload as gemini_payload, default_thinking
from skydive.providers.openai import build_responses_payload
from skydive.providers.openai_compat import build_payload as compat_payload
from skydive.secrets import redact, register_secret_for_redaction
from skydive.types import Frame, Message


def _sample_frame() -> Frame:
    return Frame(jpeg=b"\xff\xd8\xff\xd9", width=640, height=360)


def test_provider_registry_supports_any_vendor():
    cfg = Config()
    for spec in (
        "agy:gemini-helium",
        "agy:gemini-4-hydrogen",
        "agy:gemini-4-neon",
        "openai:gpt-4.1-mini",
        "anthropic:claude-sonnet-4-5",
        "gemini:gemini-2.5-flash",
        "openrouter:qwen/qwen2.5-vl-72b-instruct",
        "deepseek:deepseek-chat",
        "ollama:qwen2.5vl:7b",
        "lmstudio:qwen2.5-vl-7b",
        "vllm:Qwen/Qwen2.5-VL-7B",
        "fake:demo",
    ):
        p = get_provider(spec, cfg)
        assert p.name == spec


def test_provider_payload_builders():
    msgs = [Message("system", "Sys"), Message("user", "Click Search")]
    frame = _sample_frame()

    oa = build_responses_payload("gpt-4o", msgs, [frame], 500)
    assert oa["model"] == "gpt-4o" and oa["stream"] is True
    assert oa["input"][-1]["content"][-1]["type"] == "input_image"

    an = anthropic_payload("claude-sonnet-4-5", msgs, [frame], 500)
    assert an["system"] == "Sys"
    assert an["messages"][0]["content"][0]["type"] == "image"
    assert "thinking" not in an
    assert anthropic_payload("claude-haiku-5-5", msgs, [], 500)["thinking"] == {"type": "disabled"}

    gm = gemini_payload(msgs, [frame], 500, default_thinking("gemini-2.5-flash"))
    assert gm["systemInstruction"]["parts"][0]["text"] == "Sys"
    assert gm["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert get_provider("gemini:gemini-2.5-flash", Config()).coordinate_space == NORM1000

    ol = compat_payload("qwen2.5vl:7b", msgs, [frame], 500, think_off=True)
    assert ol["think"] is False and ol["reasoning_effort"] == "none"


def test_secret_redaction():
    register_secret_for_redaction("super-secret-custom-token-999")
    s = "Error with sk-ant-" "api03-1234567890abcdef and AIzaSy" "DummyKey123456789012345 and super-secret-custom-token-999"
    cleaned = redact(s)
    assert "sk-ant" not in cleaned
    assert "AIzaSy" not in cleaned
    assert "super-secret-custom-token-999" not in cleaned


@pytest.mark.asyncio
async def test_local_and_structured_deciders():
    local = get_decider("local")
    d1 = await local.assess_risk("press #1", target_desc='button "Delete Forever"')
    assert d1.value is True and d1.score >= 0.8

    d2 = await local.assess_risk("press #2", target_desc='button "Cancel"')
    assert d2.value is False and d2.score == 0.0

    fake_json_prov = FakeProvider(script=['{"risky": true, "score": 0.92, "reason": "submits payment"}'])
    sdec = StructuredDecider(fake_json_prov)
    d3 = await sdec.assess_risk("click 500 500", task="checkout")
    assert d3.value is True and d3.score == pytest.approx(0.92)
