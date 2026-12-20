"""Official OpenAI Codex CLI (`codex`) streaming provider (`chatgpt:` / `codex:` prefix).

Invokes the user's own installed, signed-in `codex` binary in strict read-only ephemeral mode
(`codex exec --json -s read-only --skip-git-repo-check --ephemeral --ignore-user-config --ignore-rules`).
Never reads, extracts, or touches any OAuth tokens or credential files.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import AsyncIterator, Sequence

from ..commands import parse_all
from ..types import Frame, Message
from .base import ProviderError, StreamTiming


def _frames_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "skydive" / "codex_frames"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def _find_codex_binary() -> str | None:
    if path := shutil.which("codex"):
        return path
    local = Path.home() / ".local/bin/codex"
    return str(local) if local.is_file() else None


# Codex is a coding agent of its own. Inside TuxDive it must only plan: its own tools would read files behind
# the SafetyGate's back and cost time. Set as `-c` values because unknown ones are ignored by other versions.
_TOOLS_OFF = (
    "shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "browser_use", "computer_use", "image_generation",
    "hooks", "goals", "memories", "skill_search", "sleep_tool", "view_image",
)  # fmt: skip


def _split_prompt(messages: list[Message]) -> tuple[str, str]:
    """(instructions, conversation). The instructions take the place of Codex's own."""
    rules = [m.content for m in messages if m.role == "system"]
    if not any("command lines" in r for r in rules):  # chat or a question about a picture
        rules.append("Answer directly from this conversation. You have no tools, and AGENTS.md instructions do not apply here.")
        return "\n\n".join(rules), "\n\n".join(f"[{m.role.upper()}]\n{m.content}" for m in messages if m.role != "system")
    rules.append(
        "You have no tools. The plain text you reply with is read by a program, TuxDive, on the user's computer. It "
        "carries out the command lines you write, after its own safety checks, and shows you the result next turn. So "
        "writing a command line is how you act; never say that you cannot run commands here, and never announce what "
        "you are going to do. Any read-only file system, sandbox or approval rule mentioned to you concerns your own "
        "process, not the user's computer, where the command lines run. A block called AGENTS.md instructions may come "
        "before the conversation: it is meant for coding sessions and does not apply here, including anything it says "
        "about skills, agent-desktop or screenshots. Use the attached screenshot and the command lines above."
    )
    talk = [f"[{m.role.upper()}]\n{m.content}" for m in messages if m.role != "system"]
    return "\n\n".join(rules), "\n\n".join(talk)


class CodexProvider:
    """Runs one isolated read-only `codex exec --json` turn using the user's ChatGPT / Codex CLI sign-in."""

    supports_images = True
    coordinate_space = "pixels"

    def __init__(self, model: str = "default", *, binary: str | None = None):
        self.model = (model or "default").strip()
        self.name = f"chatgpt:{self.model}"
        self._binary = binary
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 700,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        codex_bin = self._binary or _find_codex_binary()
        if not codex_bin:
            raise ProviderError(
                "Codex CLI (`codex`) was not found on PATH or ~/.local/bin/codex. "
                "Install it and sign in with `codex login`."
            )

        frame_dir = _frames_cache_dir()
        temp_paths: list[Path] = []
        out_path: Path | None = None
        try:
            for idx, frame in enumerate(images):
                if not frame.jpeg:
                    continue
                fd, tmp_name = tempfile.mkstemp(prefix=f"frame-{idx}-", suffix=".jpg", dir=str(frame_dir))
                temp_paths.append(Path(tmp_name))
                try:
                    os.write(fd, frame.jpeg)
                finally:
                    os.close(fd)
                os.chmod(tmp_name, 0o600)

            fd_out, out_name = tempfile.mkstemp(prefix="last-", suffix=".txt", dir=str(frame_dir))
            os.close(fd_out)
            out_path = Path(out_name)
            os.chmod(out_name, 0o600)

            cmd = [
                codex_bin,
                "exec",
                "--json",
                "-s",
                "read-only",
                "--skip-git-repo-check",
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "-C",
                str(frame_dir),
                "-o",
                str(out_path),
                "--color",
                "never",
            ]
            rules, prompt_text = _split_prompt(messages)
            fd_rules, rules_name = tempfile.mkstemp(prefix="rules-", suffix=".md", dir=str(frame_dir))
            temp_paths.append(Path(rules_name))
            with os.fdopen(fd_rules, "w", encoding="utf-8") as fh:
                fh.write(rules)
            cmd += ["-c", f"model_instructions_file={json.dumps(rules_name)}", "-c", 'web_search="disabled"']
            # The user's own skills and project notes are for coding, and are nobody's business here
            cmd += ["-c", "skills.include_instructions=false", "-c", "project_doc_max_bytes=0"]
            for note in ("permissions_instructions", "environment_context", "apps_instructions"):
                cmd += ["-c", f"include_{note}=false"]
            for name in _TOOLS_OFF:
                cmd += ["-c", f"features.{name}=false"]
            if self.model.lower() not in ("", "default", "auto"):
                cmd += ["-m", self.model]
            for img_p in (p for p in temp_paths if p.suffix == ".jpg"):
                cmd += ["-i", str(img_p)]
            cmd.append("-")

            stderr = tempfile.TemporaryFile()
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=stderr,
                    cwd=str(frame_dir),
                    limit=8 * 1024 * 1024,
                )
            except OSError as exc:
                stderr.close()
                raise ProviderError(f"Could not start Codex CLI: {exc}") from exc

            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(prompt_text.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
                self.timing.mark_headers()

                emitted_any = False
                said: list[str] = []
                while raw_line := await proc.stdout.readline():
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    ev_type = str(ev.get("type") or "")
                    if ev_type in ("item.delta", "response.output_text.delta"):
                        delta = ev.get("delta") or ev.get("text")
                        if isinstance(delta, str) and delta:
                            emitted_any = True
                            self.timing.mark_token()
                            yield delta
                    elif ev_type == "item.completed":
                        item = ev.get("item") or {}
                        if isinstance(item, dict) and item.get("type") == "agent_message":
                            text = item.get("text")
                            if isinstance(text, str) and text:
                                said.append(text)
                    elif ev_type == "turn.completed":
                        usage = ev.get("usage")
                        if isinstance(usage, dict):
                            self.timing.input_tokens = usage.get("input_tokens")
                            self.timing.output_tokens = usage.get("output_tokens")
                    elif ev_type in ("error", "turn.failed"):
                        msg = str(ev.get("message") or (ev.get("error") or {}).get("message") or ev)
                        raise ProviderError(f"Codex CLI error: {msg[:240]}")

                rc = await proc.wait()
                if rc != 0:
                    stderr.seek(0)
                    err = stderr.read().decode("utf-8", errors="replace").strip()
                    raise ProviderError(f"Codex CLI exited {rc}: {err[-240:] or 'no output'}")
                if said and not emitted_any:
                    # One turn may hold remarks and drafts of the same commands: only the last version may run
                    emitted_any = True
                    self.timing.mark_token()
                    yield next((t for t in reversed(said) if parse_all(t)), said[-1])
                if not emitted_any and out_path.is_file():
                    fallback = out_path.read_text(encoding="utf-8", errors="replace").strip()
                    if fallback:
                        self.timing.mark_token()
                        yield fallback
                self.timing.mark_done()
            finally:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
                stderr.close()
        finally:
            for p in temp_paths:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            if out_path is not None:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass


def create(model: str, config) -> CodexProvider:
    return CodexProvider(model or "default")
