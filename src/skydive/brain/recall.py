"""What the model is told about the steps it has already taken.

A model sees nothing of earlier turns except what is written here. Whatever is missing it reads again, and on a long task
that never ends: it forgets the first file while it reads the fifth. So recent results are kept whole, older ones are
shortened, and nothing is dropped without a word.
"""

from __future__ import annotations

import re

RECENT_CHARS = 32_000  # results that are shown whole, counted back from the latest one
OLD_CHARS = 10_000  # all older steps together, one short line each
OLD_COMMAND, OLD_RESULT = 150, 170
REPEAT_CHARS = 400  # a longer result is shown only once
NOTE_CHARS = 700
NOTES_CHARS = 14_000

_TURN = re.compile(r"Turn (\d+): ")
_RESULT = re.compile(r" -> (OK|ERR): ")


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 2].rstrip() + " …"


def _split(entry: str) -> tuple[str, str, str]:
    """('Turn 3: run "ls"', 'OK', output), or (entry, '', '') for a remark."""
    m = _RESULT.search(entry)
    return (entry[: m.start()], m[1], entry[m.end() :]) if m else (entry, "", "")


def _shorten(entry: str) -> str:
    did, status, result = _split(entry)
    if not status:
        return _one_line(did, OLD_COMMAND + OLD_RESULT)
    return f"{_one_line(did, OLD_COMMAND)} -> {status}: {_one_line(result, OLD_RESULT)}"


def recall_steps(history: list[str]) -> list[str]:
    """The history of a task, oldest first, cut to what a model can use."""
    turns = [m[1] for h in history if (m := _TURN.match(h))]
    latest = f"Turn {turns[-1]}: " if turns else "Turn "
    whole: list[str] = []
    old: list[str] = []
    seen: set[str] = set()
    room, old_room, left_out = RECENT_CHARS, OLD_CHARS, 0
    for entry in reversed(history):
        did, status, _ = _split(entry)
        if status and len(entry) > REPEAT_CHARS:
            key = _TURN.sub("", entry, count=1)
            if key in seen:  # it was read again later: shown only there
                entry = f"{_one_line(did, OLD_COMMAND)} -> {status}: (the same result came again later, see below)"
            seen.add(key)
        if not old and not left_out and (entry.startswith(latest) or len(entry) <= room):
            room -= len(entry)
            whole.append(entry)
            continue
        line = _shorten(entry)
        if left_out or len(line) > old_room:
            left_out += 1
            continue
        old_room -= len(line)
        old.append(line)
    out = [f"({left_out} earlier steps are not listed)"] if left_out else []
    if old:
        out += ["(older steps, shortened:)", *reversed(old), "(latest steps, whole:)"]
    return out + whole[::-1]


def recall_notes(notes: list[str]) -> list[str]:
    """The notes of a task, oldest first. The newest win if there are too many."""
    kept: list[str] = []
    room = NOTES_CHARS
    for n in reversed(list(dict.fromkeys(notes))):
        line = _one_line(n, NOTE_CHARS)
        if not line:
            continue
        if room < len(line):
            break
        room -= len(line)
        kept.append(line)
    return kept[::-1]
