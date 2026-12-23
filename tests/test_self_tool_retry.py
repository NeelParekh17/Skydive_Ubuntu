"""Blocked CLI self-tool attempts must retry cleanly instead of aborting the whole task."""

from __future__ import annotations

import asyncio


from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.config import Config
from skydive.providers.base import ProviderError, is_self_tool_abort
from skydive.providers.fake import FakeProvider
from skydive.types import Mode


class ScriptedProvider:
    name = "fake:scripted"
    model = "scripted"
    coordinate_space = "pixels"

    def __init__(self, steps):
        self._steps = list(steps)
        self.calls = 0
        self.prompts: list[str] = []
        self.timing = FakeProvider().timing

    async def stream(self, messages, images=(), max_tokens=0):
        self.calls += 1
        self.prompts.append(messages[-1].content)
        action = self._steps[self.calls - 1]
        for chunk in action.get("chunks", ()):
            yield chunk
            await asyncio.sleep(0)
        if exc := action.get("error"):
            raise exc


def _agent(provider, max_turns: int = 10):
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False, max_turns=max_turns), fake=True)
    agent.provider = provider
    return agent


def test_is_self_tool_abort_matches_raw_and_wrapped():
    assert is_self_tool_abort(ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped."))
    assert is_self_tool_abort(
        ProviderError("openai-compatible error: Antigravity CLI tried to use a tool of its own, so it was stopped.")
    )
    assert not is_self_tool_abort(ProviderError("HTTP 429 rate limit", status=429))
    assert not is_self_tool_abort(RuntimeError("Antigravity CLI tried to use a tool of its own, so it was stopped."))


def test_self_tool_abort_recovers_and_ignores_stray_done():
    logs: list[str] = []
    provider = ScriptedProvider(
        [
            {
                "chunks": ['done "premature"\n'],
                "error": ProviderError(
                    "openai-compatible error: Antigravity CLI tried to use a tool of its own, so it was stopped."
                ),
            },
            {"chunks": ['done "recovered cleanly"\n']},
        ]
    )
    res = asyncio.run(
        _agent(provider).run(
            "Do the task",
            mode=Mode.DRIVE,
            callbacks=RunCallbacks(on_log=logs.append),
        )
    )
    assert res.ok is True
    assert res.summary == "recovered cleanly"
    assert provider.calls == 2
    assert "NEVER call external/built-in tools" in provider.prompts[1]
    assert any("[self-tool blocked] (1/3)" in line for line in logs)


def test_self_tool_abort_stops_after_three_consecutive():
    err = ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped.")
    provider = ScriptedProvider([{"error": err}, {"error": err}, {"error": err}, {"chunks": ['done "never"\n']}])
    res = asyncio.run(_agent(provider).run("Do the task", mode=Mode.DRIVE))
    assert res.ok is False
    assert provider.calls == 3
    assert "kept trying to use its own tools" in res.summary


def test_clean_turn_resets_self_tool_abort_counter():
    err = ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped.")
    provider = ScriptedProvider(
        [
            {"error": err},
            {"error": err},
            {"chunks": ["wait 0.1\n"]},
            {"error": err},
            {"error": err},
            {"chunks": ['done "all good"\n']},
        ]
    )
    res = asyncio.run(_agent(provider).run("Do the task", mode=Mode.DRIVE))
    assert res.ok is True
    assert res.summary == "all good"
    assert provider.calls == 6
