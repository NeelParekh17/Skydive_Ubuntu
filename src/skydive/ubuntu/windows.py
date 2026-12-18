"""Name, find and close windows.

Every window gets a short id (W1, W2, ...) that stays the same while Skydive runs. The model is shown
the ids, so it never has to pick a window by a title that may look like another one. Spoken names go
through `find_windows`, which returns every equally good match: callers decide whether a tie is
harmless (switching to some terminal) or not (closing one).
"""

from __future__ import annotations

import re
import time

from ..secrets import redact
from . import apps, shell_ext
from .apps import ALIASES, RunningWindow
from .env import is_wayland
from .shell import is_terminal

MAX_TITLE = 90

_SHELL_PROMPT = re.compile(r"^\S+@[^\s:]+:\s*")  # "user@my-computer: ~/Desktop"
_CLAUDE_TITLE = re.compile(r"\s*[\u2733\u25d0-\u25d3\u2800-\u28ff]")  # status symbol Claude Code puts first
_KEY_LIKE = re.compile(r"\b(?=\w*\d)(?=\w*[A-Za-z])\w{28,}\b")
_ID = re.compile(r"w(\d{1,4})", re.I)
_FILLER = frozenset({"the", "my", "a", "an", "this", "that", "window", "app", "application"})

# Match strength
EXACT, APP, KIND_NAMED = 100, 90, 50

_ids: dict[tuple[int, int], int] = {}


def user_windows() -> list[RunningWindow]:
    """Windows the user works with, topmost first (not Skydive itself, not the desktop icons)."""
    return [
        w
        for w in apps.list_running_windows()
        if not apps.is_skydive_window(w) and not w.wm_class.lower().startswith("gjs")
    ]


def window_id(win: RunningWindow) -> str:
    return f"W{_ids.setdefault((win.xid, win.pid), len(_ids) + 1)}"


def is_claude_session(win: RunningWindow) -> bool:
    return is_terminal(win.app_name) and bool(_CLAUDE_TITLE.match(win.title))


def short_title(title: str) -> str:
    """Title fit to show: no user@computer prefix, no keys, and cut in the middle (paths differ at the end)."""
    text = _KEY_LIKE.sub("[hidden]", redact(_SHELL_PROMPT.sub("", title) or title))
    if len(text) > MAX_TITLE:
        text = f"{text[: MAX_TITLE // 3]}…{text[-(MAX_TITLE - MAX_TITLE // 3 - 1) :]}"
    return text


def describe_window(win: RunningWindow) -> str:
    return f'{window_id(win)} {win.app_name} "{short_title(win.title)}"'


def list_for_model(*, all_titles: bool = True) -> list[str]:
    """One line per window. A title is included only where it is needed to tell windows apart."""
    wins = user_windows()
    count: dict[str, int] = {}
    for w in wins:
        count[w.app_name] = count.get(w.app_name, 0) + 1
    lines = []
    for i, w in enumerate(wins):
        line = f"{window_id(w)} {w.app_name}"
        if w.title and (is_terminal(w.app_name) or (all_titles and count[w.app_name] > 1)):
            line = describe_window(w)
        if is_claude_session(w):
            line += " (probably Claude Code)"
        lines.append(line + (" (front)" if i == 0 else ""))
    return lines


def words(text: str) -> list[str]:
    """Lower-case words without plural s, because dictation often drops or adds it."""
    found = re.findall(r"[^\W_]+", text.lower())
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found]


def _app_words(win: RunningWindow) -> set[str]:
    own = set(words(f"{win.app_name} {win.wm_class}"))
    for friendly, target in ALIASES.items():
        if set(words(target)) <= own:
            own.update(words(friendly))
    if is_terminal(win.app_name):
        own.add("terminal")
    if is_claude_session(win):
        own.add("claude")
    return own


def is_app(win: RunningWindow, name: str) -> bool:
    return set(words(name)) <= _app_words(win)


def _strength(win: RunningWindow, query: str) -> int:
    norm_query, norm_title = " ".join(words(query)), " ".join(words(win.title))
    if norm_query and norm_query == norm_title:
        return EXACT
    want = [w for w in words(query) if w not in _FILLER]
    if not want:
        return 0
    app, title = _app_words(win), words(_SHELL_PROMPT.sub("", win.title))
    if "claude" in app and "claude" in want:
        app.add("code")
    rest = [w for w in want if w not in app]
    if not rest:
        return APP
    bonus = KIND_NAMED if len(rest) < len(want) else 0  # "REA terminal" says which kind of window
    if rest == title:
        return bonus + 4
    if title[-len(rest) :] == rest:
        return bonus + 3
    if set(rest) <= set(title):
        return bonus + 2
    if len(norm_query) >= 8 and norm_title.startswith(norm_query):
        return 1
    return 0


def find_windows(query: str) -> tuple[list[RunningWindow], int]:
    """All best matches for an id or a loosely spoken name (topmost first), and how strong the match is."""
    wins = user_windows()
    if _ID.fullmatch(query.strip()):
        return [w for w in wins if window_id(w).lower() == query.strip().lower()], EXACT
    scored = [(w, _strength(w, query)) for w in wins]
    best = max((s for _, s in scored), default=0)
    return ([w for w, s in scored if s == best], best) if best else ([], 0)


def is_window_id(text: str) -> bool:
    return bool(_ID.fullmatch(text.strip()))


def ambiguous(query: str, wins: list[RunningWindow]) -> str:
    return f"several windows match '{query}', use the id: " + "; ".join(describe_window(w) for w in wins[:8])


def find_one(query: str) -> RunningWindow | str:
    """The only window meant by `query`, or why there isn't exactly one."""
    wins, _ = find_windows(query)
    if len(wins) == 1:
        return wins[0]
    if wins:
        return ambiguous(query, wins)
    return f"no open window matches '{query}'. Open windows: " + ("; ".join(list_for_model()[:12]) or "none")


def _ask_to_close(xid: int) -> None:
    """What clicking the X button does; the app may still ask to save. Needs no focus."""
    if is_wayland():
        if not shell_ext.close(xid):
            raise RuntimeError("the window is gone")
        return
    from Xlib import X, display as xdisplay
    from Xlib.protocol import event

    d = xdisplay.Display()
    try:
        root = d.screen().root
        msg = event.ClientMessage(
            window=d.create_resource_object("window", xid),
            client_type=d.intern_atom("_NET_CLOSE_WINDOW"),
            data=(32, [X.CurrentTime, 2, 0, 0, 0]),
        )
        root.send_event(msg, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.sync()
    finally:
        d.close()


def close_window(win: RunningWindow, *, timeout_s: float = 3.0) -> tuple[bool, str]:
    """Close exactly this window and check that it is gone."""
    label = describe_window(win)
    try:
        _ask_to_close(win.xid)
    except Exception as exc:
        return False, f"could not close {label}: {exc}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        wins = apps.list_running_windows()
        if (wins or is_wayland()) and all(w.xid != win.xid for w in wins):
            return True, f"closed {label}"
        time.sleep(0.1)
    apps.focus_window_x11(win.xid)
    return False, f"{label} is still open; it may be asking to save or confirm. Look at it and answer its question"
