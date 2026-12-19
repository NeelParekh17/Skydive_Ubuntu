"""Tests for the warm-process handling of the Antigravity CLI provider (using a stub `agy`)."""

from __future__ import annotations

import asyncio
import sys

import pytest

from skydive.audio.spoken import spoken_result

from skydive.providers.agy import AgyProvider
from skydive.providers.base import ProviderError, error_message, is_usage_limit
from skydive.types import Message

STUB = """#!{python}
import json, os, sys, time
line = sys.stdin.readline()
if not line:
    sys.exit(0)
text = json.loads(line)["message"]["content"]
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "asked"), "a") as f:
    f.write("x")
def emit(**ev):
    print(json.dumps(ev), flush=True)
if "LIMIT" in text:
    emit(event="result", result=dict(status="ERROR", response="", error="Your AI credits balance is too low to continue."))
elif "FAIL" in text:
    emit(event="result", result=dict(status="ERROR", error="boom"))
else:
    emit(event="step_update", step_update=dict(step_type="agent_response", text_delta="pid %d" % os.getpid()))
    emit(event="result", result=dict(status="SUCCESS", response="x"))
time.sleep(30)  # a slow exit must not delay the caller
"""


@pytest.fixture
def stub_agy(tmp_path, monkeypatch):
    exe = tmp_path / "agy"
    exe.write_text(STUB.replace("{python}", sys.executable))
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


async def _ask(p: AgyProvider, text: str = "hi") -> str:
    return "".join([d async for d in p.stream([Message("user", text)])])


def test_prewarmed_process_is_used_once_then_replaced(stub_agy):
    async def go():
        p = AgyProvider()
        await p.prewarm()
        warm = await p._spare
        first = await asyncio.wait_for(_ask(p), 5)
        second = await asyncio.wait_for(_ask(p), 5)
        assert first == f"pid {warm.proc.pid}" and second != first
        last = await p._spare
        p.close()
        await asyncio.wait_for(last.proc.wait(), 5)

    asyncio.run(go())


def test_dead_spare_falls_back_to_fresh_process(stub_agy):
    async def go():
        p = AgyProvider()
        await p.prewarm()
        spare = await p._spare
        spare.kill()
        await spare.proc.wait()
        assert (await asyncio.wait_for(_ask(p), 5)).startswith("pid ")
        p.close()
        await asyncio.sleep(0.1)

    asyncio.run(go())


def test_errors_surface_without_prewarming(stub_agy):
    p = AgyProvider()
    with pytest.raises(ProviderError, match="boom"):
        asyncio.run(_ask(p, "FAIL"))
    assert p._spare is None


@pytest.mark.parametrize("text, asked", [("LIMIT", 1), ("FAIL", 2)])
def test_errors_surface_with_a_prewarmed_process(stub_agy, tmp_path, text, asked):
    """Each retry used to take a new prewarmed process, so a used-up limit was retried forever and never shown."""

    async def go():
        p = AgyProvider()
        await p.prewarm()
        try:
            with pytest.raises(ProviderError) as err:
                await asyncio.wait_for(_ask(p, text), 10)
        finally:
            p.close()
            await asyncio.sleep(0.1)
        return err.value

    exc = asyncio.run(go())
    assert len((tmp_path / "asked").read_text()) == asked
    assert is_usage_limit(exc) is (text == "LIMIT")


def test_usage_limit_is_said_in_plain_words():
    exc = ProviderError("Antigravity CLI error: Your AI credits balance is too low to continue.")
    msg = error_message(exc, "gemini-helium")
    assert msg.startswith("Usage limit reached for gemini-helium.") and "credits balance" in msg
    assert spoken_result(False, msg) == "Failed: Usage limit reached for gemini helium."
    assert is_usage_limit(ProviderError("HTTP 429 from host", status=429))
    assert not is_usage_limit(ProviderError("Disk quota exceeded"))
