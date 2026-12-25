"""Sub-5ms Ubuntu-native instant commands matched before calling any LLM.

Examples:
    scroll down / scroll up 5 / page down / half a page down
    again / a little more          (repeats last scroll within 15s)
    next tab / previous tab        (ctrl+tab / ctrl+shift+tab)
    zoom in / zoom out             (ctrl+= / ctrl+-)
    find / go back / go forward / reload / new tab   (in browsers)
    undo                           (ctrl+z)
    press ctrl+t / press return
    click / double click / right click
    type hello / type "see you at 5"
    open Firefox / open Downloads / open github.com / open mailto:...
"""

from __future__ import annotations

import re
import time
from urllib.parse import quote_plus
from dataclasses import dataclass, replace

from .commands import MAX_OPEN_CHARS, MAX_TYPE_CHARS, quote
from .ubuntu.keys import parse_combo

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
PAGE_FRACTION = 0.85

_POLITE = re.compile(
    r"^(?:(?:please|hey|hi|hello|ok|okay|tuxdive|skydive|now|just|can\s+you|could\s+you|would\s+you)(?:[,.!]\s*|\s+))+",
    re.I,
)
_GO_TO = r"(?:open(?:\s+up)?|go\s+to|navigate\s+to|visit|launch|load)"
# "open Firefox and (then) (in Firefox) open YouTube (in Firefox)"
_BROWSER_THEN_SITE = re.compile(
    rf"(?:open(?:\s+up)?|launch|start)\s+(?P<b1>.+?)(?:\s*,\s*|\s+)(?:and\s+then|and|then)[,\s]+"
    rf"(?:(?:in|on)\s+(?P<b2>.+?)[,\s]+|there[,\s]+)?{_GO_TO}\s+(?P<site>\S+(?:\s+\S+)?)"
    rf"(?:\s+(?:in|on)\s+(?P<b3>.+?)|\s+there)?",
    re.I,
)
# "in Firefox, open YouTube"
_IN_BROWSER_SITE = re.compile(rf"(?:in|on|using)\s+(?P<b1>.+?)[,\s]+{_GO_TO}\s+(?P<site>\S+(?:\s+\S+)?)", re.I)
# "go to YouTube (in Firefox)"
_GO_TO_SITE = re.compile(r"(?:go\s+to|navigate\s+to|visit|launch|start|open\s+up)\s+(?P<rest>.+)", re.I)
_PLEASE_SUFFIX = re.compile(r",?\s+please[.!?]*$", re.I)
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]",
    re.I,
)
# Things inside an app ("open the chat of Anna", "open the first video"), not apps or folders
_INSIDE_APP = re.compile(
    r"^(?:chats?|conversation|messages?|threads?|posts?|links?|videos?|e?mails?|profile|page|comments?)\s+of\b"
    r"|^(?:first|second|third|last|latest|newest|next|previous|same|other)\b"
    r"|(?<!google)\s(?:chat|conversation|thread|post|link|comment|result|notification)$",
    re.I,
)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|"
    r"\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_BARE_KEY = re.compile(r"(?:(?:press|hit)\s+)?(?:the\s+)?(enter|return|backspace|escape)(?:\s+(?:key|it))?", re.I)
# In "type ...": says where to type or spells a symbol, so it is not all text to be typed
_NOT_LITERAL = re.compile(
    r"\bslash\b|\b(?:over|inside|here|there)$|"
    r"\b(?:this|that|the)\s+(?:\w+\s+){0,2}(?:chat|terminal|box|field|window|page|tab|prompt)$",
    re.I,
)
_PAGE_EDGE = re.compile(
    r"^(?:(?:go|scroll|jump)\s+)(?:back\s+)?(?:up\s+|down\s+)?to\s+(?:the\s+)?(?:very\s+)?(top|bottom|end)"
    r"(?:\s+of\s+(?:the|this)\s+page)?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_FULL_SCREEN = re.compile(
    r"^(?:(?P<leave>exit|leave|close|end|get\s+out\s+of|go\s+out\s+of)\s+(?:the\s+)?full[\s-]?screen(?:\s+mode)?"
    r"|(?:(?:put|make|show|open|view|turn)\s+(?:it|this|that|(?:this|the)\s+(?P<what>window|browser|page|pdf|document|file|terminal))\s+"
    r"(?:(?:in|on|to|into)\s+)?|go\s+(?:to\s+)?|enter\s+)?(?:a\s+|the\s+)?full[\s-]?screen(?:\s+mode)?)$",
    re.I,
)
# Here F11 is full screen. In a browser "it" may be the video on the page, so there the window must be named
_F11_APPS = re.compile(r"document viewer|evince|papers|image viewer|\beog\b|loupe|terminal|text editor|gedit", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$", re.I)
_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)|"
    r"((?:a\s+)?(?:little|tiny|bit)(?:\s+bit)?\s+more))$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}

_SHORTCUT_PATTERNS = {
    "find": r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?",
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page",
    "forward": r"go\s+forward",
    "reload": r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?",
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab",
    "undo": r"undo(?:\s+(?:that|it|this))?",
}
_SHORTCUT_RX = re.compile(
    "^(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _SHORTCUT_PATTERNS.items()) + ")$", re.I
)
BROWSER_ONLY = frozenset({"find", "back", "forward", "reload", "new_tab"})

_BROWSER_NAMES = frozenset(
    {
        "firefox",
        "chrome",
        "google-chrome",
        "google chrome",
        "chromium",
        "chromium-browser",
        "brave",
        "brave-browser",
        "vivaldi",
        "opera",
        "microsoft-edge",
        "edge",
        "zen",
        "epiphany",
        "gnome web",
        "librewolf",
        "waterfox",
        "tor browser",
    }
)

_COMMON_TLDS = frozenset(
    {
        "com",
        "org",
        "net",
        "io",
        "dev",
        "ai",
        "co",
        "edu",
        "gov",
        "app",
        "xyz",
        "me",
        "uk",
        "de",
        "fr",
        "in",
        "jp",
        "ca",
        "au",
        "eu",
        "gg",
        "tv",
        "info",
        "ubuntu",
    }
)


def is_browser(app_name: str | None) -> bool:
    if not app_name:
        return False
    low = app_name.strip().lower()
    if low in _BROWSER_NAMES:
        return True
    return any(b in low for b in ("firefox", "chrome", "chromium", "brave", "vivaldi", "edge"))


_COMMON_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "you tube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "linkedin": "https://www.linkedin.com",
    "whatsapp": "https://web.whatsapp.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "claude": "https://claude.ai",
    "spotify": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
    "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
}


def normalize_link(raw: str) -> str | None:
    s = raw.strip()
    if not s or len(s) > MAX_OPEN_CHARS:
        return None
    low = s.lower().rstrip(" .!")
    if low in _COMMON_SITES:
        return _COMMON_SITES[low]
    if low.startswith(("https://", "http://", "mailto:")):
        return s if not re.search(r"\s", s) else None
    # Bare domain like github.com or docs.ubuntu.com/something
    candidate = s.rstrip(".")
    host = candidate.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "." in host and " " not in candidate and ":" not in host:
        parts = host.lower().split(".")
        if len(parts) >= 2 and parts[-1] in _COMMON_TLDS and all(re.fullmatch(r"[a-z0-9-]+", p) for p in parts):
            return f"https://{candidate}"
    return None


_SEARCH_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query=",
    "you tube": "https://www.youtube.com/results?search_query=",
    "google": "https://www.google.com/search?q=",
    "github": "https://github.com/search?q=",
    "reddit": "https://www.reddit.com/search/?q=",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
}
_SITE = "(?:" + "|".join(_SEARCH_URLS) + ")"
_BROWSER = "(?:" + "|".join(sorted(map(re.escape, _BROWSER_NAMES), key=len, reverse=True)) + ")"
_SEARCH_VERB = r"(?:search|look\s+up|find)"
_SEARCH_PATTERNS = (
    # "open YouTube (in Firefox) and search (for) X"
    re.compile(
        rf"(?:open(?:\s+up)?|go\s+to)\s+(?P<site>{_SITE})(?:\s+(?:in|on)\s+(?P<browser>{_BROWSER}))?"
        rf"\s*,?\s+(?:and\s+then|and|then)\s+{_SEARCH_VERB}\s+(?:for\s+)?(?P<q>.+?)(?:\s+(?:in|on)\s+it|\s+there)?",
        re.I,
    ),
    # "search YouTube for X", "search on YouTube for X"
    re.compile(rf"{_SEARCH_VERB}\s+(?:(?:on|in)\s+)?(?P<site>{_SITE})\s+for\s+(?P<q>.+)", re.I),
    # "search (for) X on YouTube"
    re.compile(rf"{_SEARCH_VERB}\s+(?:for\s+)?(?P<q>.+?)\s+(?:on|in)\s+(?P<site>{_SITE})", re.I),
)
_IN_BROWSER_SUFFIX = re.compile(rf"\s+(?:in|on|using)\s+(?P<browser>{_BROWSER})(?:\s+browser)?$", re.I)
_SAME_TAB_SUFFIX = re.compile(r",?\s+(?:in|on|using)\s+(?:the\s+|this\s+)?(?:same|current|this)\s+tab$", re.I)
# Anything that sounds like more than one step is for the planner
_MULTI_STEP = re.compile(r"\b(?:and|then|after|also|but|don't|open|play|click)\b|[,;:]", re.I)


def _match_search(req: str) -> Intent | None:
    s = req.rstrip(" .!")
    browser = ""
    if m_b := _IN_BROWSER_SUFFIX.search(s):
        browser, s = m_b["browser"], s[: m_b.start()]
    for rx in _SEARCH_PATTERNS:
        if m := rx.fullmatch(s):
            query = _unquote_simple(m["q"]) or m["q"]
            query = re.sub(r"^(?:me\s+)?some\s+", "", query.strip(), flags=re.I)
            if not query or _MULTI_STEP.search(query):
                return None
            url = _SEARCH_URLS[m["site"].lower()] + quote_plus(query)
            return Intent("open", text=url, browser=browser or m.groupdict().get("browser") or "")
    return None


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""
    browser: str = ""
    same_tab: bool = False
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0
    pages: float = 0.0


FILE_KINDS = {
    "pdf": "pdf",
    "image": "png jpg jpeg webp gif bmp tiff svg",
    "video": "mp4 mkv webm mov avi",
    "document": "pdf doc docx odt rtf txt md",
    "spreadsheet": "xls xlsx ods csv tsv",
    "presentation": "ppt pptx odp",
}
FILE_KINDS["file"] = " ".join(FILE_KINDS.values())
_KIND_NAMES = {"picture": "image", "photo": "image", "screenshot": "image", "doc": "document", "sheet": "spreadsheet", "slides": "presentation"}
_LAST_FILE = re.compile(
    r"(?:(?:hey|ok|okay|okie|now|so|then|and|just|please|(?:can|could)\s+you)[\s,]+)*"
    r"(?P<verb>open|show(?:\s+me)?|view|display|put)\s+(?:up\s+)?"
    r"(?:(?P<it>it)|(?P<ref>this|that|the|my)(?P<adj>(?:\s+(?:particular|same|last|latest|newest|new|recent))*)\s+"
    rf"(?P<kind>{'|'.join([*FILE_KINDS, *_KIND_NAMES])})(?:\s+file)?)"
    r"(?P<made>\s+(?:(?:that|which)\s+)?(?:you|we|i)\s+(?:have\s+)?(?:just\s+)?(?:created|made|generated|saved|wrote)(?:\s+(?:just\s+now|now|last|earlier|for\s+me))?)?"
    r"(?:\s+again)?(?P<full>(?:\s+(?:in|on|to|into))?(?:\s+(?:a|the))?\s+full[\s-]?screen(?:\s+mode)?)?(?:\s+(?:now|please))*",
    re.I,
)


@dataclass(frozen=True)
class LastFile:
    kind: str  # a key of FILE_KINDS
    full: bool  # in full screen
    ref: str  # it: the last request must be about it | this: may be something on the screen | that | the: must be the only one


def match_last_file(text: str) -> LastFile | None:
    """ "Open that PDF in full screen": a file of an earlier request, named only by its kind. Any other word that says
    which file is meant is left to the model."""
    m = _LAST_FILE.fullmatch(" ".join(text.split()).rstrip(" .!?"))
    if m is None or (m["verb"].lower() == "put" and not m["full"]):
        return None
    if m["it"]:
        return LastFile("file", bool(m["full"]), "it")
    kind = m["kind"].lower()
    ref = m["ref"].lower()
    if m["made"] or m["adj"].strip():
        ref = "that"
    return LastFile(_KIND_NAMES.get(kind, kind), bool(m["full"]), "the" if ref == "my" else ref)


def f11_is_full_screen(app_name: str) -> bool:
    return bool(_F11_APPS.search(app_name or ""))


def _unquote_simple(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and ((s[0] == s[-1] and s[0] in "\"'") or (s[0] == "“" and s[-1] == "”")):
        return s[1:-1]
    return None


def _match_browser_site(req: str) -> Intent | None:
    """Match "open Firefox and open YouTube" style requests: one browser, one known site, nothing else."""
    s = req.rstrip(" .!")
    for rx in (_BROWSER_THEN_SITE, _IN_BROWSER_SITE):
        m = rx.fullmatch(s)
        if m is None:
            continue
        groups = m.groupdict()
        named = [_clean_browser(groups[k]) for k in ("b1", "b2", "b3") if groups.get(k)]
        browser = named[0]
        # "it" refers back to the browser already named; two different browsers is for the planner
        if browser not in _BROWSER_NAMES or any(b not in (browser, "it") for b in named[1:]):
            continue
        if link := normalize_link(_unquote_simple(groups["site"]) or groups["site"]):
            return Intent("open", text=link, browser=browser)
    return None


def _clean_browser(raw: str) -> str:
    low = re.sub(r"^(?:the|my)\s+", "", raw.strip().lower())
    return re.sub(r"\s+browser$", "", low)


def match_instant(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    app_name: str | None = None,
) -> Intent | None:
    """Match a simple user utterance to an instant Ubuntu command, or return None."""
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    req = _POLITE.sub("", text.strip())
    if m_end := _PLEASE_SUFFIX.search(req):
        req = req[: m_end.start()].rstrip().rstrip(",")

    # "Can you open Firefox?" is a command, not a question (but keep "?" in dictated text)
    if not re.match(r"type\b", req, re.I):
        req = req.rstrip(" ?")

    if m_same := _SAME_TAB_SUFFIX.search(req.rstrip(" .!")):
        intent = match_instant(req[: m_same.start()], app_name=app_name)
        if intent is not None and intent.kind == "open" and intent.text.startswith("http"):
            return replace(intent, same_tab=True)
        return None

    if search := _match_search(req):
        return search
    if browser_site := _match_browser_site(req):
        return browser_site

    # "go to youtube (in firefox)" / "launch Firefox" mean the same as "open ..."; "go to" needs a real link
    if m_go := _GO_TO_SITE.fullmatch(req):
        rest = m_go.group("rest")
        site = re.sub(r"\s+(?:in|on|using)\s+.+$", "", rest, flags=re.I)
        if normalize_link(site) or re.match(r"(?:launch|start|open)\b", req, re.I):
            req = f"open {rest}"

    # Open URL / site in specific browser (e.g. "open youtube in firefox", "open github.com in chrome")
    if m_open_in := re.fullmatch(r"open\s+(.+?)\s+(?:in|on|with|using)\s+(?:the\s+)?(.+?)(?:\s+browser)?[.!]*$", req, re.I):
        site_raw = m_open_in.group(1).strip()
        browser_raw = m_open_in.group(2).strip().rstrip(" .!")
        if _clean_browser(browser_raw) in _BROWSER_NAMES:
            link = normalize_link(_unquote_simple(site_raw) or site_raw)
            if link:
                return Intent("open", text=link, browser=browser_raw)

    # Open URL / app / folder
    if m_open := re.fullmatch(r"open\s+(.+)", req, re.I):
        rest = m_open.group(1).strip()
        quoted = _unquote_simple(rest)
        if link := normalize_link(quoted or rest):
            return Intent("open", text=link)
        cleaned = (quoted or rest).rstrip(" .!").strip()
        cleaned = re.sub(r"^(?:the|my)\s+", "", cleaned, flags=re.I)
        # "folder" stays: it tells `open_target` what kind of thing is meant
        cleaned = re.sub(r"\s+(?:app|application)$", "", cleaned, flags=re.I)
        if cleaned and len(cleaned) <= 64 and not _TASKY.search(cleaned) and not (quoted is None and _INSIDE_APP.search(cleaned)):
            return Intent("open", text=cleaned)
        return None

    s = req.replace("’", "'").rstrip(" .!").strip()
    if not s:
        return None

    # Repeat last scroll
    if m_rep := _REPEAT.fullmatch(s):
        if last_scroll is None:
            return None
        ts, ldx, ldy = last_scroll
        t_now = time.time() if now is None else now
        if t_now - ts <= REPEAT_WINDOW_S:
            scale = 0.5 if m_rep.group(2) else 1.0
            return Intent("repeat", dx=round(ldx * scale), dy=round(ldy * scale), scale=scale)
        return None

    # Scroll notches
    if m_sc := _SCROLL.fullmatch(s):
        direction = 1 if m_sc.group(1).lower() == "down" else -1
        if m_sc.group(2):
            notches = max(1, min(MAX_NOTCHES, int(m_sc.group(2))))
        elif m_sc.group(3):
            phrase = m_sc.group(3).lower()
            notches = 1 if "little" in phrase or "bit" in phrase else 6
        else:
            notches = DEFAULT_NOTCHES
        return Intent("scroll", dy=direction * notches * NOTCH_PX)

    # Page scroll
    if m_pg := _PAGE_SCROLL.fullmatch(s):
        direction = 1 if m_pg.group(1).lower() == "down" else -1
        pages = 0.5 if m_pg.group(2) else float(_NUM.get(m_pg.group(3).lower(), int(m_pg.group(3))))
        return Intent("scroll", pages=direction * min(10.0, pages))

    if m_edge := _PAGE_EDGE.fullmatch(s):
        return Intent("press", keys=("control", "home" if m_edge.group(1).lower() == "top" else "end"))

    if m_pk := _PAGE_KEY.fullmatch(s):
        direction = 1 if m_pk.group(1).lower() == "down" else -1
        return Intent("scroll", pages=float(direction))

    # Tabs (Linux/Ubuntu: ctrl+tab / ctrl+shift+tab)
    if m_tab := _TAB.fullmatch(s):
        if m_tab.group(1).lower() == "next":
            return Intent("press", keys=("control", "tab"))
        return Intent("press", keys=("control", "shift", "tab"))

    # Zoom (Linux/Ubuntu: ctrl+= / ctrl+-)
    if m_zm := _ZOOM.fullmatch(s):
        key = "equal" if m_zm.group(1).lower() == "in" else "minus"
        return Intent("press", keys=("control", key))

    # Full screen. `text` tells the caller which state is wanted, because F11 only switches between the two
    if m_fs := _FULL_SCREEN.fullmatch(s):
        window = (m_fs.group("what") or "").lower() in {"window", "browser", "page"}
        if _F11_APPS.search(app_name or "") or (window and is_browser(app_name)):
            return Intent("press", keys=("f11",), text="leave full screen" if m_fs.group("leave") else "full screen")
        return None

    # Common shortcuts (browser-guarded except undo)
    if m_sh := _SHORTCUT_RX.fullmatch(s):
        name = m_sh.lastgroup or ""
        if name in BROWSER_ONLY and not is_browser(app_name):
            return None
        mapping = {
            "find": ("control", "f"),
            "back": ("alt", "left"),
            "forward": ("alt", "right"),
            "reload": ("control", "r"),
            "new_tab": ("control", "t"),
            "undo": ("control", "z"),
        }
        return Intent("press", keys=mapping[name])

    # A key said on its own: "backspace", "hit enter"
    if m_key := _BARE_KEY.fullmatch(s):
        return Intent("press", keys=tuple(parse_combo(m_key.group(1).lower()) or ()))

    # Explicit press KEY[+KEY]
    if m_pr := re.fullmatch(r"press\s+(.+)", s, re.I):
        raw_combo = m_pr.group(1).strip()
        raw_combo = re.sub(r"\s+(?:and|plus)\s+", "+", raw_combo, flags=re.I)
        raw_combo = re.sub(r"\s*\+\s*", "+", raw_combo)
        if " " not in raw_combo:
            combo = parse_combo(raw_combo)
            if combo:
                return Intent("press", keys=tuple(combo))
        return None

    # Click at current pointer
    if m_cl := _CLICK.fullmatch(s):
        mod = (m_cl.group(1) or "").lower()
        if mod == "double":
            return Intent("click", button="left", count=2)
        if mod == "right":
            return Intent("click", button="right", count=1)
        return Intent("click", button="left", count=1)

    # Type text directly
    if m_ty := re.fullmatch(r"type\s+(.+)", req.strip(), re.I):
        rest = m_ty.group(1).strip()
        quoted = _unquote_simple(rest)
        if quoted is not None:
            return Intent("type", text=quoted) if quoted else None
        cleaned = rest.rstrip(".!")
        if m_slash := re.fullmatch(r"(?:forward\s+)?slash\s+([\w-]+)", cleaned, re.I):
            return Intent("type", text=f"/{m_slash.group(1).lower()}")
        if _NOT_LITERAL.search(cleaned):
            return None
        if cleaned and len(cleaned) <= 120 and not _TASKY.search(cleaned):
            return Intent("type", text=cleaned)
        return None

    return None


def intent_to_command_line(
    intent: Intent,
    *,
    pointer: tuple[int, int],
    frame_size: tuple[int, int],
) -> str:
    """Turn a matched Intent into a canonical TuxDive command line."""
    px, py = pointer
    w, h = frame_size
    cx = max(0, min(w - 1, px)) if w > 0 else max(0, px)
    cy = max(0, min(h - 1, py)) if h > 0 else max(0, py)

    if intent.kind == "open":
        line = f"open {quote(intent.text)}"
        if intent.browser:
            line += f" in {quote(intent.browser)}"
        return line + (" same tab" if intent.same_tab else "")
    if intent.kind == "press":
        return f"press {'+'.join(intent.keys)}"
    if intent.kind == "type":
        return f"type {quote(intent.text)}"
    if intent.kind == "click":
        if intent.count == 2 and intent.button == "left":
            return f"double {cx} {cy}"
        return f"click {cx} {cy} {intent.button}"
    if intent.kind in {"scroll", "repeat"}:
        dy = intent.dy
        if intent.pages:
            dy = round(intent.pages * max(300, h) * PAGE_FRACTION)
        return f"scroll {cx} {cy} {intent.dx} {dy}"
    raise ValueError(f"Unsupported instant intent kind: {intent.kind}")
