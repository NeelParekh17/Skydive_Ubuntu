"""Tests for the warm-process handling of the Antigravity CLI provider (using a stub `agy`)."""

from __future__ import annotations

import asyncio
import sys

import pytest

from skydive.providers.agy import AgyProvider
from skydive.providers.base import ProviderError
from skydive.types import Message

STUB = """#!{python}
import json, os, sys, time
line = sys.stdin.readline()
if not line:
    sys.exit(0)
text = json.loads(line)["message"]["content"]
def emit(**ev):
    print(json.dumps(ev), flush=True)
if "FAIL" in text:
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
