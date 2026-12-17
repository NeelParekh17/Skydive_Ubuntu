"""Ubuntu/Linux canonical key names, key combo parsing, and X11/xdotool mapping."""

from __future__ import annotations

MODIFIERS = frozenset({"control", "alt", "shift", "super"})

# Aliases normalized to canonical Ubuntu key names
KEY_ALIASES: dict[str, str] = {
    # Modifiers
    "ctrl": "control",
    "control": "control",
    "ctl": "control",
    "alt": "alt",
    "option": "alt",
    "opt": "alt",
    "meta": "alt",
    "shift": "shift",
    "super": "super",
    "win": "super",
    "windows": "super",
    "cmd": "super",
    "command": "super",
    # Special keys
    "enter": "return",
    "return": "return",
    "ret": "return",
    "esc": "escape",
    "escape": "escape",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "backtab": "iso_left_tab",
    "backspace": "backspace",
    "bs": "backspace",
    "del": "delete",
    "delete": "delete",
    "forwarddelete": "delete",
    "ins": "insert",
    "insert": "insert",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "page_up": "page_up",
    "pgup": "page_up",
    "pagedown": "page_down",
    "page_down": "page_down",
    "pgdn": "page_down",
    "capslock": "caps_lock",
    "caps_lock": "caps_lock",
    "print": "print",
    "printscreen": "print",
    "prtsc": "print",
    "menu": "menu",
    # Punctuation
    "plus": "plus",
    "+": "plus",
    "minus": "minus",
    "-": "minus",
    "equal": "equal",
    "equals": "equal",
    "=": "equal",
    "comma": "comma",
    ",": "comma",
    "period": "period",
    "dot": "period",
    ".": "period",
    "slash": "slash",
    "/": "slash",
    "backslash": "backslash",
    "\\": "backslash",
    "semicolon": "semicolon",
    ";": "semicolon",
    "apostrophe": "apostrophe",
    "quote": "apostrophe",
    "'": "apostrophe",
    "grave": "grave",
    "backtick": "grave",
    "`": "grave",
    "bracketleft": "bracketleft",
    "[": "bracketleft",
    "bracketright": "bracketright",
    "]": "bracketright",
}

for _i in range(1, 13):
    KEY_ALIASES[f"f{_i}"] = f"f{_i}"

# Canonical key -> X11 keysym name (compatible with both python-xlib XK & xdotool)
CANONICAL_TO_X11_KEYSYM: dict[str, str] = {
    "control": "Control_L",
    "alt": "Alt_L",
    "shift": "Shift_L",
    "super": "Super_L",
    "return": "Return",
    "escape": "Escape",
    "space": "space",
    "tab": "Tab",
    "iso_left_tab": "ISO_Left_Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "insert": "Insert",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "page_up": "Page_Up",
    "page_down": "Page_Down",
    "caps_lock": "Caps_Lock",
    "print": "Print",
    "menu": "Menu",
    "plus": "plus",
    "minus": "minus",
    "equal": "equal",
    "comma": "comma",
    "period": "period",
    "slash": "slash",
    "backslash": "backslash",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "grave": "grave",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
}

for _i in range(1, 13):
    CANONICAL_TO_X11_KEYSYM[f"f{_i}"] = f"F{_i}"


def normalize_key(token: str) -> str | None:
    """Normalize a single key token into a canonical Ubuntu key name."""
    t = token.strip().lower()
    if not t:
        return None
    if t in KEY_ALIASES:
        return KEY_ALIASES[t]
    if len(t) == 1 and t.isalnum():
        return t
    return None


def parse_combo(spec: str) -> list[str] | None:
    """Parse 'ctrl+shift+t' or 'alt+f4' into canonical key list ['control', 'shift', 't']."""
    raw = spec.strip()
    if not raw:
        return None
    # Handle trailing literal '+' like 'ctrl++'
    if raw.endswith("++"):
        parts = [p for p in raw[:-2].split("+") if p] + ["plus"]
    else:
        parts = raw.split("+")
    if not parts or any(not p.strip() for p in parts):
        return None
    out: list[str] = []
    for p in parts:
        k = normalize_key(p)
        if k is None:
            return None
        if k not in out:
            out.append(k)
    return out


def to_x11_keysym_name(canonical: str) -> str:
    """Convert canonical key name to X11 keysym name (for Xlib/xdotool)."""
    if canonical in CANONICAL_TO_X11_KEYSYM:
        return CANONICAL_TO_X11_KEYSYM[canonical]
    return canonical


def combo_to_xdotool(keys: list[str]) -> str:
    """Convert canonical combo ['control', 'shift', 't'] -> 'Control_L+Shift_L+t'."""
    return "+".join(to_x11_keysym_name(k) for k in keys)
