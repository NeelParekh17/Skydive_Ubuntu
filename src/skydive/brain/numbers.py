"""Numbered targets: "show numbers", then "click 12". Works offline, without any model."""

from __future__ import annotations

import re

from ..commands import quote

_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty"
).split()
_NUMBER = r"#?(\d{1,3}|" + "|".join(_WORDS[1:]) + r")"
_LEAD = r"^\W*(?:please\s+)?"
_SHOW = re.compile(_LEAD + r"(?:show|display|draw)(?:\s+me)?(?:\s+the)?\s+numbers\W*$", re.I)
_HIDE = re.compile(_LEAD + r"(?:hide|clear|remove)(?:\s+the)?\s+numbers\W*$", re.I)
_ACT = re.compile(
    _LEAD
    + r"(?:(double|right)[\s-]*)?(click|press|tap|select|choose|focus)(?:\s+on)?(?:\s+the)?(?:\s+(?:number|item|button))?\s+"
    + _NUMBER
    + r"\W*$",
    re.I,
)
_TYPE = re.compile(
    _LEAD + r"type\s+(.+?)\s+(?:in|into|in\s+to)(?:\s+the)?(?:\s+(?:number|field|box))?\s+" + _NUMBER + r"\W*$", re.I
)


def _value(word: str) -> int:
    return int(word) if word.isdigit() else _WORDS.index(word.lower())


def parse_numbers(text: str) -> tuple[str, str] | None:
    """('show' | 'hide', '') or ('act', command line), or None when the request is about something else."""
    if _SHOW.match(text):
        return "show", ""
    if _HIDE.match(text):
        return "hide", ""
    if m := _ACT.match(text):
        kind, verb, n = (m[1] or "").lower(), m[2].lower(), _value(m[3])
        if kind == "double":
            return "act", f"double #{n}"
        if kind == "right":
            return "act", f"click #{n} right"
        return "act", f"focus #{n}" if verb == "focus" else f"press #{n}"
    if m := _TYPE.match(text):
        return "act", f"type #{_value(m[2])} {quote(m[1].strip().strip(chr(34)))}"
    return None
