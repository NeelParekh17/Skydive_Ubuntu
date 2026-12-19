"""Gemini through the user's own installed, signed-in Antigravity CLI (`agy:<model>`).

Runs the unmodified `agy` binary as an Agent Client Protocol server (`agy acp`), which takes screenshots inside the
request. (`agy -p` takes only text, so the model first had to open each screenshot with a tool: 3 to 4 s more per turn.)
Never reads, extracts, or touches any OAuth tokens or credential files.

`agy` is a coding agent, and with the user's "always proceed" setting it would run its own tools without asking,
past Skydive's SafetyGate. Text on the screen must never get that far, so there are three locks:
its agent profile has no tools, a hook denies every tool call (also of MCP servers, and also if `agy` ever ignores
the profile), and `agy` is stopped as soon as it announces a tool call.

`agy` saves every conversation, screenshots included, so Skydive deletes its own ones after each request.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, AsyncIterator, Sequence

from ..commands import NORM1000
from ..types import Frame, Message
from .base import ProviderError, StreamTiming, is_usage_limit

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
description: Plans desktop steps as plain text for Skydive Ubuntu.
tools: []
mainAgent: true
subagent: false
---

You are the planning model inside Skydive Ubuntu, a program that operates the user's Ubuntu desktop.
You have no tools; never call one. Follow the [SYSTEM] part of the message and reply with plain text only. When it
asks for command lines, writing them is how you act: Skydive reads your reply, checks each line for safety, carries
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


def _forget(sid: str) -> None:
    """Delete what `agy` saved of one of Skydive's own conversations (it holds the screenshots)."""
    try:
        if str(uuid.UUID(sid)) != sid:
            return
    except ValueError:
        return
    home = Path.home() / ".gemini" / "antigravity-cli"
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


@dataclass
class _Session:
    """One CLI process waiting for a single prompt on stdin."""

    proc: asyncio.subprocess.Process
    stderr: IO[bytes]
    loop: asyncio.AbstractEventLoop
    sid: str = ""  # the conversation `agy` opened for it

    def usable(self) -> bool:
        return self.proc.returncode is None and self.loop is asyncio.get_running_loop()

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
        if self.sid:
            _forget(self.sid)


class AgyProvider:
    """Streams responses from the official installed Google Antigravity CLI (`agy`).

    Starting `agy` costs several seconds, so after `prewarm()` one idle process is always kept
    ready. Each process serves exactly one request, so no context leaks between turns.
    """

    cli_name = "Antigravity CLI"
    supports_images = True
    # Gemini 4 models output 0-1000 normalized grid coordinates natively
    coordinate_space = NORM1000

    def __init__(self, model: str = "gemini-helium"):
        self.model = (model or "gemini-helium").strip()
        self.name = f"agy:{self.model}"
        self.timing = StreamTiming()
        self._keep_warm = False
        self._spare: asyncio.Task[_Session] | None = None

    async def _spawn(self) -> _Session:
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
            stdin=asyncio.subprocess.PIPE,  # agy exits on EOF, so it cannot outlive Skydive
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            cwd=cwd,
            limit=8 * 1024 * 1024,
        )
        session = _Session(proc, stderr, asyncio.get_running_loop())
        try:
            await asyncio.wait_for(self._open(session, cwd), START_TIMEOUT_S)
        except BaseException as exc:
            await session.end()
            if isinstance(exc, asyncio.TimeoutError):
                raise ProviderError("Antigravity CLI did not start in time.") from exc
            raise
        return session

    async def _open(self, session: _Session, cwd: str) -> None:
        """Open an empty conversation with the right model, so that only the prompt is left to send."""
        await self._call(session, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        session.sid = str(
            (await self._call(session, "session/new", {"cwd": cwd, "mcpServers": []})).get("sessionId") or ""
        )
        if not session.sid:
            raise ProviderError("Antigravity CLI opened no session.")
        model, effort = _resolve_agy_model(self.model)
        for option, value in (("model", model), ("thought_level", effort)):
            if value:
                params = {"sessionId": session.sid, "configId": option, "value": value}
                await self._call(session, "session/set_config_option", params)

    async def _call(self, session: _Session, method: str, params: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        async for kind, data in self._request(session, method, params):
            if kind == "result":
                result = data
        return result

    async def _request(
        self, session: _Session, method: str, params: dict[str, Any]
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Send one JSON-RPC request. Yields ("update", ...) while it runs and ("result", ...) at its end."""
        proc = session.proc
        assert proc.stdin is not None and proc.stdout is not None
        rid = uuid.uuid4().hex
        try:
            proc.stdin.write(
                json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).encode() + b"\n"
            )
            await proc.stdin.drain()
        except ConnectionError:
            pass  # it has ended; the reason is reported below
        while raw_line := await proc.stdout.readline():
            try:
                msg = json.loads(raw_line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg:
                if "id" in msg:  # `agy` asks for a permission or a file: that is a tool at work
                    raise ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped.")
                yield "update", (msg.get("params") or {}).get("update") or {}
            elif msg.get("id") == rid:
                if err := msg.get("error"):
                    raise self._rpc_error(err if isinstance(err, dict) else {"message": str(err)})
                yield "result", msg.get("result") or {}
                return
        rc = await proc.wait()
        why = session.error_text()[-220:] or "no output"
        hint = " `agy update` installs a version that Skydive can use." if method == "initialize" else ""
        raise ProviderError(f"Antigravity CLI exited {rc} early: {why}{hint}")

    def _rpc_error(self, err: dict[str, Any]) -> ProviderError:
        text = str(err.get("message") or "unknown error")
        data = err.get("data")
        if data:
            text += f" ({data if isinstance(data, str) else json.dumps(data)})"
        if re.search(r"authenticat|not (?:logged|signed) in", text, re.I):
            return ProviderError(
                f"Antigravity CLI is not signed in. Run `agy` in a terminal, then try again. ({text[:160]})"
            )
        return ProviderError(f"Antigravity CLI error: {text[:220]}")

    async def prewarm(self) -> None:
        """Keep one idle `agy` process ready from now on (for long-lived apps)."""
        self._keep_warm = True
        self._refill()

    def _refill(self) -> None:
        if self._keep_warm and self._spare is None:
            self._spare = asyncio.get_running_loop().create_task(self._spawn())

    def close(self) -> None:
        """Drop the idle process. Call on the event loop that owns it."""
        self._keep_warm = False
        spare, self._spare = self._spare, None
        if spare is not None:
            # Already done: this runs at once, because the loop may be about to stop
            self._drop(spare) if spare.done() else spare.add_done_callback(self._drop)

    @staticmethod
    def _drop(spare: asyncio.Task[_Session]) -> None:
        if not spare.cancelled() and spare.exception() is None:
            spare.result().kill()
            _forget(spare.result().sid)

    async def _take(self) -> tuple[_Session, bool]:
        """Return (session, was_prewarmed), and start warming the next one."""
        spare, self._spare = self._spare, None
        self._refill()
        if spare is not None:
            try:
                session = await spare
                if session.usable():
                    return session, True
                await session.end()
            except (OSError, ProviderError):
                pass
        return await self._spawn(), False

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        async for delta in self._answer(build_content(messages, images)):
            yield delta

    async def _answer(self, prompt: Any) -> AsyncIterator[str]:
        """Ask a warm process if there is one, else a new one, and always end it afterwards."""
        session, may_retry = await self._take()
        while True:
            emitted = False
            try:
                async for delta in self._ask(session, prompt):
                    emitted = True
                    yield delta
                break
            except (ProviderError, OSError) as exc:
                # An idle process may have gone stale, so ask a fresh one, once
                if emitted or not may_retry or is_usage_limit(exc):
                    if isinstance(exc, ProviderError):
                        raise
                    raise ProviderError(f"{self.cli_name} failed: {exc}") from exc
            finally:
                await session.end()
            session, may_retry = await self._spawn(), False
        self.timing.mark_done()

    async def _ask(self, session: _Session, content: list[dict[str, Any]]) -> AsyncIterator[str]:
        """Send one prompt and yield the reply (without waiting for process exit)."""
        self.timing.mark_headers()
        async for kind, data in self._request(
            session, "session/prompt", {"sessionId": session.sid, "prompt": content}
        ):
            if kind == "result":
                usage = data.get("usage") or {}
                self.timing.input_tokens = usage.get("inputTokens")
                self.timing.output_tokens = usage.get("outputTokens")
                self.timing.truncated = data.get("stopReason") == "max_tokens"
                if data.get("stopReason") in ("refusal", "cancelled"):
                    raise ProviderError(f"Antigravity CLI gave no answer ({data['stopReason']}).")
                return
            update = data.get("sessionUpdate")
            if update in ("tool_call", "tool_call_update"):
                raise ProviderError("Antigravity CLI tried to use a tool of its own, so it was stopped.")
            if update == "agent_message_chunk":
                text = (data.get("content") or {}).get("text")
                if isinstance(text, str) and text:
                    self.timing.mark_token()
                    yield text


def create(model: str, config) -> AgyProvider:
    return AgyProvider(model or "gemini-helium")
