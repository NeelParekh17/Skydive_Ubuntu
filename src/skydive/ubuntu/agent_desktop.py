"""Fast accessibility-tree backend powered by the `agent-desktop` CLI.

When `agent-desktop` is installed on Ubuntu, TuxDive observes interactive UI elements
(with screen bounds, states, values, and sibling form labels) plus open popup menus
and executes semantic actions via qualified `@<snapshot_id>:e<N>` refs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .apps import is_own_name, list_running_windows
from .atspi import window_origin_wayland
from .env import is_wayland
from ..types import ElementTable, UIElement

_TEXT_ROLES = frozenset({"statictext", "label", "heading", "status", "paragraph"})
_LABELABLE_ROLES = frozenset(
    {
        "combobox",
        "textfield",
        "textarea",
        "searchfield",
        "entry",
        "text",
        "incrementor",
        "spinbutton",
        "slider",
        "list",
    }
)
_CONTAINER_ROLES = frozenset(
    {"window", "frame", "dialog", "alert", "sheet", "group", "panel", "toolbar", "tabpanel", "tab", "scrollarea"}
)
TOGGLE_ROLES = frozenset({"checkbox", "radiobutton", "switch", "togglebutton"})
_OLD_UBUNTU = frozenset({"bionic", "focal", "jammy", "kinetic", "lunar", "mantic"})
_TRIVIAL_LABEL = re.compile(r"^[\d:.,/%+\-\s]+$")


@dataclass
class ActionOutcome:
    """Detailed outcome of an `agent-desktop` semantic ref action."""

    ok: bool
    error: str = ""
    stale: bool = False
    uncertain: bool = False
    code: str = ""
    opened_menu: bool = False
    surfaces: list[dict[str, Any]] = field(default_factory=list)


def supports_agent_desktop(os_release: str) -> bool:
    """False on Ubuntu older than 24.04 and systems based on it (Linux Mint 21, Pop!_OS 22.04, ...).

    agent-desktop supports Ubuntu 24.04 and later. On 22.04, reading a LibreOffice 7.3 window with it
    crashes LibreOffice, so unsaved work could be lost. TuxDive's own AT-SPI reader does not do that.
    """
    info = dict(re.findall(r"""^(\w+)=["']?([^"'\n]*)""", os_release, re.M))
    if info.get("ID") == "ubuntu" and (m := re.match(r"(\d+)\.(\d+)", info.get("VERSION_ID", ""))):
        return (int(m[1]), int(m[2])) >= (24, 4)
    return info.get("UBUNTU_CODENAME", "") not in _OLD_UBUNTU


def find_agent_desktop_bin() -> str | None:
    try:
        if not supports_agent_desktop(Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")):
            return None
    except OSError:
        pass
    if p := shutil.which("agent-desktop"):
        return p
    local = Path.home() / ".local/bin/agent-desktop"
    if local.is_file():
        return str(local)
    return None


def _parse_bounds(raw: Any) -> tuple[int, int, int, int]:
    if not isinstance(raw, dict):
        return 0, 0, 0, 0
    try:
        x = round(float(raw.get("x") or 0))
        y = round(float(raw.get("y") or 0))
        w = round(float(raw.get("width") or 0))
        h = round(float(raw.get("height") or 0))
        return x, y, max(0, w), max(0, h)
    except (TypeError, ValueError):
        return 0, 0, 0, 0


class AgentDesktopBridge:
    """Fast semantic desktop observation & execution via `agent-desktop`."""

    def __init__(self, *, fake: bool = False):
        self.fake = fake
        self.binary = None if fake else find_agent_desktop_bin()
        self._table_seq = 0
        self._target: tuple[Any, tuple[str, int, str]] | None = None  # the window read last, and what it was known by

    @property
    def available(self) -> bool:
        return bool(self.binary)

    def _run_json(self, args: list[str], *, timeout: float = 4.0) -> dict[str, Any] | None:
        if not self.binary:
            return None
        env = os.environ.copy()
        local_bin = str(Path.home() / ".local/bin")
        if local_bin not in env.get("PATH", ""):
            env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
        try:
            res = subprocess.run(
                [self.binary, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
            out = (res.stdout or "").strip()
            if not out:
                return None
            # agent-desktop always emits a single JSON envelope on stdout
            for line in reversed(out.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    return json.loads(line)
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": {
                    "code": "TIMEOUT",
                    "message": f"agent-desktop timed out after {timeout:.1f}s",
                    "disposition": {"delivery": "delivery_uncertain", "retry": "unsafe"},
                },
            }
        except Exception:
            return None
        return None

    def list_windows(self) -> list[dict[str, Any]]:
        data = self._run_json(["list-windows"], timeout=3.0)
        if not data or not data.get("ok"):
            return []
        wins = data.get("data")
        return wins if isinstance(wins, list) else []

    def list_surfaces(self, app_name: str) -> list[dict[str, Any]]:
        if not app_name.strip():
            return []
        data = self._run_json(["list-surfaces", "--app", app_name.strip()], timeout=2.0)
        if not data or not data.get("ok"):
            return []
        payload = data.get("data") or {}
        surfaces = payload.get("surfaces")
        return [s for s in surfaces if isinstance(s, dict)] if isinstance(surfaces, list) else []

    def _non_self_windows(self) -> list[dict[str, Any]]:
        return [
            w
            for w in self.list_windows()
            if isinstance(w, dict)
            and w.get("accessible", True)
            and not str(w.get("title") or "").startswith("Skydive Ubuntu")
            and not is_own_name(str(w.get("app_name") or ""))
        ]

    @staticmethod
    def _xids(pid: int) -> tuple[int, ...]:
        """The windows of this process if it has a single one, else (): which one is in front may change."""
        try:
            xids = tuple(w.xid for w in list_running_windows() if w.pid == pid)
        except Exception:
            return ()
        return xids if len(xids) == 1 else ()

    def has_pid(self, pid: int) -> bool:
        """True if `pid` exposes at least one accessible window on the AT-SPI bus."""
        if not pid or self.fake or not self.binary:
            return False
        return any(int(w.get("pid") or 0) == pid for w in self._non_self_windows())

    def pick_target_window(
        self,
        preferred_app: str = "",
        *,
        pid: int = 0,
        title: str = "",
    ) -> tuple[str, int, str]:
        """Choose `(app_name, pid, window_id)` to read: `preferred_app`, else the window of `pid`, else focused.

        Returns ("", 0, "") when the wanted window is not in the accessibility tree at all (a Qt app such as OBS
        started without accessibility): reading some other window instead would show the model controls of
        an app that is not in front, while it is told that it is.
        """
        if preferred_app.strip():
            return preferred_app.strip(), 0, ""
        non_self = self._non_self_windows()
        want_title = title.strip().lower()
        if pid:
            matches = [w for w in non_self if int(w.get("pid") or 0) == pid]
            if not matches:
                return "", 0, ""

            def _score(w: dict[str, Any]) -> tuple[int, int, int]:
                vis = 1 if w.get("visible", True) else 0
                foc = 1 if w.get("is_focused") else 0
                wtitle = str(w.get("title") or "").strip().lower()
                tmatch = 0
                if want_title and wtitle:
                    if wtitle == want_title:
                        tmatch = 2
                    elif want_title in wtitle or wtitle in want_title:
                        tmatch = 1
                # Prefer visible windows matching title or focus so multi-window / dialog apps pick the right one
                return (vis, tmatch * 2 + foc, foc)

            chosen = max(matches, key=_score)
            return str(chosen.get("app_name") or ""), pid, str(chosen.get("id") or "")
        for w in non_self:
            if w.get("is_focused") and w.get("visible", True):
                return str(w.get("app_name") or ""), int(w.get("pid") or 0), str(w.get("id") or "")
        return "", 0, ""

    def pick_target_app(self, preferred_app: str = "", *, pid: int = 0) -> tuple[str, int]:
        """Choose `(app_name, pid)` whose tree to read."""
        app, apid, _wid = self.pick_target_window(preferred_app, pid=pid)
        return app, apid

    def snapshot(
        self,
        *,
        app_name: str = "",
        pid: int = 0,
        window_title: str = "",
        max_elements: int = 90,
        max_depth: int = 12,
    ) -> ElementTable:
        """Capture interactive accessibility elements (with screen bounds, states, values, static text & open menus).

        `pid` is the process of the window the model will be told is in front; only its tree is read.
        """
        self._table_seq += 1
        if self.fake or not self.binary:
            return ElementTable(table_id=self._table_seq)

        # Listing all windows takes 0.2 s. While the app still has the same windows, the last answer holds
        key = (pid, window_title, self._xids(pid)) if pid and not app_name.strip() else None
        if key and key[2] and self._target and self._target[0] == key:
            target_app, target_pid, target_wid = self._target[1]
        else:
            target_app, target_pid, target_wid = self.pick_target_window(app_name, pid=pid, title=window_title)
            self._target = (key, (target_app, target_pid, target_wid)) if key and target_app else None
        if not target_app:
            return ElementTable(table_id=self._table_seq)
        # Open menus are looked up meanwhile: one after the other, the two take 0.25 s longer
        pool = ThreadPoolExecutor(1)
        open_surfaces = pool.submit(self.list_surfaces, target_app)
        pool.shutdown(wait=False)

        snap_args = [
            "snapshot",
            "--app",
            target_app,
            "--compact",
            "--include-bounds",
            "--max-depth",
            str(max_depth),
        ]
        if target_wid:
            resp = self._run_json([*snap_args, "--window-id", target_wid], timeout=4.5)
            if not resp or not resp.get("ok"):
                resp = self._run_json(snap_args, timeout=4.5)
        else:
            resp = self._run_json(snap_args, timeout=4.5)
        if not resp or not resp.get("ok"):
            self._target = None
            return ElementTable(table_id=self._table_seq)

        payload = resp.get("data") or {}
        tree = payload.get("tree")
        win_meta = payload.get("window") if isinstance(payload.get("window"), dict) else {}
        resolved_app = str(payload.get("app") or target_app)
        resolved_wid = str(win_meta.get("id") or target_wid)
        resolved_title = str(win_meta.get("title") or window_title)

        if not isinstance(tree, dict):
            return ElementTable(
                app_name=resolved_app,
                pid=target_pid,
                window_id=resolved_wid,
                window_title=resolved_title,
                table_id=self._table_seq,
            )

        elements: dict[int, UIElement] = {}
        static_texts: list[str] = []
        seen_static: set[str] = set()
        menu_seen: set[tuple[str, str, int, int]] = set()
        next_id = 1
        hit_cap = False

        def _record_text(text: str) -> None:
            clean = " ".join(text.split()).strip()
            if not clean or len(clean) > 160 or _TRIVIAL_LABEL.fullmatch(clean):
                return
            key = clean.lower()
            if key not in seen_static and len(static_texts) < 30:
                seen_static.add(key)
                static_texts.append(clean)

        def _walk(
            node: dict[str, Any],
            ancestor: str = "",
            dialog: str = "",
            surface: str = "",
            paired_label: str = "",
        ) -> None:
            nonlocal next_id, hit_cap
            if len(elements) >= max_elements:
                hit_cap = True
                return
            role = str(node.get("role") or "").strip().lower()
            name = str(node.get("name") or "").strip()
            ref_id = str(node.get("ref_id") or "").strip()
            states = {str(s).lower() for s in (node.get("states") or [])}
            actions = [str(a) for a in (node.get("available_actions") or [])]

            # Skip hidden / offscreen controls so the model only sees actionable visible controls
            if "hidden" in states or "offscreen" in states:
                return

            if not ref_id and role in _TEXT_ROLES and name:
                _record_text(name)

            cur_dialog = name if role in {"dialog", "alert", "sheet"} and name else dialog
            cur_ancestor = name if (name and not ref_id and role in _CONTAINER_ROLES) else ancestor

            if ref_id:
                x, y, w, h = _parse_bounds(node.get("bounds"))
                sig_pos = (role, name.lower(), x, y)
                if surface == "menu":
                    menu_seen.add(sig_pos)
                if surface != "menu" and menu_seen and role == "menuitem" and sig_pos in menu_seen:
                    pass
                else:
                    is_pw = "password" in role
                    raw_val = "" if is_pw else str(node.get("value") or "").strip()
                    label = ""
                    if paired_label and paired_label.lower() != name.lower() and (
                        role == "combobox" or (not name and role in _LABELABLE_ROLES)
                    ):
                        label = paired_label
                    checked: bool | None = None
                    if "checked" in states:
                        checked = True
                    elif role in TOGGLE_ROLES:
                        checked = False
                    expanded: bool | None = None
                    if "expanded" in states:
                        expanded = True
                    elif "collapsed" in states:
                        expanded = False
                    el = UIElement(
                        id=next_id,
                        role=role or "element",
                        title=name,
                        label=label,
                        help_text=str(node.get("description") or "").strip(),
                        value_preview=raw_val,
                        x=x,
                        y=y,
                        width=w,
                        height=h,
                        enabled=("disabled" not in states),
                        focused=("focused" in states),
                        selected=("selected" in states),
                        checked=checked,
                        expanded=expanded,
                        is_password=is_pw,
                        dialog=cur_dialog,
                        ancestor=cur_ancestor,
                        surface=surface,
                        actions=actions,
                        app_name=resolved_app,
                        pid=target_pid,
                        ref_id=ref_id,
                    )
                    elements[next_id] = el
                    next_id += 1

            # Qt comboboxes keep a closed popup list with 0x0 bounds and bogus (0,0) child options:
            # skip unmapped child lists while collapsed so they do not flood or expose bogus coordinates.
            skip_closed_combo_list = role == "combobox" and "expanded" not in states

            pending_label = ""
            for child in node.get("children") or []:
                if not isinstance(child, dict):
                    continue
                c_role = str(child.get("role") or "").strip().lower()
                c_name = str(child.get("name") or "").strip()
                c_ref = str(child.get("ref_id") or "").strip()
                c_states = {str(s).lower() for s in (child.get("states") or [])}
                if "hidden" in c_states or "offscreen" in c_states:
                    continue
                if skip_closed_combo_list and c_role in {"list", "menu"}:
                    _, _, cw, ch = _parse_bounds(child.get("bounds"))
                    if cw <= 0 or ch <= 0:
                        continue
                if not c_ref and c_role in _TEXT_ROLES and c_name:
                    _record_text(c_name)
                    clean_lbl = c_name.rstrip(":").strip()
                    if clean_lbl and not _TRIVIAL_LABEL.fullmatch(clean_lbl):
                        pending_label = clean_lbl
                    continue
                use_label = pending_label if (c_ref and c_role in _LABELABLE_ROLES) else ""
                pending_label = ""
                _walk(child, cur_ancestor, cur_dialog, surface, use_label)

        # If the app currently presents an open menu surface (GTK popover, QMenuBar menu, etc.),
        # snapshot that menu first so its live menu items appear at the top of the element table.
        has_open_menu = False
        surfaces = open_surfaces.result()
        if any(s.get("type") == "menu" for s in surfaces):
            menu_resp = self._run_json(
                ["snapshot", "--app", target_app, "--surface", "menu", "--compact", "--include-bounds"],
                timeout=2.5,
            )
            menu_tree = (menu_resp or {}).get("data", {}).get("tree") if (menu_resp and menu_resp.get("ok")) else None
            if isinstance(menu_tree, dict):
                has_open_menu = True
                _walk(menu_tree, ancestor="Open menu", dialog="Open menu", surface="menu")

        _walk(tree)
        if is_wayland():
            # Apps report positions inside their own window. Without a known window, none is better than a wrong one
            origin = window_origin_wayland(target_pid, resolved_title, _parse_bounds(tree.get("bounds"))[2:])
            for el in elements.values():
                if origin is None or el.width <= 0:
                    el.x = el.y = el.width = el.height = 0
                else:
                    el.x, el.y = el.x + origin[0], el.y + origin[1]
        truncated = (payload.get("complete") is False) or hit_cap
        return ElementTable(
            elements=elements,
            app_name=resolved_app,
            pid=target_pid,
            window_id=resolved_wid,
            window_title=resolved_title,
            static_texts=static_texts,
            truncated=truncated,
            has_open_menu=has_open_menu,
            table_id=self._table_seq,
            captured_at=time.time(),
        )

    @staticmethod
    def _parse_outcome(resp: dict[str, Any] | None) -> ActionOutcome:
        if resp and resp.get("ok"):
            data = resp.get("data") or {}
            surfaces = data.get("surfaces") if isinstance(data.get("surfaces"), list) else []
            opened_menu = any(isinstance(s, dict) and s.get("type") == "menu" for s in surfaces)
            return ActionOutcome(ok=True, opened_menu=opened_menu, surfaces=surfaces)
        if resp is None:
            return ActionOutcome(ok=False, error="agent-desktop returned no response")
        err = resp.get("error") or {}
        code = str(err.get("code") or "")
        msg = str(err.get("message") or code or "agent-desktop action failed")
        disp = err.get("disposition") if isinstance(err.get("disposition"), dict) else {}
        delivery = str(disp.get("delivery") or "").lower()
        retry = str(disp.get("retry") or "").lower()
        stale = code in {"STALE_REF", "SNAPSHOT_NOT_FOUND"}
        uncertain = (
            delivery == "delivery_uncertain"
            or (retry == "unsafe" and delivery != "not_delivered")
            or (code == "TIMEOUT" and delivery != "not_delivered")
        )
        return ActionOutcome(
            ok=False,
            error=f"{code}: {msg}" if code else msg,
            stale=stale,
            uncertain=uncertain,
            code=code,
        )

    def perform_detailed(
        self,
        el: UIElement,
        action: str,
        *,
        text: str = "",
        value: str = "",
    ) -> ActionOutcome:
        """Execute a semantic action on an `agent-desktop` ref with full delivery disposition."""
        if not self.binary or not el.ref_id:
            return ActionOutcome(ok=False, error="agent-desktop ref unavailable")

        acts = {a.lower() for a in el.actions}

        if action == "press":
            # Elements like Qt/GTK list options advertise Select (not Click): invoke Select directly
            if "select" in acts and "click" not in acts and "toggle" not in acts and el.display_name:
                out = self._parse_outcome(
                    self._run_json(["select", el.ref_id, el.display_name, "--timeout-ms", "2500"], timeout=4.0)
                )
                if out.ok or out.stale or out.uncertain:
                    return out
            elif "toggle" in acts and "click" not in acts:
                out = self._parse_outcome(self._run_json(["toggle", el.ref_id, "--timeout-ms", "2500"], timeout=4.0))
                if out.ok or out.stale or out.uncertain:
                    return out
            else:
                out = self._parse_outcome(self._run_json(["click", el.ref_id, "--timeout-ms", "2500"], timeout=4.0))
                if out.ok or out.stale or out.uncertain:
                    return out
                if out.code in {"POLICY_DENIED", "ACTION_NOT_SUPPORTED"}:
                    if "select" in acts and el.display_name:
                        alt = self._parse_outcome(
                            self._run_json(["select", el.ref_id, el.display_name, "--timeout-ms", "2500"], timeout=4.0)
                        )
                        if alt.ok or alt.stale or alt.uncertain:
                            return alt
                    elif "toggle" in acts:
                        alt = self._parse_outcome(
                            self._run_json(["toggle", el.ref_id, "--timeout-ms", "2500"], timeout=4.0)
                        )
                        if alt.ok or alt.stale or alt.uncertain:
                            return alt
                    elif "expand" in acts:
                        alt = self._parse_outcome(
                            self._run_json(["expand", el.ref_id, "--timeout-ms", "2500"], timeout=4.0)
                        )
                        if alt.ok or alt.stale or alt.uncertain:
                            return alt
            return out

        if action == "select":
            choice = (value or text or el.display_name).strip()
            if not choice:
                return ActionOutcome(ok=False, error="select requires an option value")
            return self._parse_outcome(
                self._run_json(["select", el.ref_id, choice, "--timeout-ms", "2500"], timeout=4.0)
            )

        if action == "right_click":
            return self._parse_outcome(
                self._run_json(["right-click", el.ref_id, "--timeout-ms", "2500"], timeout=4.0)
            )

        if action == "type":
            out = self._parse_outcome(self._run_json(["type", el.ref_id, text, "--timeout-ms", "3500"], timeout=6.0))
            if not out.ok and not out.stale and not out.uncertain:
                alt = self._parse_outcome(self._run_json(["set-value", el.ref_id, text], timeout=4.0))
                if alt.ok or alt.stale or alt.uncertain:
                    return alt
            return out

        if action == "focus":
            return self._parse_outcome(
                self._run_json(["--headed", "focus", el.ref_id, "--timeout-ms", "2000"], timeout=4.0)
            )

        return ActionOutcome(ok=False, error=f"unsupported agent-desktop action {action!r}")

    def perform(self, el: UIElement, action: str, *, text: str = "") -> tuple[bool, str, bool]:
        """Execute a semantic action on an `agent-desktop` ref. Returns (ok, error, stale_target)."""
        out = self.perform_detailed(el, action, text=text)
        return out.ok, out.error, out.stale
