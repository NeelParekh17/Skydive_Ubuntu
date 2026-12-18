"""Which of Skydive's own steps can be taken back, and how."""

from __future__ import annotations

import re

from ..commands import Command

UNDO_REQUEST = re.compile(
    r"^\W*(?:please\s+)?(?:undo|take\s+back|revert)\s+(?:that|it|this|(?:(?:the|your)\s+)?last\s+(?:step|action|thing|one))\W*$",
    re.I,
)

_KEYS = {
    frozenset({"control", "w"}): "press ctrl+shift+t",
    frozenset({"control", "t"}): "press ctrl+w",
    frozenset({"control", "z"}): "press ctrl+shift+z",
    frozenset({"alt", "left"}): "press alt+right",
    frozenset({"alt", "right"}): "press alt+left",
}


def undo_line(cmd: Command) -> str:
    """The command that takes `cmd` back, or "" if there is none (a sent message cannot be unsent)."""
    if cmd.verb in {"type", "el_type", "drag"}:
        return "press ctrl+z"
    if cmd.verb == "press":
        return _KEYS.get(frozenset(cmd.args["keys"]), "")
    if cmd.verb == "scroll":
        a = cmd.args
        return f"scroll {a['x']} {a['y']} {-a['dx']} {-a['dy']}"
    return ""
