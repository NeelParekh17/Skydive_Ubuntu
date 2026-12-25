"""Streaming line-command grammar, incremental parser, and 0-1000 coordinate scaling.

Every command sits on its own line and executes as soon as its newline arrives
during model streaming.

Supported commands:
    move X Y                              click X Y [left|right|middle] [xN]
    double X Y                            drag X1 Y1 X2 Y2
    scroll X Y DX DY                      type "text"
    press KEY[+KEY]                       hold KEY | release KEY
    hold mouse [left|right|middle]        release mouse
    wait MS                               inspect X Y W H
    copy X Y W H                          open "App | Folder | URL | mailto:..." | open W2
    close W2 | close "window name"
    press #N | click #N                   type #N "text"
    focus #N                              say "short spoken reply"
    answer "detailed written answer"      note "memory"
    task add "..." | task activate ID | task done ID
    done "summary"
    point X Y ["label"] | point #N ["label"]
    box X Y W H ["label"] | highlight X Y W H ["label"]
    circle X Y R ["label"]                arrow X1 Y1 X2 Y2 ["label"]
    step K X Y ["label"]                  label X Y "text"
    clear
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Union
from urllib.parse import unquote as url_unquote

from .types import ElementTable, UIElement
from .ubuntu.keys import MODIFIERS, normalize_key, parse_combo

PIXELS = "pixels"
NORM1000 = "norm1000"
COORDINATE_SPACES = (PIXELS, NORM1000)
GRID = 1000

DRAW_VERBS = frozenset({"box", "highlight", "circle", "arrow", "step", "label", "answer", "clear"})
ELEMENT_VERBS = frozenset({"el_press", "el_type", "el_focus", "el_right_click", "el_double", "el_select"})
SHOW_VERBS = frozenset({"point_at", "el_point"}) | DRAW_VERBS
GUIDE_VERBS = frozenset({"say", "done", "note", "task", "wait", "inspect"}) | SHOW_VERBS
MUTATING = (
    frozenset({"click", "double", "drag", "type", "press", "hold", "scroll", "open", "close", "copy", "run", "upload", "delegate"})
    | ELEMENT_VERBS
)
POINTER_VERBS = frozenset({"move", "click", "double", "drag", "scroll", "inspect"})
RECT_VERBS = frozenset({"inspect", "highlight", "box", "copy"})
COORD_VERBS = POINTER_VERBS | frozenset({"point_at", "box", "highlight", "circle", "arrow", "step", "label", "copy"})

VERBS = (
    frozenset(
        {
            "move",
            "click",
            "double",
            "drag",
            "scroll",
            "type",
            "press",
            "hold",
            "release",
            "wait",
            "inspect",
            "view",
            "say",
            "done",
            "task",
            "note",
            "point",
            "focus",
            "select",
            "open",
            "close",
            "copy",
            "run",
            "upload",
            "delegate",
        }
    )
    | DRAW_VERBS
)

VERB_ALIASES: dict[str, str] = {
    "doubleclick": "double",
    "double_click": "double",
    "dblclick": "double",
    "rightclick": "click",
    "right_click": "click",
    "mouse_move": "move",
    "hover": "move",
    "key": "press",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
    "rect": "box",
    "outline": "box",
}

MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_OPEN_CHARS = 240
MAX_RUN_CHARS = 20_000  # a script that fills in a document easily has 5,000
MAX_LABEL_CHARS = 160
MAX_ANSWER_CHARS = 4_000
MIN_COPY_PX = 8
MAX_STROKES_PER_TURN = 6
MAX_STROKE_POINTS = 40

_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_NUM = r"-?\d+(?:\.\d+)?"
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_ELEMENT = re.compile(r"^#(\d{1,6})\b(.*)$", re.S)


def quote(text: str) -> str:
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out: list[str] = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _unterminated_quote(text: str) -> bool:
    s = text.strip()
    if not s or s[0] not in "\"'":
        return False
    i = 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == s[0]:
            return False
        i += 1
    return True


def _clean(line: str) -> str:
    s = line.translate(_SMART).strip()
    s = _PREFIX.sub("", s, count=1)
    s = s.rstrip("`").strip()
    s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    return s


def _nums(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) < n:
        return None
    out: list[int] = []
    for t in tokens[:n]:
        if not re.fullmatch(_NUM, t):
            return None
        val = float(t)
        if not -(2**31) <= val <= 2**31 - 1:
            return None
        out.append(round(val))
    return out


def _extract_optional_label(tail: str) -> str:
    t = tail.strip()
    if t.startswith(":"):
        t = t[1:].strip()
    if not t:
        return ""
    if len(t) >= 2 and t[0] in "\"'" and t[-1] == t[0]:
        return " ".join(unquote(t).split())[:MAX_LABEL_CHARS]
    return ""


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    source: str | None = None

    @property
    def as_written(self) -> str:
        return self.source or self.raw

    def element(self) -> UIElement | None:
        el = self.args.get("element")
        return el if isinstance(el, UIElement) else None

    def describe(self) -> str:
        el = self.element()
        if el is not None:
            return f"{self.raw} ({el.describe()})"
        return self.raw


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Union[Command, Rejected]


# One X11 wheel click per this many scroll units (see UbuntuExecutor scroll)
NOTCH_UNIT = 45
MAX_NOTCH_VALUE = 40


def grid_to_px(value: int, size: int) -> int:
    v = max(0, min(GRID - 1, value))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_len_to_px(value: int, size: int) -> int:
    return max(1, round(max(0, min(GRID, value)) / GRID * size))


def format_command(cmd: Command) -> str:
    a = cmd.args
    v = cmd.verb
    if v in {"move", "double"}:
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"{v} {a['x']} {a['y']}{lbl}"
    if v == "click":
        tail = f" {a['button']}" + (f" x{a['count']}" if a.get("count", 1) > 1 else "")
        tail += f" {quote(a['label'])}" if a.get("label") else ""
        return f"click {a['x']} {a['y']}{tail}"
    if v == "drag":
        return f"drag {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    if v == "scroll":
        return f"scroll {a['x']} {a['y']} {a['dx']} {a['dy']}"
    if v in RECT_VERBS:
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"{v} {a['x']} {a['y']} {a['w']} {a['h']}{lbl}"
    if v == "point_at":
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"point {a['x']} {a['y']}{lbl}"
    if v == "circle":
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"circle {a['x']} {a['y']} {a['r']}{lbl}"
    if v == "arrow":
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"arrow {a['x1']} {a['y1']} {a['x2']} {a['y2']}{lbl}"
    if v == "step":
        lbl = f" {quote(a['label'])}" if a.get("label") else ""
        return f"step {a['k']} {a['x']} {a['y']}{lbl}"
    if v == "label":
        return f"label {a['x']} {a['y']} {quote(a['text'])}"
    return cmd.raw


def grid_to_frame(cmd: Command, width: int, height: int) -> Command:
    if cmd.verb not in COORD_VERBS:
        return cmd
    a = dict(cmd.args)
    for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
        if kx in a and ky in a:
            a[kx] = grid_to_px(a[kx], width)
            a[ky] = grid_to_px(a[ky], height)
    if cmd.verb in RECT_VERBS:
        a["w"] = grid_len_to_px(a["w"], width)
        a["h"] = grid_len_to_px(a["h"], height)
    if cmd.verb == "circle":
        a["r"] = grid_len_to_px(a["r"], round((width + height) / 2))
    out = Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.raw)
    out.raw = format_command(out)
    return out


def _parse_element_line(
    verb: str,
    verb_raw: str,
    verb_word: str,
    rest: str,
    raw: str,
    index: int,
    elements: ElementTable | None,
) -> Parsed | None:
    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    m = _ELEMENT.match(rest)
    if not m:
        return None if verb_word[0].isupper() else bad(f"{verb} needs #N (an element id)")
    el_id = int(m.group(1))
    tail = m.group(2).strip()

    if elements is None:
        return bad("no element table this turn; use coordinates")
    el = elements.get(el_id)
    if el is None:
        return bad(f"no element #{el_id} in the table")

    if verb == "point":
        lbl = _extract_optional_label(tail) or el.display_name[:MAX_LABEL_CHARS]
        line = f"point #{el_id}" + (f" {quote(lbl)}" if lbl else "")
        return Command("el_point", {"el": el_id, "element": el, "label": lbl}, line, index)

    if verb == "focus":
        if tail:
            return bad("focus #N takes no options")
        return Command("el_focus", {"el": el_id, "element": el}, f"focus #{el_id}", index)

    if verb == "double":
        if tail:
            return bad("double #N takes no options")
        if not el.enabled:
            return bad(f"element #{el_id} is disabled")
        return Command("el_double", {"el": el_id, "element": el}, f"double #{el_id}", index)

    if verb in {"press", "click"}:
        if not el.enabled:
            return bad(f"element #{el_id} is disabled")
        if verb_raw in {"rightclick", "right_click"} or tail.lower() == "right":
            return Command("el_right_click", {"el": el_id, "element": el}, f"click #{el_id} right", index)
        if tail:
            return bad("press #N takes no options (use 'click #N right' for right-click)")
        return Command("el_press", {"el": el_id, "element": el}, f"press #{el_id}", index)

    if verb == "select":
        if not el.enabled:
            return bad(f"element #{el_id} is disabled")
        if tail.startswith(":"):
            tail = tail[1:].strip()
        if not tail:
            if el.display_name:
                val = el.display_name
                return Command("el_select", {"el": el_id, "element": el, "value": val}, f"select #{el_id} {quote(val)}", index)
            return bad('select #N needs an option: select #N "Option"')
        if len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]:
            val = unquote(tail).strip()
        else:
            val = tail.strip()
        if not val:
            return bad('select #N needs an option: select #N "Option"')
        if len(val) > MAX_LABEL_CHARS:
            return bad(f"select value longer than {MAX_LABEL_CHARS} chars")
        return Command("el_select", {"el": el_id, "element": el, "value": val}, f"select #{el_id} {quote(val)}", index)

    if verb == "type":
        if not el.enabled:
            return bad(f"element #{el_id} is disabled")
        if tail.startswith(":"):
            tail = tail[1:].strip()
        if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
            return bad('type #N needs quoted text: type #N "text"')
        text = unquote(tail)
        if not text:
            return bad("type needs text")
        if len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        return Command("el_type", {"el": el_id, "element": el, "text": text}, f"type #{el_id} {quote(text)}", index)

    return bad(f"{verb} does not support #N")


def parse_line(
    line: str,
    *,
    width: int | None = None,
    height: int | None = None,
    index: int = 0,
    elements: ElementTable | None = None,
) -> Parsed | None:
    """Parse one line of model output. Returns None for blank lines and prose."""
    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
    if not m:
        return None
    verb_word = m.group(1)
    verb_raw = verb_word.lower()
    verb = VERB_ALIASES.get(verb_raw, verb_raw)
    rest = m.group(2).strip()
    if verb not in VERBS:
        return None
    raw = s

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    # Element references: focus #N, select #N "opt", press #N, click #N [right], double #N, type #N "text", point #N
    if verb in {"focus", "select"} or (verb in {"press", "click", "double", "type", "point"} and rest.startswith("#")):
        return _parse_element_line(verb, verb_raw, verb_word, rest, raw, index, elements)

    if verb == "clear":
        return Command("clear", {}, "clear", index)

    # Guide point X Y ["label"]
    if verb == "point":
        pm = re.match(rf"^({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not pm:
            return None if verb_word[0].isupper() else bad('point needs X Y ["label"] or #N')
        xy = _nums([pm.group(1), pm.group(2)], 2)
        if xy is None or not in_bounds(*xy):
            return bad("point coordinates out of bounds")
        lbl = _extract_optional_label(pm.group(3))
        return Command("point_at", {"x": xy[0], "y": xy[1], "label": lbl}, raw, index)

    # Guide box / highlight X Y W H ["label"]
    if verb in {"box", "highlight"}:
        bm = re.match(rf"^({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not bm:
            return bad(f"{verb} needs X Y W H")
        vals = _nums([bm.group(1), bm.group(2), bm.group(3), bm.group(4)], 4)
        if vals is None or vals[2] <= 0 or vals[3] <= 0 or not in_bounds(vals[0], vals[1]):
            return bad(f"{verb} rectangle invalid or out of bounds")
        lbl = _extract_optional_label(bm.group(5))
        return Command(verb, {"x": vals[0], "y": vals[1], "w": vals[2], "h": vals[3], "label": lbl}, raw, index)

    # Guide circle X Y R ["label"]
    if verb == "circle":
        cm = re.match(rf"^({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not cm:
            return bad("circle needs X Y R")
        vals = _nums([cm.group(1), cm.group(2), cm.group(3)], 3)
        if vals is None or vals[2] <= 0 or not in_bounds(vals[0], vals[1]):
            return bad("circle center/radius invalid")
        lbl = _extract_optional_label(cm.group(4))
        return Command("circle", {"x": vals[0], "y": vals[1], "r": vals[2], "label": lbl}, raw, index)

    # Guide arrow X1 Y1 X2 Y2 ["label"]
    if verb == "arrow":
        am = re.match(rf"^({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not am:
            return bad("arrow needs X1 Y1 X2 Y2")
        vals = _nums([am.group(1), am.group(2), am.group(3), am.group(4)], 4)
        if vals is None or not (in_bounds(vals[0], vals[1]) and in_bounds(vals[2], vals[3])):
            return bad("arrow points out of bounds")
        if vals[0] == vals[2] and vals[1] == vals[3]:
            return bad("arrow start and end cannot be identical")
        lbl = _extract_optional_label(am.group(5))
        return Command(
            "arrow", {"x1": vals[0], "y1": vals[1], "x2": vals[2], "y2": vals[3], "label": lbl}, raw, index
        )

    # Guide step K X Y ["label"]
    if verb == "step":
        sm = re.match(rf"^({_NUM})[\s,]+({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not sm:
            return bad("step needs K X Y")
        vals = _nums([sm.group(1), sm.group(2), sm.group(3)], 3)
        if vals is None or vals[0] < 1 or not in_bounds(vals[1], vals[2]):
            return bad("step arguments invalid")
        lbl = _extract_optional_label(sm.group(4))
        return Command("step", {"k": vals[0], "x": vals[1], "y": vals[2], "label": lbl}, raw, index)

    # Guide label X Y "text"
    if verb == "label":
        lm = re.match(rf"^({_NUM})[\s,]+({_NUM})\s+(.+)$", rest, re.S)
        if not lm:
            return bad('label needs X Y "text"')
        xy = _nums([lm.group(1), lm.group(2)], 2)
        if xy is None or not in_bounds(*xy):
            return bad("label coordinates out of bounds")
        txt = unquote(lm.group(3).strip())[:MAX_LABEL_CHARS]
        if not txt:
            return bad("label needs text")
        return Command("label", {"x": xy[0], "y": xy[1], "text": txt}, raw, index)

    # delegate "claude" "what to do" in "project folder"
    if verb == "delegate":
        if verb_word[0].isupper():
            return None  # prose
        m_del = re.fullmatch(r'("[^"]+")\s+("(?:[^"\\]|\\.)+")\s+in\s+("[^"]+")', rest, re.S)
        if not m_del:
            return bad('delegate needs: delegate "claude" "what to do" in "folder"')
        agent, prompt, folder = (unquote(g).strip() for g in m_del.groups())
        if agent.lower() not in {"claude", "codex", "agy"}:
            return bad("delegate works with claude, codex or agy")
        return Command("delegate", {"agent": agent.lower(), "text": prompt, "folder": folder}, raw, index)

    # run "shell command" | upload "folder" to "github repo"
    if verb in {"run", "upload"}:
        if verb_word[0].isupper():
            return None  # prose
        if verb == "upload":
            m_up = re.fullmatch(r"(\"[^\"]+\"|'[^']+')\s+to\s+(\"[^\"]+\"|'[^']+')", rest)
            if not m_up:
                return bad('upload needs "folder" to "repository"')
            return Command("upload", {"folder": unquote(m_up.group(1)), "repo": unquote(m_up.group(2))}, raw, index)
        if not (len(rest) > 2 and rest[0] in "\"'" and rest[-1] == rest[0]):
            return bad('run needs a quoted command: run "ls ~/Desktop"')
        text = unquote(rest).strip()
        if not text or len(text) > MAX_RUN_CHARS:
            return bad(f"run needs a command of 1-{MAX_RUN_CHARS} chars")
        return Command("run", {"text": text}, raw, index)

    # view "~/scan.pdf" page 2
    if verb == "view":
        m_view = re.fullmatch(r"(\"[^\"]+\"|'[^']+'|\S+)(?:\s+(?:page\s+)?(\d{1,4}))?", rest)
        if not m_view or m_view[2] == "0":
            return bad('view needs a picture or PDF: view "~/scan.pdf" page 2')
        return Command("view", {"text": unquote(m_view[1]), "page": int(m_view[2] or 1)}, raw, index)

    # close W2 | close "window name"
    if verb == "close":
        text = unquote(rest).strip()
        quoted = rest[:1] in {'"', "'"}
        if not quoted and not re.fullmatch(r"[Ww]\d{1,4}", text):
            return None if verb_word[0].isupper() else bad('close needs a window: close W2 or close "window name"')
        if not text or _unterminated_quote(rest) or len(text) > MAX_OPEN_CHARS:
            return bad('close needs a window: close W2 or close "window name"')
        return Command("close", {"text": text}, raw, index)

    # String verbs: type, say, done, note, open, answer
    if verb in {"type", "say", "done", "note", "open", "answer"}:
        same_tab = False
        if verb == "open" and (m_tab := re.fullmatch(r"([\"'].*\S)\s+same\s+tab", rest, re.I | re.S)):
            same_tab, rest = True, m_tab.group(1)
        quoted = len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]
        if not quoted and verb_word[0].isupper():
            return None  # Capitalized prose sentence, not a command
        if rest.startswith(":"):
            rest = rest[1:].strip()
        if _unterminated_quote(rest):
            return bad("unterminated quoted string")
        text = unquote(rest)
        if verb == "type":
            if not text:
                return bad("type needs text")
            if len(text) > MAX_TYPE_CHARS:
                return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        elif verb == "open":
            # Support optional browser suffix: open "https://www.youtube.com" in "Firefox"
            browser_target = ""
            m_in = re.match(r'^("[^"]+"|\'[^\']+\')\s+in\s+("[^"]+"|\'[^\']+\'|\S+)$', rest, re.I)
            if m_in:
                text = unquote(m_in.group(1))
                browser_target = unquote(m_in.group(2))
            if not text.strip() or len(text) > MAX_OPEN_CHARS:
                return bad(f"open needs an app, folder, or URL (1-{MAX_OPEN_CHARS} chars)")
            if text.strip().lower().startswith("file:///"):
                text = url_unquote(text.strip()[7:])  # the same as opening it by its path
            # Block dangerous URI schemes
            low_t = text.strip().lower()
            if ":" in low_t and not (
                low_t.startswith("https://")
                or low_t.startswith("http://")
                or low_t.startswith("mailto:")
            ):
                scheme = low_t.split(":", 1)[0]
                if re.fullmatch(r"[a-z][a-z0-9+.-]*", scheme):
                    return bad(f"disallowed URI scheme {scheme!r} in open")
            if same_tab and not low_t.startswith(("https://", "http://")):
                return bad("same tab only works with a URL")
            args: dict = {"text": text}
            if browser_target:
                args["browser"] = browser_target
            if same_tab:
                args["same_tab"] = True
            return Command("open", args, raw, index)
        elif verb == "answer":
            text = text[:MAX_ANSWER_CHARS]
        return Command(verb, {"text": text}, raw, index)

    # click / double may name their target: click X Y "Create repository"
    target_label = ""
    if verb in {"click", "double"} and (m_lbl := re.fullmatch(r"([^\"']*?)\s*(\"[^\"]*\"|'[^']*')", rest)):
        rest, target_label = m_lbl.group(1), _extract_optional_label(m_lbl.group(2))
    tokens = [t for t in re.split(r"[\s,]+", rest) if t]

    if verb in {"move", "double"}:
        xy = _nums(tokens, 2)
        if xy is None:
            return bad(f"{verb} needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        args = {"x": xy[0], "y": xy[1]}
        if target_label:
            args["label"] = target_label
        return Command(verb, args, raw, index)

    if verb == "click":
        xy = _nums(tokens, 2)
        if xy is None:
            return bad("click needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        button = "right" if verb_raw in {"rightclick", "right_click"} else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in {"left", "right", "middle"}:
                button = tl
            elif re.fullmatch(r"x[1-3]", tl):
                count = int(tl[1:])
            else:
                return bad(f"unknown click option {t!r}")
        args = {"x": xy[0], "y": xy[1], "button": button, "count": count}
        if target_label:
            args["label"] = target_label
        return Command("click", args, raw, index)

    if verb == "drag":
        v = _nums(tokens, 4)
        if v is None:
            return bad("drag needs X1 Y1 X2 Y2")
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("drag point outside screenshot")
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb == "scroll":
        v = _nums(tokens, 4)
        if v is None:
            return bad("scroll needs X Y DX DY")
        if not in_bounds(v[0], v[1]):
            return bad("scroll point outside screenshot")
        # Models think in wheel notches ("scroll down 5"); larger values are pixels
        dx, dy = (d * NOTCH_UNIT if abs(d) <= MAX_NOTCH_VALUE else d for d in (v[2], v[3]))
        return Command("scroll", {"x": v[0], "y": v[1], "dx": dx, "dy": dy}, raw, index)

    if verb == "inspect":
        v = _nums(tokens, 4)
        if v is None or v[2] <= 0 or v[3] <= 0:
            return bad("inspect needs X Y W H with positive W H")
        return Command("inspect", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "copy":
        v = _nums(tokens, 4)
        if v is None or v[2] < MIN_COPY_PX or v[3] < MIN_COPY_PX or not in_bounds(v[0], v[1]):
            return bad(f"copy needs valid X Y W H (min {MIN_COPY_PX}px)")
        return Command("copy", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "press":
        if not tokens:
            return bad("press needs KEY[+KEY]")
        combo = parse_combo(rest.replace(" ", "")) if "+" in rest else parse_combo(tokens[0])
        if combo is None:
            return bad(f"unknown key in {rest!r}")
        return Command("press", {"keys": combo}, raw, index)

    if verb in {"hold", "release"}:
        if not tokens:
            return bad(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in {"left", "right", "middle"}:
                return bad(f"unknown mouse button {tokens[1]!r}")
            return Command(verb, {"key": "mouse", "button": button, "modifier": False}, raw, index)
        if verb == "release" and tokens[0].lower() == "all":
            return Command("release", {"key": "all", "modifier": False}, raw, index)
        key = normalize_key(tokens[0])
        if key is None:
            return bad(f"unknown key {tokens[0]!r}")
        return Command(verb, {"key": key, "modifier": key in MODIFIERS}, raw, index)

    if verb == "wait":
        v = _nums(tokens, 1)
        if v is None or not (0 <= v[0] <= MAX_WAIT_MS):
            return bad(f"wait must be 0-{MAX_WAIT_MS} ms")
        # Nobody waits 2 ms: a model that writes `wait 2` means seconds
        return Command("wait", {"ms": v[0] * 1000 if 0 < v[0] <= 10 else v[0]}, raw, index)

    if verb == "task":
        sub, _, tail = rest.partition(" ")
        sub = sub.lower()
        if sub == "add":
            text = unquote(tail)
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip().strip('"')
            if not re.fullmatch(r"[0-9]{1,12}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return bad("task needs add|activate|done")

    return None


MAX_HELD_LINES = 400
_OPENS_TEXT = re.compile(r'\s*(?:run|type(?:\s+#\d+)?|answer|delegate\s+"\w+")\s+"')
_STARTS_COMMAND = re.compile(r'\s*([a-z]+)(?:\s+["#\dW]|\s*$)')


def _open_quote(text: str) -> bool:
    return len(re.findall(r'(?<!\\)(?:\\\\)*"', text)) % 2 == 1


@dataclass
class LineParser:
    """Feed streamed chunks; emit validated commands immediately on each newline."""

    width: int | None = None
    height: int | None = None
    space: str = PIXELS
    elements: ElementTable | None = None
    buffer: str = ""
    held: list[str] = field(default_factory=list)  # a quoted text that goes on over several lines
    count: int = 0
    in_fence: bool = False
    prose: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {self.space!r}")
        if self.space == NORM1000 and not (self.width and self.height):
            raise ValueError("norm1000 requires screenshot width and height")

    def feed(self, chunk: str) -> list[Parsed]:
        self.buffer += chunk
        out: list[Parsed] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._gather(line))
        return out

    def flush(self) -> list[Parsed]:
        line, self.buffer = self.buffer, ""
        out = self._gather(line) if line.strip() else []
        return out + self._give_up()

    def _gather(self, line: str) -> list[Parsed]:
        """Models often write a script in `run "..."` with real line breaks instead of \\n: read it as one command."""
        if not self.held:
            if not (_OPENS_TEXT.match(line) and _open_quote(line)):
                return self._line(line)
            self.held = [line]
            return []
        if (m := _STARTS_COMMAND.match(line)) and m[1] in VERBS and len(self.held) == 1:
            return self._give_up() + self._gather(line)  # the first line only lacked its closing quote
        self.held.append(line)
        text = "\n".join(self.held)
        if _open_quote(text) or not text.rstrip().endswith('"'):
            return self._give_up() if len(self.held) > MAX_HELD_LINES else []
        self.held = []
        tail = ""
        if m := re.match(r'(\s*delegate\s+"\w+"\s+)"(.*)"(\s+in\s+"[^"\n]*")\s*$', text, re.S):
            head, body, tail = m.groups()
        else:
            head, _, body = text.rstrip()[:-1].partition('"')
        body = body.replace('\\"', '"')
        if head.split()[0] != "run":  # in a script \\n belongs to the script; in text it is a line break
            body = body.replace("\\n", "\n")
        return self._line(head + quote(body) + tail)

    def _give_up(self) -> list[Parsed]:
        held, self.held = self.held, []
        return [p for line in held for p in self._line(line)]

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            if not rest or (re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in VERBS):
                return []
            line = rest
        if self.space == NORM1000:
            parsed = parse_line(line, width=GRID + 1, height=GRID + 1, index=self.count, elements=self.elements)
            if isinstance(parsed, Command):
                assert self.width is not None and self.height is not None
                parsed = grid_to_frame(parsed, self.width, self.height)
        else:
            parsed = parse_line(line, width=self.width, height=self.height, index=self.count, elements=self.elements)
        if parsed is None:
            if stripped:
                self.prose.append(stripped)
            return []
        self.count += 1
        return [parsed]


def parse_all(
    text: str,
    *,
    width: int | None = None,
    height: int | None = None,
    space: str = PIXELS,
    elements: ElementTable | None = None,
) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space, elements=elements)
    return p.feed(text) + p.flush()


def model_coordinate_space(model: str) -> str:
    """Detect whether a model natively outputs 0-1000 normalized coordinates."""
    m = model.lower()
    name = m.rsplit("/", 1)[-1]
    if "gemini" in m:
        return NORM1000
    if re.match(r"(?:qwen3-vl|qwen3\.5|holo-?3(?:\.\d+)?)(?:$|[:-])", name):
        return NORM1000
    return PIXELS
