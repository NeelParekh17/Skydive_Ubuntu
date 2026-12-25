"""Persistent memory shared by planner and chat (~/.local/share/skydive/memory.json).

- recent: the last few requests and what happened, so "the same tab" or "that video" make sense
- facts: things the user explicitly asked to remember ("remember that ...")

Only the user's own words can create facts; text seen on screen never does.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from .instant import FILE_KINDS
from .notes import sanitize_note
from .secrets import redact

MAX_FACTS = 50
MAX_RECENT = 8
RECENT_WINDOW_S = 12 * 3600

_REMEMBER = re.compile(r"(?:please\s+)?remember\s+(?:that\s+)?(?P<fact>.+)", re.I | re.S)
_FORGET = re.compile(r"(?:please\s+)?forget\s+(?:about\s+|that\s+)?(?P<what>.+)", re.I | re.S)
_RECALL = re.compile(r"what\s+(?:do|did)\s+(?:you|i)\s+(?:remember|ask\s+you\s+to\s+remember)(?:\s+about\s+me)?", re.I)
_CREDENTIAL = re.compile(r"\b(?:password|passcode|pin|otp|cvv|secret\s+key|api\s+key)\b", re.I)


_PATH = re.compile(r"(?:~|/)[^\s\"'`<>|;:*?]*/[^\"'`<>|;:*?\n]*?\.[A-Za-z0-9]{2,5}\b")
_EXTENSIONS = frozenset(FILE_KINDS["file"].split())


def files_of(steps: list[str], summary: str, since: float) -> list[str]:
    """The files a request was about: those its summary names, else those it made, else those it opened."""
    found: dict[str, str] = {}  # path -> the step it was seen in
    for text in (*steps, summary):
        for p in _PATH.findall(text):
            path = os.path.expanduser(p)
            if path.rpartition(".")[2].lower() in _EXTENSIONS and os.path.isfile(path):
                found[os.path.normpath(path)] = text
    named = [p for p in found if os.path.basename(p) in summary]
    made = [p for p in found if not p.startswith("/tmp/") and os.path.getmtime(p) >= since]
    opened = [p for p, step in found.items() if step.startswith(("open ", "view "))]
    return [p for p in (named or made or opened)[-3:] if redact(p) == p and len(p) <= 300]


class MemoryStore:
    """`path=None` keeps everything in memory (tests, demo)."""

    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, list] = {"facts": [], "recent": []}

    def _load(self) -> dict[str, list]:
        if self.path is not None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._data = {
                    "facts": [str(f) for f in raw.get("facts", [])],
                    "recent": [r for r in raw.get("recent", []) if isinstance(r, dict)],
                }
            except (OSError, ValueError, AttributeError):
                pass
        return self._data

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        tmp.replace(self.path)

    def record(self, task: str, summary: str, *, ok: bool, opened: list[str] | None = None, files: list[str] | None = None) -> None:
        entry = {
            "ts": time.time(),
            "task": sanitize_note(redact(task)),
            "result": sanitize_note(redact(summary)),
            "ok": ok,
            "opened": [redact(o)[:300] for o in (opened or [])[-4:]],
            "files": files or [],
        }
        with self._lock:
            data = self._load()
            data["recent"] = [*data["recent"], entry][-MAX_RECENT:]
            self._save()

    def handle_request(self, text: str) -> str | None:
        """Answer "remember ...", "forget ..." and "what do you remember?"; None for anything else."""
        req = text.strip().rstrip(" .!?")
        if _RECALL.fullmatch(req):
            with self._lock:
                facts = list(self._load()["facts"])
            return "I remember:\n" + "\n".join(f"- {f}" for f in facts) if facts else "Nothing saved yet."
        if m := _REMEMBER.fullmatch(req):
            fact = sanitize_note(m["fact"])
            if not fact or fact.lower() in {"it", "this", "that"}:
                return None
            if _CREDENTIAL.search(fact) or redact(fact) != fact:
                return "I don't store passwords or keys in memory, because memory is sent to the AI model."
            with self._lock:
                data = self._load()
                data["facts"] = [*(f for f in data["facts"] if f.lower() != fact.lower()), fact][-MAX_FACTS:]
                self._save()
            return f"Got it, I'll remember: {fact}"
        if m := _FORGET.fullmatch(req):
            what = m["what"].strip().lower()
            if what in {"it", "this", "that"}:
                return None
            with self._lock:
                data = self._load()
                if what in {"everything", "all", "all of it"}:
                    data["facts"], data["recent"] = [], []
                    self._save()
                    return "Memory cleared."
                words = set(re.findall(r"\w+", what))
                keep = [f for f in data["facts"] if not words <= set(re.findall(r"\w+", f.lower()))]
                removed = len(data["facts"]) - len(keep)
                if removed:
                    data["facts"] = keep
                    self._save()
            return f"Forgot {removed} saved item(s)." if removed else f"I had nothing saved about {m['what'].strip()}."
        return None

    def recent_entries(self, now: float | None = None) -> list[dict]:
        """Return recent task entries within the active memory window."""
        t = time.time() if now is None else now
        with self._lock:
            recent = list(self._load()["recent"])
        return [r for r in recent if t - float(r.get("ts") or 0) <= RECENT_WINDOW_S]

    def last_file(self, kind: str, ref: str) -> str:
        """The one file that "that PDF" can mean, or "" if none or several fit. See `LastFile.ref`."""
        wanted = set(FILE_KINDS[kind].split())
        recent = self.recent_entries()
        per_request = [[f for f in r.get("files") or [] if f.rpartition(".")[2].lower() in wanted] for r in recent]
        if ref == "it":
            per_request = per_request[-1:]
        fits = [set(files) for files in per_request if files]
        if not fits:
            return ""
        meant = set().union(*fits) if ref == "the" else fits[-1]
        path = next(iter(meant)) if len(meant) == 1 else ""
        return path if os.path.isfile(path) else ""

    def context_lines(self, now: float | None = None) -> list[str]:
        """Memory formatted for a model prompt."""
        t = time.time() if now is None else now
        with self._lock:
            data = self._load()
            facts, recent = list(data["facts"]), list(data["recent"])
        lines: list[str] = []
        if facts:
            lines.append("Things the user asked you to remember:")
            lines += [f"  - {f}" for f in facts]
        recent = [r for r in recent if t - float(r.get("ts") or 0) <= RECENT_WINDOW_S]
        if recent:
            lines.append("Earlier requests, oldest first (already handled; context only):")
            for r in recent:
                mins = max(0, round((t - float(r["ts"])) / 60))
                lines.append(
                    f'  - {mins} min ago: "{r.get("task", "")}" -> {"OK" if r.get("ok") else "FAILED"}: {r.get("result", "")}'
                )
                lines += [f"      {o}" for o in r.get("opened") or []]
                lines += [f"      file: {f}" for f in r.get("files") or []]
        return lines
