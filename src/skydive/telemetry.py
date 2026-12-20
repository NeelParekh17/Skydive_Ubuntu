"""Six-clock latency telemetry logged to local JSONL and replayable via `tuxdive replay`."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import runs_dir
from .secrets import redact


@dataclass
class ActionTiming:
    """Six clocks per action: observation, transport, inference, dispatch, app response, feedback."""

    turn: int = 1
    command: str = ""
    verdict: str = "allow"
    status: str = "ok"
    observation_ms: float = 0.0
    transport_ms: float = 0.0
    inference_ms: float = 0.0
    dispatch_ms: float = 0.0
    app_response_ms: float = 0.0
    feedback_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)

    @property
    def total_ms(self) -> float:
        return (
            self.observation_ms
            + self.transport_ms
            + self.inference_ms
            + self.dispatch_ms
            + self.app_response_ms
            + self.feedback_ms
        )


class Telemetry:
    """Append-only JSONL run recorder with secret redaction."""

    def __init__(self, run_id: str | None = None, directory: Path | None = None, *, record_frames: bool = False):
        self.run_id = run_id or f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"  # two runs may start in one second
        self.directory = directory or runs_dir()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / f"run-{self.run_id}.jsonl"
        self.frames_dir = self.directory / f"run-{self.run_id}-frames"
        self.record_frames = record_frames
        self.records: list[dict[str, Any]] = []

    def save_frame(self, turn: int, jpeg: bytes, *, tag: str = "") -> str:
        """Save a local JPEG frame for GUI replay when `record_frames` is enabled. Returns relative path."""
        if not self.record_frames or not jpeg:
            return ""
        try:
            self.frames_dir.mkdir(parents=True, exist_ok=True)
            self.frames_dir.chmod(0o700)
            suffix = f"-{tag}" if tag else ""
            out = self.frames_dir / f"turn-{turn:02d}{suffix}.jpg"
            out.write_bytes(jpeg)
            out.chmod(0o600)
            return str(out.relative_to(self.directory))
        except OSError:
            return ""

    def record(self, kind: str, **fields: Any) -> None:
        entry = {"ts": time.time(), "kind": kind}
        for k, v in fields.items():
            entry[k] = redact(v) if isinstance(v, str) else v
        self.records.append(entry)
        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def record_action(self, timing: ActionTiming) -> None:
        data = asdict(timing)
        data["command"] = redact(data["command"])
        data["total_ms"] = round(timing.total_ms, 1)
        self.record("action", **data)


def load_run(path: Path) -> list[dict[str, Any]]:
    target = path
    if target.is_dir():
        files = sorted(target.glob("run-*.jsonl"))
        if not files:
            return []
        target = files[-1]
    if not target.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def list_runs(directory: Path | None = None, limit: int = 40) -> list[Path]:
    """Return recent saved run JSONL files, newest first."""
    base = directory or runs_dir()
    if not base.is_dir():
        return []
    return sorted(base.glob("run-*.jsonl"), reverse=True)[:limit]


def export_scrubbed_run(run_path: Path, dest: Path) -> Path:
    """Export a run's records with secrets scrubbed and without raw screenshot bytes."""
    records = load_run(run_path)
    cleaned: list[dict[str, Any]] = []
    for rec in records:
        item = {}
        for k, v in rec.items():
            if k == "frame_file":
                continue
            item[k] = redact(v) if isinstance(v, str) else v
        cleaned.append(item)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps({"run": run_path.name, "records": cleaned}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return dest


def format_replay_table(records: list[dict[str, Any]]) -> str:
    actions = [r for r in records if r.get("kind") == "action"]
    if not actions:
        return "No action timing records found."
    header = (
        f"{'Turn':>4}  {'Obs':>6}  {'Net':>6}  {'LLM':>6}  {'Exec':>6}  {'App':>6}  "
        f"{'Total':>7}  {'Verdict':<8}  Command"
    )
    sep = "-" * len(header)
    lines = [header, sep]
    for a in actions:
        lines.append(
            f"{int(a.get('turn', 0)):>4}  "
            f"{float(a.get('observation_ms', 0)):>5.0f}m  "
            f"{float(a.get('transport_ms', 0)):>5.0f}m  "
            f"{float(a.get('inference_ms', 0)):>5.0f}m  "
            f"{float(a.get('dispatch_ms', 0)):>5.0f}m  "
            f"{float(a.get('app_response_ms', 0)):>5.0f}m  "
            f"{float(a.get('total_ms', 0)):>6.0f}m  "
            f"{str(a.get('verdict', '')):<8}  "
            f"{str(a.get('command', ''))[:50]}"
        )
    return "\n".join(lines)
