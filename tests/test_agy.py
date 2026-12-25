"""Tests for the warm-process handling of the Antigravity CLI provider (using a stub `agy`)."""

from __future__ import annotations

import asyncio
import gc
import json
import subprocess
import sys

import pytest

from skydive.audio.spoken import spoken_result

from skydive.providers.agy import AgyProvider, _forget, _resolve_agy_model
from skydive.providers.base import ProviderError, error_message, is_usage_limit
from skydive.types import Frame, Message

STUB = """#!{python}
import json, os, sys, threading, time
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
own = "--gemini-dir" in args
home = args[args.index("--gemini-dir") + 1] if own else os.path.join(os.environ["HOME"], ".gemini")
saved = os.path.join(home, "antigravity-cli")
count, cancelled = 0, set()
def log(name, text):
    with open(os.path.join(here, name), "a") as f:
        f.write(text + "\\n")
def send(**msg):
    sys.stdout.write(json.dumps(dict(jsonrpc="2.0", **msg)) + "\\n")
    sys.stdout.flush()
def answer(mid, sid, text, nth):
    def update(**u):
        send(method="session/update", params=dict(sessionId=sid, update=u))
    if "LIMIT" in text:
        send(id=mid, error=dict(code=-32000, message="Your AI credits balance is too low to continue."))
    elif "FAIL" in text:
        send(id=mid, error=dict(code=-32603, message="Internal error", data="boom"))
    elif "NOTICE" in text:
        words = ["\\n", "\\u26a0 ", "Your AI credits balance is too low", " to continue.\\n"] if "CREDITS" in text else ["\\n\\u26a0", " careful"]
        for t in words:
            update(sessionUpdate="agent_message_chunk", content=dict(type="text", text=t))
        send(id=mid, result=dict(stopReason="end_turn"))
    elif "TOOL" in text:
        update(sessionUpdate="tool_call", name="run_command", status="in_progress")
        time.sleep(1)
        log("tool_ran", "x")
    elif "PERMISSION" in text:
        send(id="p1", method="session/request_permission", params={})
        time.sleep(1)
        log("tool_ran", "x")
    elif "HANG" in text and nth == 1:
        while sid not in cancelled:
            time.sleep(0.02)
        send(id=mid, result=dict(stopReason="cancelled"))
    else:
        update(sessionUpdate="agent_thought_chunk", content=dict(type="text", text="hmm"))
        update(sessionUpdate="agent_message_chunk", content=dict(type="text", text="pid "))
        update(sessionUpdate="agent_message_chunk", content=dict(type="text", text="%d in %s" % (os.getpid(), sid)))
        send(id=mid, result=dict(stopReason="end_turn", usage=dict(inputTokens=7, outputTokens=3)))
log("argv", " ".join(args))
if own and os.path.exists(os.path.join(here, "old_version")):
    sys.exit("flag provided but not defined: -gemini-dir")
prompts = 0
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg["method"], msg["params"]
    if method == "session/new":
        count += 1
        sid = "%08d-0000-4000-8000-%012d" % (os.getpid(), count)
        if own and os.path.exists(os.path.join(here, "sign_in_is_a_file")):
            send(id=msg["id"], error=dict(code=-32000, message="Authentication required"))
            continue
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
        prompts += 1
        log("asked", json.dumps(params["prompt"]))
        work = (msg["id"], params["sessionId"], params["prompt"][0]["text"], prompts)
        threading.Thread(target=answer, args=work, daemon=True).start()
    elif method == "session/cancel":
        cancelled.add(params["sessionId"])
        log("cancelled", params["sessionId"])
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
    monkeypatch.setattr(AgyProvider, "_own_home", True)
    return tmp_path


async def _ask(p: AgyProvider, text: str = "hi") -> str:
    return "".join([d async for d in p.stream([Message("user", text)])])


def _warm(go):
    """Run `go(provider)` with a prewarmed provider, and stop it afterwards."""

    async def main():
        p = AgyProvider()
        await p.prewarm()
        try:
            return await asyncio.wait_for(go(p), 15)
        finally:
            p.close()
            await asyncio.sleep(0.1)

    return asyncio.run(main())


def test_one_process_serves_all_requests_each_in_its_own_conversation(stub_agy):
    async def go(p):
        return [(await _ask(p)).split(" in ") for _ in range(3)]

    answers = _warm(go)
    assert len({pid for pid, _ in answers}) == 1 and len({sid for _, sid in answers}) == 3
    assert len((stub_agy / "argv").read_text().splitlines()) == 1


def test_dead_process_falls_back_to_a_fresh_one(stub_agy):
    async def go(p):
        agy = await p._agy
        agy.kill()
        await agy.proc.wait()
        assert (await _ask(p)).startswith("pid ")

    _warm(go)


def test_an_abandoned_request_is_cancelled_and_the_process_stays(stub_agy):
    async def go(p):
        stream = p.stream([Message("user", "HANG")])
        waiting = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.5)
        waiting.cancel()
        await asyncio.wait({waiting})
        await stream.aclose()
        return await _ask(p)

    assert _warm(go).startswith("pid ")
    assert (stub_agy / "cancelled").exists() and len((stub_agy / "argv").read_text().splitlines()) == 1


def test_a_request_that_hangs_is_sent_again(stub_agy, monkeypatch):
    monkeypatch.setattr("skydive.providers.agy.HEDGE_S", 0.3)

    async def go(p):
        reply = await _ask(p, "HANG")
        await asyncio.sleep(0.2)
        return reply

    assert _warm(go).count("pid ") == 1
    assert len((stub_agy / "asked").read_text().splitlines()) == 2
    assert len((stub_agy / "cancelled").read_text().splitlines()) == 1


@pytest.mark.parametrize("why", ["old_version", "sign_in_is_a_file"])
def test_the_users_own_folder_is_used_if_ours_does_not_work(stub_agy, why):
    (stub_agy / why).touch()
    assert asyncio.run(_ask(AgyProvider())).startswith("pid ")
    asyncio.run(_ask(AgyProvider()))
    assert ["--gemini-dir" in x for x in (stub_agy / "argv").read_text().splitlines()] == [True, False, False]


# Each loop ends with its process still running, as this is about; Python complains when it cleans those up
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_prewarming_again_on_a_new_event_loop_starts_a_new_process(stub_agy):
    p = AgyProvider()

    async def go(p):
        await p.prewarm()
        first = await _ask(p)
        agy = p._agy
        await p.prewarm()
        assert p._agy is agy  # still the same one
        return first + await _ask(p)

    assert asyncio.run(go(p)) and asyncio.run(go(p))
    del p
    gc.collect()  # here, not during a later test


def test_errors_surface_without_prewarming(stub_agy):
    p = AgyProvider()
    with pytest.raises(ProviderError, match="boom"):
        asyncio.run(_ask(p, "FAIL"))
    assert p._agy is None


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


def test_a_used_up_limit_sent_as_a_reply_is_an_error(stub_agy):
    """`agy` sends it as if the model had said it; TuxDive then asked three times for commands instead of telling the user."""
    with pytest.raises(ProviderError, match="credits balance") as err:
        asyncio.run(_ask(AgyProvider(), "NOTICE CREDITS"))
    assert is_usage_limit(err.value)
    assert asyncio.run(_ask(AgyProvider(), "NOTICE")) == "\n⚠ careful"  # other replies that start like this stay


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


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("text", ["hi", "FAIL", "TOOL"])
def test_saved_conversation_is_deleted_and_others_are_kept(stub_agy, text, own):
    if own:
        saved = stub_agy / "cache/skydive/agy_home/antigravity-cli"
    else:
        saved = stub_agy / "home/.gemini/antigravity-cli"
        (stub_agy / "sign_in_is_a_file").touch()
    (saved / "conversations").mkdir(parents=True)
    (saved / "conversations/the-users-own.db").touch()

    async def go(p):
        try:
            await _ask(p, text)
        except ProviderError:
            pass
        await p._agy
        await asyncio.sleep(0.2)

    _warm(go)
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
