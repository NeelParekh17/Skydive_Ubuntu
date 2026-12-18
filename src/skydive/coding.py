"""Hand a coding job to Claude Code, Codex or Antigravity, in one project folder and without a window."""

from __future__ import annotations

import re
import shlex
import shutil

from .commands import quote

# Each may change files inside the folder it is started in, and nothing more than its own sandbox allows
AGENTS: dict[str, tuple[str, list[str]]] = {
    "claude": ("Claude Code", ["claude", "-p", "--permission-mode", "acceptEdits"]),
    "codex": ("Codex", ["codex", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "--color", "never"]),
    "agy": ("Antigravity", ["agy", "--sandbox", "-p"]),
}
_NAMES = {"claude": "claude", "claude code": "claude", "codex": "codex", "antigravity": "agy", "agy": "agy"}
TIMEOUT_S = 1800.0

_REQUEST = re.compile(
    r"^\W*(?:please\s+)?(?:ask|tell|get|have|let)\s+(claude(?:\s+code)?|codex|antigravity|agy)\s+(?:to\s+)?(.{4,900})"
    r"\s+(?:in|inside|for)\s+(?:the\s+|my\s+)?(.{2,120}?)\s+(?:folder|project|repo|repository|directory)\W*$",
    re.I | re.S,
)


def agent_key(name: str) -> str | None:
    return _NAMES.get(" ".join(name.lower().split()))


def delegate_line(text: str) -> str | None:
    """'Ask Claude Code to fix the tests in my REA project' as a command, or None."""
    m = _REQUEST.match(text)
    return f"delegate {quote(agent_key(m[1]) or '')} {quote(m[2].strip())} in {quote(m[3].strip())}" if m else None


def installed(key: str) -> bool:
    return shutil.which(AGENTS[key][1][0]) is not None


def shell_command(key: str, prompt: str, folder: str) -> str:
    return f"cd {shlex.quote(folder)} && {shlex.join([*AGENTS[key][1], prompt])}"
