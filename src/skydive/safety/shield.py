"""Keeps password managers and password prompts out of screenshots and out of the agent's reach.

Works on windows: their area is painted black in every picture before it can leave the computer, their
controls are never listed, and clicks or typing are refused while one is in front. A password typed into
an ordinary web page is not covered by this (browsers show those as dots).
"""

from __future__ import annotations

import re

from PIL import Image, ImageDraw

from ..ubuntu.apps import RunningWindow
from ..ubuntu.shell import ASKPASS_TITLE

# Matched against the app's name and window class, never against titles: a web page may be called anything
_PROTECTED = re.compile(
    r"keepass|bitwarden|1password|enpass|proton\s?-?pass|lastpass|dashlane|nordpass|seahorse|"
    r"authenticator|pinentry|polkit|policykit|askpass|gcr-prompter|kwallet",
    re.I,
)


class PrivacyShield:
    def __init__(self, enabled: bool = True, extra: str = ""):
        self.enabled = enabled
        # The user's own words, comma separated. These may also match a title, such as "My Bank"
        self.extra = [w.strip().lower() for w in extra.split(",") if w.strip()]

    def protects_name(self, name: str) -> bool:
        return self.enabled and bool(name) and (
            bool(_PROTECTED.search(name)) or any(w in name.lower() for w in self.extra)
        )

    def protects(self, win: RunningWindow | None) -> bool:
        if win is None or not self.enabled:
            return False
        return (
            self.protects_name(win.app_name)
            or self.protects_name(win.wm_class)
            or win.title == ASKPASS_TITLE
            or any(w in win.title.lower() for w in self.extra)
        )

    def black_out(
        self, img: Image.Image, area: tuple[int, int, int, int], windows: list[RunningWindow]
    ) -> tuple[Image.Image, list[str]]:
        """Paint protected windows black where they can be seen. `windows` is topmost first, `area` is the
        part of the screen that `img` shows. Returns the picture and the names of what was hidden."""
        names = sorted({w.app_name for w in windows if self.protects(w)})
        if not names:
            return img, []
        left, top, width, height = area
        fx, fy = img.width / max(1, width), img.height / max(1, height)
        hidden = Image.new("L", img.size, 0)
        draw = ImageDraw.Draw(hidden)
        for win in reversed(windows):  # bottom to top: a window above a protected one covers it
            box = (
                round((win.x - left) * fx),
                round((win.y - top) * fy),
                round((win.x + win.width - left) * fx) - 1,
                round((win.y + win.height - top) * fy) - 1,
            )
            if box[2] > box[0] and box[3] > box[1]:
                draw.rectangle(box, fill=255 if self.protects(win) else 0)
        out = img.copy()
        out.paste((0, 0, 0), mask=hidden)
        return out, names
