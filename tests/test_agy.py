"""Tests for the warm-process handling of the Antigravity CLI provider (using a stub `agy`)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys

import pytest

from skydive.audio.spoken import spoken_result

from skydive.providers.agy import AgyProvider, _forget, _resolve_agy_model
from skydive.providers.base import ProviderError, error_message, is_usage_limit
from skydive.types import Frame, Message

STUB = """#!{python}
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
sid = "%08d-0000-4000-8000-000000000000" % os.getpid()
saved = os.path.join(os.environ["HOME"], ".gemini", "antigravity-cli")
def log(name, text):
    with open(os.path.join(here, name), "a") as f:
        f.write(text + "\\n")
def send(**msg):
    print(json.dumps(dict(jsonrpc="2.0", **msg)), flush=True)
def update(**u):
    send(method="session/update", params=dict(sessionId=sid, update=u))
log("argv", " ".join(sys.argv[1:]))
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg["method"], msg["params"]
    if method == "session/new":
        for d in ("conversations", "brain/" + sid):
            os.makedirs(os.path.join(saved, d), exist_ok=True)
        open(os.path.join(saved, "conversations", sid + ".db"), "w").close()
        send(id=msg["id"], result=dict(sessionId=sid))
    elif method == "session/set_config_option":
        log("options", params["configId"] + "=" + params["value"])
        if params["value"] == "nope":
            send(id=msg["id"], error=dict(code=-32602, message="Unknown model ID: nope"))
        else:
            send(id=msg["id"], result={})
    elif method == "session/prompt":
        log("asked", json.dumps(params["prompt"]))
        text = params["prompt"][0]["text"]
        if "LIMIT" in text:
            send(id=msg["id"], error=dict(code=-32000, message="Your AI credits balance is too low to continue."))
        elif "FAIL" in text:
            send(id=msg["id"], error=dict(code=-32603, message="Internal error", data="boom"))
        elif "TOOL" in text:
            update(sessionUpdate="tool_call", name="run_command", status="in_progress")
            time.sleep(1)
            log("tool_ran", "x")
        elif "PERMISSION" in text:
            send(id="p1", method="session/request_permission", params={})
            time.sleep(1)
            log("tool_ran", "x")
        else:
            update(sessionUpdate="agent_thought_chunk", content=dict(type="text", text="hmm"))
            update(sessionUpdate="agent_message_chunk", content=dict(type="text", text="pid "))
            update(sessionUpdate="agent_message_chunk", content=dict(type="text", text=str(os.getpid())))
            send(id=msg["id"], result=dict(stopReason="end_turn", usage=dict(inputTokens=7, outputTokens=3)))
        time.sleep(30)  # a slow exit must not delay the caller
    else:
        send(id=msg["id"], result={})
"""


@pytest.fixture
def stub_agy(tmp_path, monkeypatch):
    exe = tmp_path / "agy"
    exe.write_text(STUB.replace("{python}", sys.executable))
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path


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
    assert len((tmp_path / "asked").read_text().splitlines()) == asked
    assert is_usage_limit(exc) is (text == "LIMIT")


def test_usage_limit_is_said_in_plain_words():
    exc = ProviderError("Antigravity CLI error: Your AI credits balance is too low to continue.")
    msg = error_message(exc, "gemini-helium")
    assert msg.startswith("Usage limit reached for gemini-helium.") and "credits balance" in msg
    assert spoken_result(False, msg) == "Failed: Usage limit reached for gemini helium."
    assert is_usage_limit(ProviderError("HTTP 429 from host", status=429))
    assert not is_usage_limit(ProviderError("Disk quota exceeded"))


def test_screenshot_goes_inside_the_request(stub_agy):
    frame = Frame(jpeg=b"\xff\xd8jpeg", width=10, height=10, screen_width=10, screen_height=10)
    p = AgyProvider("gemini-4-hydrogen")

    async def go():
        return "".join(
            [d async for d in p.stream([Message("system", "S"), Message("user", "U")], images=[frame])]
        )

    assert asyncio.run(go()).startswith("pid ")
    text, image = json.loads((stub_agy / "asked").read_text())
    assert text["text"] == "[SYSTEM]\nS\n\n[USER]\nU"
    assert image == {"type": "image", "mimeType": "image/jpeg", "data": frame.b64()}
    assert (stub_agy / "options").read_text().split() == ["model=gemini-4-hydrogen", "thought_level=low"]
    assert (p.timing.input_tokens, p.timing.output_tokens) == (7, 3)


def test_agy_starts_without_tools(stub_agy):
    """With "always proceed" in the user's settings `agy` ran shell commands and MCP tools without asking."""
    asyncio.run(_ask(AgyProvider()))
    assert "--agent skydive-planner" in (stub_agy / "argv").read_text()
    root = stub_agy / "cache/skydive/agy_planner/.agents"
    assert "\ntools: []\n" in (root / "agents/skydive-planner.md").read_text()
    (group,) = json.loads((root / "hooks.json").read_text())["skydive-no-tools"]["PreToolUse"]
    out = subprocess.run(
        ["/bin/sh", "-c", group["hooks"][0]["command"]], capture_output=True, text=True
    ).stdout
    assert group["matcher"] == "*" and json.loads(out)["decision"] == "deny"


def test_changed_lock_files_are_put_back(stub_agy):
    root = stub_agy / "cache/skydive/agy_planner/.agents"
    root.mkdir(parents=True)
    (root / "hooks.json").write_text("{}")
    asyncio.run(_ask(AgyProvider()))
    assert "deny" in (root / "hooks.json").read_text()


def test_agy_is_not_started_if_its_tools_cannot_be_turned_off(stub_agy):
    (stub_agy / "cache").write_text("a file, not a folder")
    with pytest.raises(ProviderError, match="tools could not be turned off"):
        asyncio.run(_ask(AgyProvider()))
    assert not (stub_agy / "argv").exists()


@pytest.mark.parametrize("text", ["TOOL", "PERMISSION"])
def test_agy_is_stopped_when_it_reaches_for_a_tool(stub_agy, text):
    with pytest.raises(ProviderError, match="tool of its own"):
        asyncio.run(_ask(AgyProvider(), text))
    assert not (stub_agy / "tool_ran").exists()


@pytest.mark.parametrize("text", ["hi", "FAIL", "TOOL"])
def test_saved_conversation_is_deleted_and_others_are_kept(stub_agy, text):
    saved = stub_agy / "home/.gemini/antigravity-cli"
    (saved / "conversations").mkdir(parents=True)
    (saved / "conversations/the-users-own.db").touch()

    async def go():
        p = AgyProvider()
        await p.prewarm()
        await p._spare
        try:
            await _ask(p, text)
        except ProviderError:
            pass
        last = await p._spare
        p.close()
        await last.proc.wait()
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert [f.name for f in (saved / "conversations").iterdir()] == ["the-users-own.db"]
    assert not list((saved / "brain").iterdir())


def test_forget_takes_only_a_conversation_id(stub_agy):
    brain = stub_agy / "home/.gemini/antigravity-cli/brain"
    (brain / "keep").mkdir(parents=True)
    for bad in ("", ".", "..", "../brain", "keep"):
        _forget(bad)
    assert (brain / "keep").is_dir()


def test_unknown_model_is_reported(stub_agy):
    with pytest.raises(ProviderError, match="Unknown model ID"):
        asyncio.run(_ask(AgyProvider("nope")))


def test_model_names():
    assert _resolve_agy_model("") == ("", "low")
    assert _resolve_agy_model("helium") == ("gemini-helium", "low")
    assert _resolve_agy_model("gemini-helium-medium") == ("gemini-helium", "medium")
