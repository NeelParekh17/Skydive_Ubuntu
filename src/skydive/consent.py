"""Explicit privacy disclosure and per-recipient consent before sending frames to cloud APIs."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .config import Config, config_dir


def consent_file() -> Path:
    return config_dir() / "consent.json"


def _load_consent(path: Path | None = None) -> dict[str, Any]:
    target = path or consent_file()
    if not target.is_file():
        return {"accepted": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("accepted"), dict):
            return data
    except Exception:
        pass
    return {"accepted": {}}


def _save_consent(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or consent_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")


def recipient_key(service: dict[str, str]) -> str:
    return f"{service.get('vendor', '')}@{service.get('url', '')}"


def unaccepted_services(config: Config, path: Path | None = None) -> list[dict[str, str]]:
    """Return hosted services in `config` the user has not yet accepted."""
    services = config.hosted_services()
    if not services:
        return []
    accepted = _load_consent(path).get("accepted", {})
    return [svc for svc in services if recipient_key(svc) not in accepted]


def record_consent(services: list[dict[str, str]], path: Path | None = None) -> None:
    data = _load_consent(path)
    accepted = data.setdefault("accepted", {})
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for svc in services:
        accepted[recipient_key(svc)] = {
            "vendor": svc.get("vendor", ""),
            "url": svc.get("url", ""),
            "accepted_at": now,
        }
    _save_consent(data, path)


def format_disclosure(services: list[dict[str, str]], *, private_app: str = "") -> str:
    scope = f"only windows of '{private_app}' (rest masked black)" if private_app else "your active display"
    lines = [
        "Privacy Notice — What leaves your Ubuntu computer:",
        f"  Screen scope: {scope} (password fields are never read).",
    ]
    for svc in services:
        lines.append(
            f"  • {svc['role']}: {svc['vendor']}:{svc['model']} ({svc['url']})\n"
            f"    Receives: {svc['sends']}"
        )
    lines.append("  Tip: Use an Ollama/LM Studio model (e.g. ollama:qwen2.5vl:7b) to keep everything 100% local.")
    return "\n".join(lines)
