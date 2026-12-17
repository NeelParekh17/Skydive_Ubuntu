"""Per-app custom instructions (~/.config/skydive/app-notes.json).

Sent only while that specific app is active/targeted, sanitized against prompt-injection
markers, and capped at 10 apps x 5 notes. Never disables safety confirmations.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import config_dir

MAX_APPS = 10
MAX_NOTES_PER_APP = 5
MAX_NOTE_LEN = 200

_INJECTION_MARKERS = re.compile(
    r"`{3,}|~{3,}|<\|[^|<>]*\|>|</?\s*(?:system|user|assistant|developer|instructions?|tool)\b[^>]*>|"
    r"\[/?INST\]|<<\s*/?\s*SYS\s*>>|^[#>\s]+|[-=_*]{3,}",
    re.I,
)


def sanitize_note(text: str) -> str:
    out = " ".join(str(text).split())[:MAX_NOTE_LEN]
    while True:
        cleaned = " ".join(_INJECTION_MARKERS.sub(" ", out).split())
        if cleaned == out:
            return cleaned
        out = cleaned


class AppNotesStore:
    def __init__(self, path: Path | None = None):
        self.path = path or (config_dir() / "app-notes.json")

    def load(self) -> dict[str, list[str]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    str(k): [str(x) for x in v[:MAX_NOTES_PER_APP]]
                    for k, v in list(data.items())[:MAX_APPS]
                    if isinstance(v, list)
                }
        except Exception:
            pass
        return {}

    def save(self, notes: dict[str, list[str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")

    def add(self, app_name: str, note: str) -> list[str]:
        app = sanitize_note(app_name)
        cleaned = sanitize_note(note)
        if not app or not cleaned:
            raise ValueError("Both app name and note text are required.")
        data = self.load()
        if app not in data and len(data) >= MAX_APPS:
            raise ValueError(f"Maximum of {MAX_APPS} apps reached; remove an app first.")
        items = data.get(app, [])
        if len(items) >= MAX_NOTES_PER_APP:
            raise ValueError(f"Maximum of {MAX_NOTES_PER_APP} notes for {app!r}.")
        items.append(cleaned)
        data[app] = items
        self.save(data)
        return items

    def remove(self, app_name: str) -> bool:
        data = self.load()
        key = next((k for k in data if k.lower() == app_name.strip().lower()), None)
        if key is None:
            return False
        del data[key]
        self.save(data)
        return True

    def clear(self) -> None:
        self.save({})

    def for_app(self, app_name: str | None) -> list[str]:
        if not app_name:
            return []
        target = app_name.strip().lower()
        data = self.load()
        for k, vals in data.items():
            if k.lower() == target or k.lower() in target or target in k.lower():
                return vals
        return []
