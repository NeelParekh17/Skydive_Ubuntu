"""Official Google Antigravity CLI (`agy`) streaming provider.

Invokes the user's own installed, signed-in `agy` binary via documented CLI flags
(`--input-format`/`--output-format stream-json`, `--disable-slash-commands`, `--model`, `--effort`, `-p`).
Never reads, extracts, or touches any OAuth tokens or credential files.

For vision turns (screenshots), writes the JPEG to an isolated private temp folder
(`~/.cache/skydive/agy_frames`, mode 0700), instructs `agy` to read it read-only via
`view_file` without running commands or editing files, and deletes the file immediately
when the turn completes.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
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


def _frames_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "skydive" / "agy_frames"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def _resolve_agy_model(spec_model: str) -> tuple[str, str]:
    raw = (spec_model or "default").strip()
    low = raw.lower()
    if low in MODEL_ALIASES:
        return MODEL_ALIASES[low]
    return raw, "low"


def _build_prompt(messages: list[Message], image_paths: list[Path]) -> str:
    parts: list[str] = [
        "IMPORTANT EXECUTION CONSTRAINT: You are acting as the vision/planning model inside Skydive Ubuntu. "
        "Do NOT invoke any shell, file-edit, or external tools directly (EXCEPT `view_file` if screenshot "
        "image file path(s) are listed below). Reply ONLY with plain text following the [SYSTEM] instructions "
        'below — outputting Skydive DSL command lines (such as `run "..."`, `click ...`, `type ...`, '
        '`press ...`, `done "..."`) as plain text IS allowed and expected, because Skydive\'s host runtime '
        "and SafetyGate validate and execute them safely."
    ]
    if image_paths:
        paths_str = "\n".join(f"- {p}" for p in image_paths)
        parts.append(
            "Screenshot image file(s) for this turn (call `view_file` on each path first to inspect the screen):\n"
            f"{paths_str}"
        )
    for m in messages:
        role_tag = m.role.upper()
        parts.append(f"[{role_tag}]\n{m.content}")
    return "\n\n".join(parts)


@dataclass
class _Session:
    """One `agy` process waiting for a single prompt on stdin."""

    proc: asyncio.subprocess.Process
    stderr: IO[bytes]
    loop: asyncio.AbstractEventLoop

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
        frame_dir = str(_frames_cache_dir())
        model_arg, effort = _resolve_agy_model(self.model)
        cmd = [agy_bin, "--disable-slash-commands", "--input-format", "stream-json"]
        cmd += ["--output-format", "stream-json", "--sandbox", "--add-dir", frame_dir]
        if model_arg:
            cmd += ["--model", model_arg]
        if effort:
            cmd += ["--effort", effort]
        cmd += ["-p", ""]  # the prompt arrives on stdin
        stderr = tempfile.TemporaryFile()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,  # agy exits on EOF, so it cannot outlive Skydive
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            cwd=frame_dir,
            limit=8 * 1024 * 1024,
        )
        return _Session(proc, stderr, asyncio.get_running_loop())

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
        if spare is not None and spare.done():
            if not spare.cancelled() and spare.exception() is None:
                spare.result().kill()  # immediately: the loop may be about to stop
        elif spare is not None:
            spare.add_done_callback(
                lambda t: None if t.cancelled() or t.exception() is not None else t.result().kill()
            )

    async def _take(self) -> tuple[_Session, bool]:
        """Return (session, was_prewarmed), and start warming the next one."""
        spare, self._spare = self._spare, None
        self._refill()
        if spare is not None:
            try:
                session = await spare
                if session.usable():
                    return session, True
                session.kill()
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
        temp_paths: list[Path] = []
        frame_dir = _frames_cache_dir()
        try:
            for idx, frame in enumerate(images):
                fd, tmp_name = tempfile.mkstemp(prefix=f"frame-{idx}-", suffix=".jpg", dir=str(frame_dir))
                temp_paths.append(Path(tmp_name))
                try:
                    os.write(fd, frame.jpeg)
                finally:
                    os.close(fd)
                os.chmod(tmp_name, 0o600)

            async for delta in self._answer(_build_prompt(messages, temp_paths)):
                yield delta
        finally:
            for p in temp_paths:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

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
                session.kill()
                await session.proc.wait()  # immediate after SIGKILL; avoids leaking the transport
            session, may_retry = await self._spawn(), False
        self.timing.mark_done()

    async def _ask(self, session: _Session, prompt_text: str) -> AsyncIterator[str]:
        """Send one prompt and yield text until its `result` event (without waiting for process exit)."""
        proc = session.proc
        assert proc.stdin is not None and proc.stdout is not None
        event = {"event": "user", "message": {"role": "user", "content": prompt_text}}
        proc.stdin.write(json.dumps(event).encode() + b"\n")
        await proc.stdin.drain()
        self.timing.mark_headers()

        emitted_any = False
        while raw_line := await proc.stdout.readline():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            ev_type = ev.get("event")
            if ev_type == "step_update":
                su = ev.get("step_update") or {}
                if su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if isinstance(delta, str) and delta:
                        emitted_any = True
                        self.timing.mark_token()
                        yield delta
                    self._record_usage(su.get("usage"))
            elif ev_type == "result":
                res = ev.get("result") or {}
                status = str(res.get("status") or "")
                if status and status.upper() != "SUCCESS":
                    err_msg = str(res.get("error") or res.get("response") or status)
                    raise ProviderError(f"Antigravity CLI error: {err_msg[:220]}")
                self._record_usage(res.get("usage"))
                final_response = res.get("response")
                if not emitted_any and isinstance(final_response, str) and final_response:
                    self.timing.mark_token()
                    yield final_response
                return

        rc = await proc.wait()
        raise ProviderError(f"Antigravity CLI exited {rc} early: {session.error_text()[-220:] or 'no output'}")

    def _record_usage(self, usage: object) -> None:
        if isinstance(usage, dict):
            self.timing.input_tokens = usage.get("input_tokens")
            self.timing.output_tokens = usage.get("output_tokens")


def create(model: str, config) -> AgyProvider:
    return AgyProvider(model or "gemini-helium")
