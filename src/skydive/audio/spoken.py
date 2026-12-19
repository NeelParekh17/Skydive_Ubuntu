"""Turns the result of a task into the one short sentence Skydive says out loud ("" = stay quiet)."""

from __future__ import annotations

import re

from ..secrets import redact

QUICK_TASK_S = 5.0  # you saw it happen
MAX_CHARS = 90  # about one sentence
MAX_REASON_CHARS = 60

_PRIVATE = re.compile(r"\b(?:pass(?:word|code|phrase)s?|pin|otp|one[- ]time|2fa|cvv|tokens?|secrets?|api keys?|verification code)\b", re.I)
_URL = re.compile(r"\b(?:https?://)(?:www\.)?([^\s/?#:]+)\S*", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]*\w")
_LIST_ITEM = re.compile(r"(?:[-*•]|\d+[.)])\s")
_PATH = re.compile(r"(?<![\w/])(?:~|\.{1,2}|[\w.-]*[\d_-][\w.-]*)?(?:/[\w.-]+)+/?")


def _short_path(m: re.Match[str]) -> str:
    whole = m.group(0)
    name = whole.rstrip("/.").rsplit("/", 1)[-1]
    if re.fullmatch(r"\d+(?:/\d+)+[/.]?", whole):
        return whole  # a date or a fraction
    return name + ("." if whole.endswith(".") else "")


def speakable(text: str) -> str:
    """Plain words only: no markdown, links, long paths, addresses or keys."""
    s = redact(text)
    s = re.sub(r"```.*?(?:```|$)", " ", s, flags=re.S)
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = _URL.sub(r"\1", s)
    s = _EMAIL.sub("an email address", s)
    s = _PATH.sub(_short_path, s)
    s = re.sub(r"^\s*#+\s.*$", "", s, flags=re.M)  # a heading says nothing on its own
    s = re.sub(r"^\s*(?:[-*•]|\d+\.)\s+", "", s, flags=re.M)
    s = re.sub(r"(?<=[^\s.!?:,;])[ \t]*\n+", ". ", s)  # a line end is a pause
    s = re.sub(r"(?<=\w)[-_](?=\w)", " ", s)
    s = re.sub(r"[*`_#|<>{}\[\]\"“”]", "", s)
    return " ".join(s.split())


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if re.search(r"\w", s)]


def _clip(text: str, limit: int = MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    if (comma := max(cut.rfind(","), cut.rfind(";"), cut.rfind(":"))) > limit // 2:
        cut = cut[:comma]
    return cut.rstrip(" ,;:") + "."


def asks_user(text: str) -> bool:
    """True if this ends in a question to the user, and not in a list whose last item is one (a quoted message)."""
    last = text.strip().rsplit("\n", 1)[-1].strip()
    return last.endswith("?") and not _LIST_ITEM.match(last)


def spoken_result(
    ok: bool,
    summary: str,
    answer: str = "",
    *,
    said: str = "",
    seconds: float = 0.0,
    by_voice: bool = False,
    stop_reason: str = "",
) -> str:
    """`said` is the model's own spoken line; `stop_reason` is set when the user stopped or interrupted the task."""
    if stop_reason:
        if stop_reason.startswith("Paused"):  # often a bumped mouse, so worth saying
            return f"Paused, because you used the {'mouse' if 'mouse' in stop_reason else 'keyboard'}."
        return ""
    if summary.startswith("Cancelled"):
        return ""
    if not ok:
        text = speakable(re.sub(r"^\s*(?:FAILED|DENIED|Error)\s*:\s*", "", summary, flags=re.I))
        if _PRIVATE.search(text):
            return "Failed. See the screen."
        reason = _clip((_sentences(text) or [""])[0], MAX_REASON_CHARS)
        return f"Failed: {reason}" if reason else "Failed."

    full = answer.strip() or summary.strip()
    is_reply = bool(answer.strip() or said.strip()) or asks_user(full)
    if is_reply and not by_voice:
        return ""  # typed question: the answer is being read on screen
    if not is_reply and seconds < QUICK_TASK_S:
        return ""
    if _PRIVATE.search(f"{said} {full}"):
        return "Done. See the screen."
    sentences = _sentences(speakable(full))
    if asks_user(full) and sentences:
        return _clip(sentences[-1])
    if said.strip():
        return _clip((_sentences(speakable(said)) or [""])[0])
    if not answer.strip() or not sentences:
        return "Done."  # a finished action: the summary is on screen
    return _clip(sentences[0])
