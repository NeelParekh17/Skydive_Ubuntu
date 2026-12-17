"""Persistent multi-chat conversation history (~/.local/share/skydive/chats.json)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import data_dir


@dataclass
class ChatMessage:
    role: str  # "user" | "assistant" | "system"
    content: str
    timestamp: float = field(default_factory=time.time)
    model: str = ""
    mode: str = ""
    steps: list[dict[str, str]] = field(default_factory=list)
    latency_ms: float = 0.0
    had_screen: bool = False


@dataclass
class ChatThread:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    title: str = "New Chat"
    model: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    messages: list[ChatMessage] = field(default_factory=list)


class ChatStore:
    """Stores ChatGPT/Gemini-style conversation threads locally on Ubuntu."""

    MAX_THREADS = 60

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "chats.json")

    def load_all(self) -> list[ChatThread]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            threads: list[ChatThread] = []
            for item in raw[: self.MAX_THREADS]:
                if not isinstance(item, dict):
                    continue
                msgs = [
                    ChatMessage(
                        role=str(m.get("role", "user")),
                        content=str(m.get("content", "")),
                        timestamp=float(m.get("timestamp", 0.0)),
                        model=str(m.get("model", "")),
                        mode=str(m.get("mode", "")),
                        steps=list(m.get("steps") or []),
                        latency_ms=float(m.get("latency_ms", 0.0)),
                        had_screen=bool(m.get("had_screen", False)),
                    )
                    for m in (item.get("messages") or [])
                    if isinstance(m, dict)
                ]
                threads.append(
                    ChatThread(
                        id=str(item.get("id") or uuid.uuid4().hex[:10]),
                        title=str(item.get("title") or "New Chat"),
                        model=str(item.get("model") or ""),
                        created_at=float(item.get("created_at", time.time())),
                        updated_at=float(item.get("updated_at", time.time())),
                        messages=msgs,
                    )
                )
            threads.sort(key=lambda t: t.updated_at, reverse=True)
            return threads
        except Exception:
            return []

    def save_all(self, threads: list[ChatThread]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(threads, key=lambda t: t.updated_at, reverse=True)[: self.MAX_THREADS]
        payload = [asdict(t) for t in ordered]
        self.path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def upsert(self, thread: ChatThread) -> list[ChatThread]:
        threads = [t for t in self.load_all() if t.id != thread.id]
        thread.updated_at = time.time()
        threads.insert(0, thread)
        self.save_all(threads)
        return threads

    def delete(self, thread_id: str) -> list[ChatThread]:
        threads = [t for t in self.load_all() if t.id != thread_id]
        self.save_all(threads)
        return threads
