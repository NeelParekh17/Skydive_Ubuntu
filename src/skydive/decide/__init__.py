"""Decision model registry: 'local' or 'structured:<vendor:model>' or '<vendor:model>'."""

from __future__ import annotations

from ..config import Config, split_spec
from ..providers import get_provider
from .base import Decider, Decision
from .local import LocalDecider
from .structured import StructuredDecider


def get_decider(spec: str | None, config: Config | None = None) -> Decider:
    s = (spec or "local").strip()
    if not s or s.lower() in ("local", "fake", "heuristic"):
        return LocalDecider()
    vendor, rest = split_spec(s)
    if vendor == "structured":
        provider = get_provider(rest, config)
        return StructuredDecider(provider)
    provider = get_provider(s, config)
    return StructuredDecider(provider)


__all__ = ["Decider", "Decision", "LocalDecider", "StructuredDecider", "get_decider"]
