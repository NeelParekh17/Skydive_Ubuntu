"""Core domain data structures for TuxDive."""

from __future__ import annotations

import base64
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Mode(str, Enum):
    DRY_RUN = "dry-run"
    BACKGROUND = "background"
    DRIVE = "drive"
    GUIDE = "guide"

    @classmethod
    def parse(cls, value: str) -> "Mode":
        v = value.strip().lower().replace("_", "-")
        for m in cls:
            if m.value == v:
                return m
        raise ValueError(f"Unknown mode {value!r}; expected one of {[m.value for m in cls]}")


class CompanionState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    WORKING = "working"
    PAUSED = "paused"
    ERROR = "error"
    DONE = "done"


@dataclass
class Frame:
    """A timestamped screenshot frame in JPEG format."""

    jpeg: bytes
    width: int
    height: int
    # Logical screen origin & size that this frame maps to (for multi-monitor / downscale mapping)
    screen_x: int = 0
    screen_y: int = 0
    screen_width: int = 0
    screen_height: int = 0
    captured_at: float = field(default_factory=time.time)
    diff_ratio: float = 1.0
    mime: str = "image/jpeg"
    private_app: str | None = None
    frame_id: int = 0

    def __post_init__(self) -> None:
        if self.screen_width <= 0:
            self.screen_width = self.width
        if self.screen_height <= 0:
            self.screen_height = self.height

    def b64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    def data_url(self) -> str:
        return f"data:{self.mime};base64,{self.b64()}"

    def to_screen_coords(self, x: int, y: int) -> tuple[int, int]:
        """Map screenshot pixel (x, y) back to real desktop screen coordinates."""
        if self.width <= 0 or self.height <= 0:
            return self.screen_x + x, self.screen_y + y
        sx = self.screen_x + round(x * (self.screen_width / self.width))
        sy = self.screen_y + round(y * (self.screen_height / self.height))
        return sx, sy

    def from_screen_coords(self, sx: int, sy: int) -> tuple[int, int]:
        """Map desktop screen coordinates back to screenshot pixel space."""
        if self.screen_width <= 0 or self.screen_height <= 0:
            return sx - self.screen_x, sy - self.screen_y
        x = round((sx - self.screen_x) * (self.width / self.screen_width))
        y = round((sy - self.screen_y) * (self.height / self.screen_height))
        return max(0, min(self.width - 1, x)), max(0, min(self.height - 1, y))


@dataclass
class UIElement:
    """An accessibility element discovered via Ubuntu AT-SPI2."""

    id: int
    role: str
    title: str = ""
    label: str = ""
    placeholder: str = ""
    help_text: str = ""
    value_preview: str = ""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    enabled: bool = True
    focused: bool = False
    selected: bool = False
    checked: bool | None = None
    expanded: bool | None = None
    is_password: bool = False
    single_line: bool = False
    dialog: str = ""
    ancestor: str = ""
    surface: str = ""
    actions: list[str] = field(default_factory=list)
    app_name: str = ""
    pid: int = 0
    # Internal identifier used by AT-SPI2 executor or agent-desktop (@<snap>:e<N>)
    path: list[int] = field(default_factory=list)
    ref_id: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def display_name(self) -> str:
        for val in (self.title, self.label, self.placeholder, self.help_text):
            if val and val.strip():
                return val.strip()
        return ""

    @property
    def all_names(self) -> list[str]:
        out = [v.strip() for v in (self.title, self.label, self.placeholder, self.help_text) if v and v.strip()]
        if not out and self.ancestor.strip():
            out.append(self.ancestor.strip())
        return out

    @property
    def normalized_role(self) -> str:
        return self.role.lower().replace("_", " ").strip()

    @property
    def is_text_input(self) -> bool:
        return self.normalized_role in {
            "text",
            "entry",
            "password text",
            "search",
            "combo box",
            "spin button",
            "textfield",
            "textarea",
            "searchfield",
            "combobox",
            "field",
        }

    def describe(self) -> str:
        name = self.display_name
        role = self.normalized_role or "element"
        if name:
            if self.help_text.strip() and self.help_text.strip().lower() != name.lower() and len(name) <= 20:
                return f'{role} "{name[:80]}" ({self.help_text.strip()[:50]})'
            return f'{role} "{name[:80]}"'
        if self.ancestor.strip():
            return f'{role} in "{self.ancestor.strip()[:80]}"'
        return role

    def contains_point(self, sx: int, sy: int) -> bool:
        if self.width <= 0 or self.height <= 0:
            return False
        return self.x <= sx <= self.x + self.width and self.y <= sy <= self.y + self.height

    def to_prompt_line(self, *, show_ancestor: bool = False, place: Callable[[int, int], tuple[int, int]] | None = None) -> str:
        """One line for the model. `place` turns the position on the desktop into the coordinates the model writes."""
        parts = [f"#{self.id}", self.normalized_role]
        title = self.title.strip()
        label = self.label.strip()
        help_t = self.help_text.strip()
        val = "" if self.is_password else self.value_preview.strip()

        if label and title and label.lower() != title.lower():
            primary = label
            if not val:
                val = title
        else:
            primary = self.display_name

        if primary:
            parts.append(f'"{primary[:60]}"')
        elif self.ancestor:
            parts.append(f'(in "{self.ancestor[:40]}")')

        if help_t and help_t.lower() != primary.lower() and help_t.lower() not in primary.lower():
            parts.append(f"({help_t[:60]})")

        if (
            show_ancestor
            and primary
            and self.ancestor
            and self.ancestor.lower() not in primary.lower()
            and self.ancestor.lower() not in help_t.lower()
        ):
            parts.append(f'(in "{self.ancestor[:40]}")')

        if val and val.lower() != primary.lower():
            parts.append(f'val="{val[:50]}"')
        if self.is_password:
            parts.append("[password]")
        if not self.enabled:
            parts.append("[disabled]")
        if self.focused:
            parts.append("[focused]")
        if self.selected:
            parts.append("[selected]")
        if self.checked is True:
            parts.append("[checked]")
        elif self.checked is False and ("check" in self.role.lower() or "radio" in self.role.lower()):
            parts.append("[not checked]")
        if self.expanded is True:
            parts.append("[expanded]")
        if self.surface == "menu":
            parts.append("[in open menu]")
        elif self.dialog:
            parts.append(f'(in open dialog "{self.dialog[:40]}")')
        if self.width > 0 and self.height > 0:
            cx, cy = place(*self.center) if place else self.center
            parts.append(f"@({cx},{cy})")
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "title": self.title,
            "label": self.label,
            "placeholder": self.placeholder,
            "help": self.help_text,
            "value": "" if self.is_password else self.value_preview,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "enabled": self.enabled,
            "focused": self.focused,
            "selected": self.selected,
            "checked": self.checked,
            "expanded": self.expanded,
            "is_password": self.is_password,
            "dialog": self.dialog,
            "ancestor": self.ancestor,
            "surface": self.surface,
            "actions": self.actions,
            "app_name": self.app_name,
            "pid": self.pid,
            "path": self.path,
        }


@dataclass
class ElementTable:
    """Snapshot of interactive UI elements for the current planning turn."""

    elements: dict[int, UIElement] = field(default_factory=dict)
    app_name: str = ""
    pid: int = 0
    window_id: str = ""
    window_title: str = ""
    static_texts: list[str] = field(default_factory=list)
    truncated: bool = False
    has_open_menu: bool = False
    table_id: int = 0
    captured_at: float = field(default_factory=time.time)

    def get(self, element_id: int) -> UIElement | None:
        return self.elements.get(element_id)

    def focused_element(self) -> UIElement | None:
        for el in self.elements.values():
            if el.focused:
                return el
        return None

    def hit_test(self, screen_x: int, screen_y: int) -> UIElement | None:
        """Return the smallest-area element containing (screen_x, screen_y)."""
        matches = [el for el in self.elements.values() if el.contains_point(screen_x, screen_y)]
        if not matches:
            return None
        matches.sort(key=lambda e: e.width * e.height)
        return matches[0]

    def signature(self) -> tuple[Any, ...]:
        """Lightweight structural & state fingerprint used to detect unchanged trees."""
        items = tuple(
            (
                el.normalized_role,
                el.title,
                el.label,
                el.help_text,
                "" if el.is_password else el.value_preview,
                el.enabled,
                el.focused,
                el.selected,
                el.checked,
                el.expanded,
                el.surface,
                el.dialog,
            )
            for el in self.elements.values()
        )
        return (
            self.app_name,
            self.window_id,
            self.window_title,
            self.has_open_menu,
            tuple(self.static_texts[:25]),
            items,
        )

    def format_for_prompt(self, max_items: int = 90, *, place: Callable[[int, int], tuple[int, int]] | None = None) -> str:
        if not self.elements and not self.static_texts:
            return ""
        # Flag duplicate (role, name) pairs so their ancestor context is displayed
        counts: dict[tuple[str, str], int] = {}
        for el in self.elements.values():
            key = (el.normalized_role, el.display_name.lower())
            counts[key] = counts.get(key, 0) + 1

        # Prioritize open menu items, then dialog items, preserving natural tree grouping within each
        ordered = sorted(
            self.elements.values(),
            key=lambda e: (0 if e.surface == "menu" else (1 if e.dialog else 2), e.id),
        )[:max_items]
        lines: list[str] = []
        if self.static_texts:
            shown: list[str] = []
            total = 0
            for txt in self.static_texts:
                chunk = txt[:140]
                if total + len(chunk) > 650:
                    break
                shown.append(chunk)
                total += len(chunk) + 3
            if shown:
                lines.append("Visible text: " + " | ".join(shown))
        for el in ordered:
            dup = counts.get((el.normalized_role, el.display_name.lower()), 0) > 1
            lines.append(el.to_prompt_line(show_ancestor=dup, place=place))
        return "\n".join(lines)

    def __len__(self) -> int:
        return len(self.elements)


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass
class ExecResult:
    ok: bool
    summary: str = ""
    error: str = ""
    stale_target: bool = False
    needs_vision: bool = False
    events: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    inspect_frame: Frame | None = None


@dataclass
class OverlayShape:
    kind: str  # number | point | box | circle | arrow | highlight | step | label | answer | clear
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    x2: int = 0
    y2: int = 0
    radius: int = 0
    label: str = ""
    step_num: int = 0
    color: str = "#FF7A2F"
    keep: bool = False
    created_at: float = field(default_factory=time.time)


@dataclass
class TaskStep:
    command: str
    status: str = "pending"  # pending | running | done | denied | cancelled | error | dry-run
    detail: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class TaskItem:
    id: int
    text: str
    mode: Mode = Mode.DRY_RUN
    status: str = "running"  # running | done | stopped | error
    steps: list[TaskStep] = field(default_factory=list)
    summary: str = ""
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
