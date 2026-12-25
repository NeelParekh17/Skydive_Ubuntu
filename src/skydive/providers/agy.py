"""Gemini through the user's own installed, signed-in Antigravity CLI (`agy:<model>`).

Runs the unmodified `agy` binary as an Agent Client Protocol server (`agy acp`), which takes screenshots inside the
request. (`agy -p` takes only text, so the model first had to open each screenshot with a tool: 3 to 4 s more per turn.)
Never reads, extracts, or touches any OAuth tokens or credential files.

`agy` is a coding agent, and with the user's "always proceed" setting it would run its own tools without asking,
past TuxDive's SafetyGate. Text on the screen must never get that far, so there are three locks:
its agent profile has no tools, a hook denies every tool call (also of MCP servers, and also if `agy` ever ignores
the profile), and `agy` is stopped as soon as it announces a tool call. It also runs with a settings folder of its own,
so it does not even start the user's MCP servers.

`agy` saves every conversation, screenshots included, so TuxDive deletes its own ones after each request.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import IO, Any, AsyncIterator, Sequence

from ..commands import NORM1000
from ..types import Frame, Message
from .base import ProviderError, StreamTiming, is_self_tool_abort, is_usage_limit

# Friendly short aliases accepted after `agy:`
MODEL_ALIASES: dict[str, tuple[str, str]] = {
    "default": ("", "low"),
    "helium": ("gemini-helium", "low"),
    "hydrogen": ("gemini-4-hydrogen", "low"),
    "carbon": ("gemini-4-carbon", "low"),
    "neon": ("gemini-4-neon", "low"),
    "gemini-helium": ("gemini-helium", "low"),
    "gemini-4-hydrogen": ("gemini-4-hydrogen", "low"),
    "gemini-4-carbon": ("gemini-4-carbon", "low"),
    "gemini-4-neon": ("gemini-4-neon", "low"),
}


AGENT = "skydive-planner"
_AGENT_FILE = f"""---
name: {AGENT}
description: Plans desktop steps as plain text for TuxDive.
tools: []
mainAgent: true
subagent: false
---

You are the planning model inside TuxDive, a program that operates the user's Ubuntu desktop.
You have no tools; never call one. Follow the [SYSTEM] part of the message and reply with plain text only. When it
asks for command lines, writing them is how you act: TuxDive reads your reply, checks each line for safety, carries
it out and shows you the result next turn. So never say that you cannot run commands.
"""
_DENY = json.dumps({"decision": "deny", "reason": "No tools here. Reply with plain text."})
_HOOKS_FILE = json.dumps(
    {
        "skydive-no-tools": {
            "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": f"echo '{_DENY}'"}]}]
        }
    },
    indent=2,
)
START_TIMEOUT_S = 45.0
HEDGE_S = 4.5  # nearly all replies have begun by then
MAX_ASKED = 200  # then a new process takes over, in case `agy` keeps something of every request


def _workspace() -> Path:
    """The folder `agy` works in, holding the two files that take its tools away. Raises if they cannot be written."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "skydive" / "agy_planner"
    try:
        for name, text in {f"agents/{AGENT}.md": _AGENT_FILE, "hooks.json": _HOOKS_FILE}.items():
            path = base / ".agents" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(path)  # another `agy` may be reading it
        base.chmod(0o700)
    except (OSError, UnicodeDecodeError) as exc:
        raise ProviderError(
            f"Antigravity CLI was not started, because its tools could not be turned off: {exc}"
        ) from exc
    return base


def _own_folder() -> Path:
    """TuxDive's own settings folder for `agy`. The sign-in is not in it: that is in the desktop's keyring."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "skydive" / "agy_home"
    base.mkdir(parents=True, exist_ok=True)
    base.chmod(0o700)
    return base


def _forget(sid: str, gemini_dir: Path | None = None) -> None:
    """Delete what `agy` saved of one of TuxDive's own conversations (it holds the screenshots)."""
    try:
        if str(uuid.UUID(sid)) != sid:
            return
    except ValueError:
        return
    home = (gemini_dir or Path.home() / ".gemini") / "antigravity-cli"
    files = [home / "conversations" / f"{sid}.db{end}" for end in ("", "-wal", "-shm")]
    for path in [*files, home / "annotations" / f"{sid}.pbtxt"]:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    shutil.rmtree(home / "brain" / sid, ignore_errors=True)


def _resolve_agy_model(spec_model: str) -> tuple[str, str]:
    raw = (spec_model or "default").strip()
    low = raw.lower()
    if low in MODEL_ALIASES:
        return MODEL_ALIASES[low]
    if m := re.fullmatch(r"(.+)-(low|medium|high|xhigh)", low):  # the names `agy models` lists
        return m[1], m[2]
    return raw, "low"


def build_content(messages: list[Message], images: Sequence[Frame]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": "\n\n".join(f"[{m.role.upper()}]\n{m.content}" for m in messages)}
    ]
    content += [{"type": "image", "mimeType": f.mime, "data": f.b64()} for f in images]
    return content


class _Agy:
    """One running `agy acp`. It serves many requests, each in a conversation of its own."""

    def __init__(self, proc: asyncio.subprocess.Process, stderr: IO[bytes], home: Path):
        self.proc = proc
        self.stderr = stderr
        self.home = home
        self.loop = asyncio.get_running_loop()
        self.asked = 0
        self.sids: set[str] = set()  # conversations that are still on disk
        self.failure: ProviderError | None = None
        self._answers: dict[str, asyncio.Queue[tuple[str, Any]]] = {}  # by request id, and by conversation
        self._reader = self.loop.create_task(self._read())

    def usable(self) -> bool:
        return self.failure is None and self.proc.returncode is None and self.loop is asyncio.get_running_loop()

    async def _read(self) -> None:
        """Hand every message to the request it belongs to. A tool call ends the process, whoever asked for it."""
        assert self.proc.stdout is not None
        try:
            while raw_line := await self.proc.stdout.readline():
                try:
                    msg = json.loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg:
                    params = msg.get("params") or {}
                    update = params.get("update") or {}
                    # With an id, `agy` asks for a permission or a file: that is a tool at work
                    if "id" in msg or update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        self.kill()
                        self._fail(ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped."))
                        return
                    if queue := self._answers.get(str(params.get("sessionId") or "")):
                        queue.put_nowait(("update", update))
                elif queue := self._answers.get(str(msg.get("id"))):
                    if err := msg.get("error"):
                        queue.put_nowait(("error", _rpc_error(err if isinstance(err, dict) else {"message": str(err)})))
                    else:
                        queue.put_nowait(("result", msg.get("result") or {}))
        except (OSError, ValueError) as exc:
            self.kill()
            self._fail(ProviderError(f"Antigravity CLI sent something unreadable: {exc}"))
            return
        rc = await self.proc.wait()
        why = self.error_text()[-220:] or "no output"
        hint = "" if self.sids else " `agy update` installs a version that TuxDive can use."
        self._fail(ProviderError(f"Antigravity CLI exited {rc} early: {why}{hint}"))

    def _fail(self, exc: ProviderError) -> None:
        self.failure = self.failure or exc
        for queue in self._answers.values():
            queue.put_nowait(("error", self.failure))

    def _send(self, **msg: Any) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.is_closing():
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")

    async def request(self, method: str, params: dict[str, Any], sid: str = "") -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Send one JSON-RPC request. Yields ("update", ...) of conversation `sid` and ("result", ...) at its end."""
        if self.failure is not None:
            raise self.failure
        rid = uuid.uuid4().hex
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._answers[rid] = queue
        if sid:
            self._answers[sid] = queue
        try:
            self._send(id=rid, method=method, params=params)
            while True:
                kind, data = await queue.get()
                if kind == "error":
                    raise data
                yield kind, data
                if kind == "result":
                    return
        finally:
            self._answers.pop(rid, None)
            self._answers.pop(sid, None)

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        async for kind, data in self.request(method, params):
            if kind == "result":
                return data
        return {}

    async def open(self, model: str, effort: str) -> str:
        """Open an empty conversation with the right model, so that only the prompt is left to send."""
        new = await self.call("session/new", {"cwd": str(_workspace()), "mcpServers": []})
        sid = str(new.get("sessionId") or "")
        if not sid:
            raise ProviderError("Antigravity CLI opened no session.")
        self.sids.add(sid)
        for option, value in (("model", model), ("thought_level", effort)):
            if value:
                await self.call("session/set_config_option", {"sessionId": sid, "configId": option, "value": value})
        return sid

    async def forget(self, sid: str, *, cancel: bool) -> None:
        """End a conversation and delete what `agy` saved of it."""
        try:
            if cancel:
                self._send(method="session/cancel", params={"sessionId": sid})
            await asyncio.wait_for(self.call("session/close", {"sessionId": sid}), 3)
        except (ProviderError, OSError, asyncio.TimeoutError):
            pass
        if self.failure is None:
            _forget(sid, self.home)  # it stays in `sids`, as `agy` may still write to it; see `end`

    def kill(self) -> None:
        if self.proc.stdin is not None:
            self.proc.stdin.close()
        if self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass

    def error_text(self) -> str:
        self.stderr.seek(0)
        return self.stderr.read().decode("utf-8", errors="replace").strip()

    async def end(self) -> None:
        self.kill()
        await self.proc.wait()  # immediate after SIGKILL; avoids leaking the transport
        for sid in self.sids:
            _forget(sid, self.home)
        self._fail(ProviderError("Antigravity CLI was closed."))


def _rpc_error(err: dict[str, Any]) -> ProviderError:
    text = str(err.get("message") or "unknown error")
    data = err.get("data")
    if data:
        text += f" ({data if isinstance(data, str) else json.dumps(data)})"
    if re.search(r"authenticat|not (?:logged|signed) in", text, re.I):
        return ProviderError(
            f"Antigravity CLI is not signed in. Run `agy` in a terminal, then try again. ({text[:160]})"
        )
    return ProviderError(f"Antigravity CLI error: {text[:220]}")


class AgyProvider:
    """Streams responses from the official installed Google Antigravity CLI (`agy`).

    Starting `agy` costs two to three seconds, so after `prewarm()` one process stays, with an empty conversation
    ready. Every request gets a conversation of its own, so no context leaks between turns.
    """

    cli_name = "Antigravity CLI"
    supports_images = True
    # Gemini 4 models output 0-1000 normalized grid coordinates natively
    coordinate_space = NORM1000
    _own_home = True  # False once `agy` turned out not to work with a folder of ours, see `_start`

    def __init__(self, model: str = "gemini-helium"):
        self.model = (model or "gemini-helium").strip()
        self.name = f"agy:{self.model}"
        self.timing = StreamTiming()
        self._keep_warm = False
        self._loop: asyncio.AbstractEventLoop | None = None  # the one that `prewarm` was called on
        self._agy: asyncio.Task[_Agy] | None = None
        self._ready: asyncio.Task[str] | None = None  # the empty conversation for the next request
        self._chores: set[asyncio.Task[None]] = set()

    async def _start(self) -> _Agy:
        """Start `agy` with a settings folder of ours. With the user's own one, all their plugins, skills and MCP
        servers are described to the model in every request, which is about 15,000 tokens."""
        if AgyProvider._own_home:
            try:
                return await self._launch(_own_folder())
            except (ProviderError, OSError) as exc:
                if "tools could not be turned off" in str(exc):
                    raise
                # The sign-in may be a file in the user's folder, or this version does not know the option
                agy = await self._launch(None)
                AgyProvider._own_home = False
                return agy
        return await self._launch(None)

    async def _launch(self, home: Path | None) -> _Agy:
        agy_bin = shutil.which("agy") or (
            str(Path.home() / ".local/bin/agy") if (Path.home() / ".local/bin/agy").is_file() else None
        )
        if not agy_bin:
            raise ProviderError("Antigravity CLI (`agy`) was not found on PATH or ~/.local/bin/agy.")
        cwd = str(_workspace())
        stderr = tempfile.TemporaryFile()
        proc = await asyncio.create_subprocess_exec(
            agy_bin,
            "acp",
            "--sandbox",
            "--agent",
            AGENT,
            *(("--gemini-dir", str(home)) if home else ()),
            stdin=asyncio.subprocess.PIPE,  # agy exits on EOF, so it cannot outlive TuxDive
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            cwd=cwd,
            limit=8 * 1024 * 1024,
        )
        agy = _Agy(proc, stderr, home or Path.home() / ".gemini")
        try:
            async with asyncio.timeout(START_TIMEOUT_S):
                await agy.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
                sid = await agy.open(*_resolve_agy_model(self.model))
        except BaseException as exc:
            await agy.end()
            if isinstance(exc, TimeoutError):
                raise ProviderError("Antigravity CLI did not start in time.") from exc
            raise
        self._ready = asyncio.get_running_loop().create_task(_value(sid))
        return agy

    async def prewarm(self) -> None:
        """Keep `agy` running from now on (for long-lived apps)."""
        self._keep_warm = True
        if self._loop is not (loop := asyncio.get_running_loop()):
            # A process from a loop that is over ends by itself: its input closes when nothing refers to it any more
            if self._agy is not None and self._agy.done() and not self._agy.cancelled() and self._agy.exception() is None:
                for sid in self._agy.result().sids:
                    _forget(sid, self._agy.result().home)
            self._agy = self._ready = None
            self._loop = loop
        if self._agy is None:
            self._agy = asyncio.get_running_loop().create_task(self._start())

    def close(self) -> None:
        """Stop `agy`. Call on the event loop that owns it."""
        self._keep_warm = False
        self._drop()

    def _drop(self) -> None:
        running, self._agy, self._ready = self._agy, None, None
        if running is not None:
            # Already done: this runs at once, because the loop may be about to stop
            self._end_started(running) if running.done() else running.add_done_callback(self._end_started)

    @staticmethod
    def _end_started(running: asyncio.Task[_Agy]) -> None:
        if not running.cancelled() and running.exception() is None:
            agy = running.result()
            agy.kill()
            for sid in agy.sids:
                _forget(sid, agy.home)

    async def _take(self) -> tuple[_Agy, bool]:
        """The running `agy`, and whether it was already there."""
        if self._agy is not None:
            running = self._agy
            try:
                agy = await asyncio.shield(running)
                if agy.usable():
                    return agy, True
                await agy.end()
            except (OSError, ProviderError):
                pass
            if self._agy is running:
                self._agy = self._ready = None
        self._agy = asyncio.get_running_loop().create_task(self._start())
        return await asyncio.shield(self._agy), False

    async def _conversation(self, agy: _Agy) -> str:
        ready, self._ready = self._ready, None
        if ready is not None:
            try:
                return await ready
            except (OSError, ProviderError):
                pass
        return await agy.open(*_resolve_agy_model(self.model))

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        prompt = build_content(messages, images)
        for attempt in range(2):
            emitted = was_running = False
            agy: _Agy | None = None
            try:
                agy, was_running = await self._take()
                async for delta in self._ask(agy, prompt):
                    if not emitted and self._keep_warm:
                        self._prepare(agy)  # the next request must not wait for its conversation
                    emitted = True
                    yield delta
                self.timing.mark_done()
                return
            except (ProviderError, OSError) as exc:
                self._drop()  # what went wrong may have left it in a bad state
                if agy is not None:
                    await agy.end()  # until it is really gone
                # An idle process may have gone stale, so ask a fresh one, once
                if emitted or attempt or not was_running or is_usage_limit(exc) or is_self_tool_abort(exc):
                    if isinstance(exc, ProviderError):
                        raise
                    raise ProviderError(f"{self.cli_name} failed: {exc}") from exc
            finally:
                await self._tidy()

    def _prepare(self, agy: _Agy) -> None:
        if self._ready is None and agy.asked < MAX_ASKED:
            self._ready = agy.loop.create_task(agy.open(*_resolve_agy_model(self.model)))
            self._ready.add_done_callback(lambda t: t.cancelled() or t.exception())  # raised where it is used

    async def _tidy(self) -> None:
        """After a request: get ready for the next one, or stop `agy` if nobody asked to keep it."""
        if not self._keep_warm:
            running = self._agy
            self._drop()
            if running is not None and running.done() and not running.cancelled() and running.exception() is None:
                await running.result().end()
            return
        if self._agy is not None and self._agy.done() and not self._agy.cancelled() and self._agy.exception() is None:
            agy = self._agy.result()
            if agy.usable() and agy.asked < MAX_ASKED:
                self._prepare(agy)
                return
            self._drop()
        if self._agy is None:
            self._agy = asyncio.get_running_loop().create_task(self._start())
            self._agy.add_done_callback(lambda t: t.cancelled() or t.exception())

    async def _ask(self, agy: _Agy, prompt: list[dict[str, Any]]) -> AsyncIterator[str]:
        """Send one prompt and yield the reply. If no reply has begun after HEDGE_S, send it a second time and take
        the one that begins first: now and then a single request hangs for many seconds."""
        events: asyncio.Queue[tuple[str, str, Any]] = asyncio.Queue()
        runs: dict[str, asyncio.Task[None]] = {}

        async def run(sid: str) -> None:
            try:
                async for kind, data in agy.request("session/prompt", {"sessionId": sid, "prompt": prompt}, sid):
                    events.put_nowait((sid, kind, data))
            except (ProviderError, OSError) as exc:
                events.put_nowait((sid, "error", exc))

        def begin(sid: str) -> None:
            agy.asked += 1
            runs[sid] = agy.loop.create_task(run(sid))

        done: set[str] = set()
        chosen = ""
        held: str | None = ""  # the start of the reply, until it is clear that it is not a notice from `agy` itself
        try:
            begin(await self._conversation(agy))
            self.timing.mark_headers()
            hedge_at: float | None = agy.loop.time() + HEDGE_S
            while True:
                try:
                    async with asyncio.timeout_at(None if chosen else hedge_at):
                        sid, kind, data = await events.get()
                except TimeoutError:
                    hedge_at = None
                    begin(await agy.open(*_resolve_agy_model(self.model)))
                    continue
                if kind in ("result", "error"):
                    done.add(sid)
                if chosen and sid != chosen:
                    continue
                if kind == "error":
                    if not chosen and len(done) < len(runs) and not is_usage_limit(data) and agy.usable():
                        continue  # the other one may still answer
                    raise data
                if kind == "result":
                    if held and held.strip():
                        # `agy` reports a used-up limit as if the model had said it
                        if is_usage_limit(notice := ProviderError(f"Antigravity CLI: {held.strip().lstrip('⚠️ ')}")):
                            raise notice
                        yield held
                    usage = data.get("usage") or {}
                    self.timing.input_tokens = usage.get("inputTokens")
                    self.timing.output_tokens = usage.get("outputTokens")
                    self.timing.truncated = data.get("stopReason") == "max_tokens"
                    if data.get("stopReason") in ("refusal", "cancelled"):
                        raise ProviderError(f"Antigravity CLI gave no answer ({data['stopReason']}).")
                    return
                if data.get("sessionUpdate") == "agent_message_chunk":
                    text = (data.get("content") or {}).get("text")
                    if isinstance(text, str) and text:
                        chosen = sid
                        self.timing.mark_token()
                        if held is not None:
                            held += text
                            if not held.strip() or held.lstrip().startswith("⚠"):
                                continue
                            text, held = held, None
                        yield text
        finally:
            for sid, task in runs.items():
                task.cancel()
                chore = agy.loop.create_task(agy.forget(sid, cancel=sid not in done))
                self._chores.add(chore)
                chore.add_done_callback(self._chores.discard)


async def _value(sid: str) -> str:
    return sid


def create(model: str, config) -> AgyProvider:
    return AgyProvider(model or "gemini-helium")
