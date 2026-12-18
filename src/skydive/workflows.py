"""Persistent reusable multi-step workflows/routines (~/.local/share/skydive/workflows.json).

A workflow remembers:
- `triggers`: phrases that activate the workflow (e.g. "book train", "train ticket", "irctc")
- `ask_if_missing`: the only trip/task-specific details to ask the user for when omitted
- `defaults`: remembered personal preferences/profile values (never passwords, PINs, OTPs, CVVs, or keys)
- `steps`: ordered playbook steps to follow
- `notes`: guardrails or site quirks (e.g. pause on CAPTCHA / final payment)

Like MemoryStore, workflows are written with mode 0o600, sanitized against prompt-injection
markers, and never weaken SafetyGate confirmations.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .secrets import redact

MAX_WORKFLOWS = 30
MAX_STEPS = 20
MAX_STEP_LEN = 260
RECENT_CONTINUATION_S = 10 * 60

_INJECTION_MARKERS = re.compile(
    r"`{3,}|~{3,}|<\|[^|<>]*\|>|</?\s*(?:system|user|assistant|developer|instructions?|tool)\b[^>]*>|"
    r"\[/?INST\]|<<\s*/?\s*SYS\s*>>|^[#>\s]+|[-=_*]{3,}",
    re.I,
)
_CREDENTIAL = re.compile(r"\b(?:password|passcode|pin|otp|cvv|secret\s+key|api\s+key)\b", re.I)

_LIST_WF = re.compile(
    r"(?:what|which|show|list)\s+(?:all\s+)?(?:my\s+|your\s+)?(?:saved\s+)?(?:workflows?|routines?)(?:\s+do\s+you\s+(?:know|have))?",
    re.I,
)
_FORGET_WF = re.compile(
    r"(?:please\s+)?(?:forget|delete|remove)\s+(?:the\s+)?(?:workflow|routine)\s+(?P<name>.+)",
    re.I,
)
_SAVE_WF = re.compile(
    r"(?:please\s+)?(?:save|remember)\s+(?:this\s+(?:workflow|routine|process|procedure)|how\s+(?:we|you)\s+did\s+(?:this|that))\s+as\s+(?P<name>.+)",
    re.I,
)
_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "to",
        "for",
        "on",
        "in",
        "of",
        "by",
        "my",
        "me",
        "i",
        "please",
        "can",
        "you",
        "do",
        "it",
        "this",
        "that",
        "and",
        "or",
        "via",
        "with",
        "from",
    }
)


def sanitize_workflow_text(text: str, *, max_len: int = MAX_STEP_LEN) -> str:
    """Clean whitespace and strip prompt-injection markers without mangling normal URLs or steps."""
    out = " ".join(str(text).split())[:max_len]
    while True:
        cleaned = " ".join(_INJECTION_MARKERS.sub(" ", out).split())
        if cleaned == out:
            return cleaned
        out = cleaned


def _contains_secret(text: str) -> bool:
    return bool(_CREDENTIAL.search(text)) or redact(text) != text


def _keywords(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) >= 2 and w not in _STOPWORDS}


@dataclass
class Workflow:
    name: str
    triggers: list[str] = field(default_factory=list)
    ask_if_missing: list[str] = field(default_factory=list)
    defaults: dict[str, str] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def sanitize(self) -> "Workflow":
        clean_name = sanitize_workflow_text(self.name, max_len=100)
        clean_triggers = [t for raw in self.triggers if (t := sanitize_workflow_text(raw, max_len=80))]
        if not clean_triggers and clean_name:
            clean_triggers = [clean_name.lower()]
        clean_ask = [a for raw in self.ask_if_missing if (a := sanitize_workflow_text(raw, max_len=100))]
        clean_defaults: dict[str, str] = {}
        for k, v in self.defaults.items():
            ck = sanitize_workflow_text(k, max_len=80)
            cv = sanitize_workflow_text(v, max_len=MAX_STEP_LEN)
            if ck and cv and not _contains_secret(f"{ck} {cv}"):
                clean_defaults[ck] = cv
        clean_steps = [
            s
            for raw in self.steps[:MAX_STEPS]
            if (s := sanitize_workflow_text(raw, max_len=MAX_STEP_LEN)) and not _contains_secret(s)
        ]
        clean_notes = [
            n
            for raw in self.notes[:10]
            if (n := sanitize_workflow_text(raw, max_len=MAX_STEP_LEN)) and not _contains_secret(n)
        ]
        return Workflow(
            name=clean_name,
            triggers=clean_triggers[:12],
            ask_if_missing=clean_ask[:10],
            defaults=clean_defaults,
            steps=clean_steps,
            notes=clean_notes,
            updated_at=float(self.updated_at or time.time()),
        )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Workflow | None":
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("name") or "").strip()
        if not name:
            return None
        wf = cls(
            name=name,
            triggers=[str(x) for x in (raw.get("triggers") or [])],
            ask_if_missing=[str(x) for x in (raw.get("ask_if_missing") or [])],
            defaults={str(k): str(v) for k, v in (raw.get("defaults") or {}).items()}
            if isinstance(raw.get("defaults"), dict)
            else {},
            steps=[str(x) for x in (raw.get("steps") or [])],
            notes=[str(x) for x in (raw.get("notes") or [])],
            updated_at=float(raw.get("updated_at") or time.time()),
        ).sanitize()
        return wf if wf.name else None

    def matches_text(self, text: str) -> bool:
        low = text.strip().lower()
        if not low:
            return False
        for trig in self.triggers:
            tl = trig.strip().lower()
            if not tl:
                continue
            if len(tl) >= 4 and tl in low:
                return True
            t_words = _keywords(tl)
            if t_words and t_words <= _keywords(low):
                return True
        name_words = _keywords(self.name)
        text_words = _keywords(low)
        return len(name_words) >= 2 and name_words <= text_words

    def format_lines(self) -> list[str]:
        lines = [f"  Workflow: {self.name}"]
        if self.ask_if_missing:
            lines.append(
                "  Ask the user ONLY if missing from their request or earlier messages: "
                + ", ".join(self.ask_if_missing)
            )
        if self.defaults:
            lines.append("  Remembered defaults (use automatically without asking unless overridden):")
            for k, v in self.defaults.items():
                lines.append(f"    - {k}: {v}")
        if self.steps:
            lines.append("  Steps:")
            for idx, step in enumerate(self.steps, start=1):
                lines.append(f"    {idx}. {step}")
        if self.notes:
            lines.append("  Important rules:")
            for note in self.notes:
                lines.append(f"    - {note}")
        return lines


class WorkflowStore:
    """Persistent workflow library (`path=None` keeps everything in memory for tests)."""

    def __init__(self, path: Path | None):
        self.path = path
        self._lock = threading.Lock()
        self._items: list[Workflow] = []

    def _load(self) -> list[Workflow]:
        if self.path is not None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                raw_list = raw.get("workflows", []) if isinstance(raw, dict) else raw
                if isinstance(raw_list, list):
                    self._items = [wf for item in raw_list if (wf := Workflow.from_dict(item)) is not None][:MAX_WORKFLOWS]
            except (OSError, ValueError, AttributeError):
                pass
        return self._items

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"workflows": [asdict(w) for w in self._items]}, f, indent=2, ensure_ascii=False)
        tmp.replace(self.path)

    def list_all(self) -> list[Workflow]:
        with self._lock:
            return list(self._load())

    def get(self, name: str) -> Workflow | None:
        q = name.strip().lower()
        if not q:
            return None
        with self._lock:
            items = self._load()
            for wf in items:
                if wf.name.lower() == q:
                    return wf
            for wf in items:
                if q in wf.name.lower() or any(q in t.lower() for t in wf.triggers):
                    return wf
        return None

    def upsert(self, workflow: Workflow) -> Workflow:
        clean = workflow.sanitize()
        if not clean.name:
            raise ValueError("Workflow name is required.")
        clean.updated_at = time.time()
        with self._lock:
            items = self._load()
            kept = [w for w in items if w.name.lower() != clean.name.lower()]
            kept.append(clean)
            self._items = kept[-MAX_WORKFLOWS:]
            self._save()
        return clean

    def remove(self, name: str) -> bool:
        q = name.strip().lower()
        if not q:
            return False
        with self._lock:
            items = self._load()
            kept = [w for w in items if w.name.lower() != q and q not in w.name.lower()]
            if len(kept) == len(items):
                return False
            self._items = kept
            self._save()
            return True

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._save()

    def export_to(self, dest: Path, *, name: str = "") -> int:
        """Export one or all saved workflows (sanitized, secret-free) to a JSON file."""
        if name:
            wf = self.get(name)
            items = [wf] if wf is not None else []
        else:
            items = self.list_all()
        if not items:
            return 0
        payload = {"version": 1, "workflows": [asdict(w.sanitize()) for w in items]}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return len(items)

    def import_from(self, src: Path) -> int:
        """Import workflows from a JSON file, sanitizing every field and skipping secrets."""
        raw = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("workflows"), list):
            entries = raw["workflows"]
        elif isinstance(raw, list):
            entries = raw
        elif isinstance(raw, dict):
            entries = [raw]
        else:
            return 0
        imported = 0
        for item in entries:
            wf = Workflow.from_dict(item) if isinstance(item, dict) else None
            if wf is not None:
                self.upsert(wf)
                imported += 1
        return imported

    def match(
        self,
        task_text: str,
        *,
        recent: list[dict[str, Any]] | None = None,
        now: float | None = None,
    ) -> list[Workflow]:
        """Return workflows matching `task_text` or an active recent follow-up conversation."""
        with self._lock:
            items = list(self._load())
        if not items:
            return []
        direct = [wf for wf in items if wf.matches_text(task_text)]
        if direct:
            return direct[:2]
        # Follow-up replies (e.g. answering "From, To, Date, Train?" or continuing after CAPTCHA)
        # often omit the trigger phrase; check the most recent entries from the last 10 minutes.
        if recent:
            t = time.time() if now is None else now
            fresh = [r for r in recent[-3:] if t - float(r.get("ts") or 0) <= RECENT_CONTINUATION_S]
            for entry in reversed(fresh):
                probe = f"{entry.get('task', '')} {entry.get('result', '')}"
                found = [wf for wf in items if wf.matches_text(probe)]
                if found:
                    return found[:2]
        return []

    def context_lines(
        self,
        task_text: str,
        *,
        recent: list[dict[str, Any]] | None = None,
        now: float | None = None,
    ) -> list[str]:
        matched = self.match(task_text, recent=recent, now=now)
        if not matched:
            return []
        lines = [
            "Saved workflow(s) matching this request (follow these remembered defaults and steps; "
            "do NOT ask for anything already remembered below):"
        ]
        for wf in matched:
            lines.extend(wf.format_lines())
        return lines

    def handle_request(
        self,
        text: str,
        *,
        recent_tasks: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Handle conversational workflow management: list, delete, or save recent steps as a workflow."""
        req = text.strip().rstrip(" .!?")
        if _LIST_WF.fullmatch(req):
            items = self.list_all()
            if not items:
                return "No saved workflows yet. Finish a task and say 'save this workflow as <name>'."
            lines = ["Saved workflows:"]
            for wf in items:
                ask = f" (asks only: {', '.join(wf.ask_if_missing)})" if wf.ask_if_missing else ""
                lines.append(f"- {wf.name}{ask}")
            return "\n".join(lines)

        if m := _FORGET_WF.fullmatch(req):
            target = m["name"].strip().strip("\"'")
            if self.remove(target):
                return f"Deleted workflow '{target}'."
            return f"No saved workflow matches '{target}'."

        if m := _SAVE_WF.fullmatch(req):
            name = sanitize_workflow_text(m["name"].strip().strip("\"'"), max_len=100)
            if not name or _contains_secret(name):
                return "Please give a valid workflow name without secrets."
            steps: list[str] = []
            for entry in (recent_tasks or [])[-8:]:
                if not entry.get("ok"):
                    continue
                t_str = sanitize_workflow_text(str(entry.get("task") or ""))
                r_str = sanitize_workflow_text(str(entry.get("result") or ""))
                if not t_str or _contains_secret(f"{t_str} {r_str}"):
                    continue
                for opened in entry.get("opened") or []:
                    o_str = sanitize_workflow_text(str(opened))
                    if o_str and not _contains_secret(o_str) and o_str not in steps:
                        steps.append(o_str)
                step_line = f"{t_str} -> {r_str}" if r_str and r_str.lower() != t_str.lower() else t_str
                if step_line not in steps:
                    steps.append(step_line)
            if not steps:
                return f"I don't have recent completed steps to save for '{name}' yet."
            triggers = [name.lower()]
            words = list(_keywords(name))
            if len(words) >= 2:
                triggers.append(" ".join(words))
            wf = self.upsert(Workflow(name=name, triggers=triggers, steps=steps[-MAX_STEPS:]))
            return f"Saved workflow '{wf.name}' with {len(wf.steps)} step(s)."

        return None
