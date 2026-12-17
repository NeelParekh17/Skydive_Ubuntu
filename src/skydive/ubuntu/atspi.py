"""Ubuntu AT-SPI2 accessibility bridge.

Uses Ubuntu's system Python (`/usr/bin/python3` with PyGObject `Atspi 2.0`) over a
fast subprocess bridge so it works seamlessly inside any isolated `uv` virtualenv
without needing system-site-packages or compiled C extensions.

Security invariants:
- Password fields (`password text`) are tagged `is_password=True` and their text
  value is NEVER read.
- Snap/AppArmor warnings on stderr are discarded cleanly.
- Hard timeout prevents any unresponsive app from blocking the agent loop.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from ..types import ElementTable, UIElement
from .apps import list_running_windows

SYSTEM_PYTHON = "/usr/bin/python3"

_WALK_SCRIPT = r"""
import json, sys
try:
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
except Exception as e:
    print(json.dumps({"error": str(e), "elements": []}))
    sys.exit(0)

target_app = (sys.argv[1] or "").strip().lower()
target_pid = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
max_items = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 80

INTERACTIVE_ROLES = {
    "push button", "toggle button", "radio button", "check box",
    "menu item", "check menu item", "radio menu item", "menu",
    "text", "entry", "password text", "combo box", "spin button",
    "link", "page tab", "list item", "tree item", "slider",
    "table cell", "icon", "tool bar", "search"
}
DIALOG_ROLES = {"dialog", "alert", "file chooser", "color chooser", "font chooser"}

desktop = Atspi.get_desktop(0)
elements = []
next_id = 1
app_found_name = ""
app_found_pid = 0

def safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default

def walk(node, path, app_name, pid, dialog_ctx, ancestor_name, depth):
    global next_id
    if len(elements) >= max_items or depth > 14 or node is None:
        return
    role = (safe(node.get_role_name, "") or "").lower()
    name = (safe(node.get_name, "") or "").strip()
    desc = (safe(node.get_description, "") or "").strip()
    states = safe(node.get_state_set)
    showing = bool(states and states.contains(Atspi.StateType.SHOWING)) if states else True
    visible = bool(states and states.contains(Atspi.StateType.VISIBLE)) if states else True
    if not (showing and visible) and depth > 1:
        return
    # GTK4 marks interactive widgets SENSITIVE (without ENABLED); GTK3/Qt/Electron set ENABLED.
    if states:
        enabled = bool(
            states.contains(Atspi.StateType.ENABLED)
            or states.contains(Atspi.StateType.SENSITIVE)
        )
        focused = bool(states.contains(Atspi.StateType.FOCUSED))
    else:
        enabled = True
        focused = False

    cur_dialog = dialog_ctx
    if role in DIALOG_ROLES and name:
        cur_dialog = name
    cur_ancestor = name if (name and role not in INTERACTIVE_ROLES) else ancestor_name

    if role in INTERACTIVE_ROLES:
        comp = safe(node.get_component_iface)
        x = y = w = h = 0
        wx = wy = 0
        win_relative = False
        if comp:
            ext_s = safe(lambda: comp.get_extents(Atspi.CoordType.SCREEN))
            ext_w = safe(lambda: comp.get_extents(Atspi.CoordType.WINDOW))
            if ext_s:
                x, y, w, h = int(ext_s.x), int(ext_s.y), int(ext_s.width), int(ext_s.height)
            if ext_w:
                wx, wy = int(ext_w.x), int(ext_w.y)
                # GTK4 often returns (0,0) for CoordType.SCREEN but real offsets for CoordType.WINDOW.
                if x == 0 and y == 0 and (wx != 0 or wy != 0):
                    win_relative = True
                    if w <= 0:
                        w = int(ext_w.width)
                    if h <= 0:
                        h = int(ext_w.height)
        is_pw = (role == "password text")
        actions = []
        act_iface = safe(node.get_action_iface)
        if act_iface:
            n_act = safe(act_iface.get_n_actions, 0) or 0
            for ai in range(min(n_act, 6)):
                an = safe(lambda idx=ai: act_iface.get_action_name(idx), "")
                if an:
                    actions.append(str(an))
        if (w > 0 and h > 0) or name or actions or focused:
            elements.append({
                "id": next_id,
                "role": role,
                "title": name,
                "help": desc,
                "x": wx if win_relative else x,
                "y": wy if win_relative else y,
                "width": w,
                "height": h,
                "win_relative": win_relative,
                "enabled": enabled,
                "focused": focused,
                "is_password": is_pw,
                "dialog": cur_dialog,
                "ancestor": cur_ancestor if not name else "",
                "actions": actions,
                "app_name": app_name,
                "pid": pid,
                "path": list(path),
            })
            next_id += 1

    n_children = safe(node.get_child_count, 0) or 0
    for i in range(min(n_children, 80)):
        if len(elements) >= max_items:
            break
        child = safe(lambda idx=i: node.get_child_at_index(idx))
        if child is not None:
            walk(child, path + [i], app_name, pid, cur_dialog, cur_ancestor, depth + 1)

n_apps = safe(desktop.get_child_count, 0) or 0
for ai in range(n_apps):
    app = safe(lambda idx=ai: desktop.get_child_at_index(idx))
    if app is None:
        continue
    aname = (safe(app.get_name, "") or "").strip()
    apid = int(safe(app.get_process_id, 0) or 0)
    if target_pid and apid != target_pid:
        continue
    if target_app and target_app not in aname.lower():
        continue
    if not target_app and not target_pid:
        has_active = False
        nc = safe(app.get_child_count, 0) or 0
        for wi in range(min(nc, 10)):
            w = safe(lambda idx=wi: app.get_child_at_index(idx))
            st = safe(w.get_state_set) if w else None
            if st and st.contains(Atspi.StateType.ACTIVE):
                has_active = True
                break
        if not has_active:
            continue
    app_found_name = aname
    app_found_pid = apid
    walk(app, [ai], aname, apid, "", "", 0)
    if target_app or target_pid or elements:
        break

print(json.dumps({"app_name": app_found_name, "pid": app_found_pid, "elements": elements}))
"""

_ACT_SCRIPT = r"""
import json, sys
try:
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
except Exception as e:
    print(json.dumps({"ok": False, "error": str(e)}))
    sys.exit(0)

def safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default

payload = json.loads(sys.argv[1])
path = payload["path"]
expected_pid = int(payload.get("pid") or 0)
expected_role = (payload.get("role") or "").lower()
action_kind = payload["action"]
text = payload.get("text", "")

desktop = Atspi.get_desktop(0)
if not path:
    print(json.dumps({"ok": False, "error": "empty element path", "stale": True}))
    sys.exit(0)

node = safe(lambda: desktop.get_child_at_index(path[0]))
if node is None:
    print(json.dumps({"ok": False, "error": "app not found", "stale": True}))
    sys.exit(0)
if expected_pid and int(safe(node.get_process_id, 0) or 0) != expected_pid:
    print(json.dumps({"ok": False, "error": "app pid changed", "stale": True}))
    sys.exit(0)

for idx in path[1:]:
    node = safe(lambda i=idx, n=node: n.get_child_at_index(i))
    if node is None:
        print(json.dumps({"ok": False, "error": "element disappeared", "stale": True}))
        sys.exit(0)

actual_role = (safe(node.get_role_name, "") or "").lower()
if expected_role and actual_role != expected_role:
    print(json.dumps({"ok": False, "error": f"element role changed ({actual_role})", "stale": True}))
    sys.exit(0)

if action_kind == "focus":
    comp = safe(node.get_component_iface)
    ok = bool(safe(comp.grab_focus, False)) if comp else False
    print(json.dumps({"ok": ok, "error": "" if ok else "grab_focus not supported by widget"}))
elif action_kind == "press":
    act = safe(node.get_action_iface)
    if act:
        n = safe(act.get_n_actions, 0) or 0
        preferred = ("press", "click", "activate", "toggle", "open", "jump")
        chosen = -1
        for i in range(n):
            an = (safe(lambda idx=i: act.get_action_name(idx), "") or "").lower()
            if any(p in an for p in preferred):
                chosen = i
                break
        if chosen >= 0:
            ok = bool(safe(lambda: act.do_action(chosen), False))
            print(json.dumps({"ok": ok, "error": "" if ok else "do_action returned False"}))
            sys.exit(0)
    comp = safe(node.get_component_iface)
    if comp and safe(comp.grab_focus, False):
        print(json.dumps({"ok": True, "error": ""}))
        sys.exit(0)
    print(json.dumps({"ok": False, "error": "element has no press-like AT-SPI action"}))
elif action_kind == "type":
    comp = safe(node.get_component_iface)
    if comp:
        safe(comp.grab_focus, False)  # Best-effort; GTK4 may reject GrabFocus while EditableText works
    ed = safe(node.get_editable_text_iface)
    if ed:
        ok = bool(safe(lambda: ed.set_text_contents(text), False))
        if ok:
            print(json.dumps({"ok": True, "error": ""}))
            sys.exit(0)
    print(json.dumps({"ok": False, "error": "element does not expose EditableText"}))
else:
    print(json.dumps({"ok": False, "error": f"unknown action {action_kind}"}))
"""


class AtspiBridge:
    """Queries and operates Ubuntu desktop UI controls over AT-SPI2."""

    def __init__(self, *, fake: bool = False):
        self.fake = fake
        self._table_seq = 0

    def snapshot(
        self,
        *,
        app_name: str = "",
        pid: int = 0,
        max_elements: int = 80,
    ) -> ElementTable:
        self._table_seq += 1
        if self.fake:
            return ElementTable(
                elements={
                    1: UIElement(
                        id=1,
                        role="entry",
                        title="Search",
                        x=480,
                        y=320,
                        width=220,
                        height=36,
                        enabled=True,
                        app_name="DemoApp",
                        pid=9999,
                        path=[0, 0, 1],
                    ),
                    2: UIElement(
                        id=2,
                        role="push button",
                        title="Go",
                        x=710,
                        y=320,
                        width=80,
                        height=36,
                        enabled=True,
                        actions=["click"],
                        app_name="DemoApp",
                        pid=9999,
                        path=[0, 0, 2],
                    ),
                },
                app_name="DemoApp",
                pid=9999,
                table_id=self._table_seq,
                captured_at=time.time(),
            )

        if not Path(SYSTEM_PYTHON).exists():
            return ElementTable(table_id=self._table_seq)

        try:
            res = subprocess.run(
                [SYSTEM_PYTHON, "-c", _WALK_SCRIPT, app_name, str(pid), str(max_elements)],
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return ElementTable(table_id=self._table_seq)
            data = json.loads(res.stdout.strip().splitlines()[-1])
        except Exception:
            return ElementTable(table_id=self._table_seq)

        found_pid = int(data.get("pid") or 0)
        # If any GTK4 element reported window-relative coordinates, map to real X11 screen origin!
        win_origin = (0, 0)
        raw_elements = data.get("elements") or []
        if found_pid and any(r.get("win_relative") for r in raw_elements):
            for w in list_running_windows():
                if w.pid == found_pid:
                    win_origin = (w.x, w.y)
                    break

        elements: dict[int, UIElement] = {}
        for raw in raw_elements:
            ox, oy = win_origin if raw.get("win_relative") else (0, 0)
            el = UIElement(
                id=int(raw["id"]),
                role=str(raw.get("role") or ""),
                title=str(raw.get("title") or ""),
                help_text=str(raw.get("help") or ""),
                x=int(raw.get("x") or 0) + ox,
                y=int(raw.get("y") or 0) + oy,
                width=int(raw.get("width") or 0),
                height=int(raw.get("height") or 0),
                enabled=bool(raw.get("enabled", True)),
                focused=bool(raw.get("focused", False)),
                is_password=bool(raw.get("is_password", False)),
                dialog=str(raw.get("dialog") or ""),
                ancestor=str(raw.get("ancestor") or ""),
                actions=list(raw.get("actions") or []),
                app_name=str(raw.get("app_name") or ""),
                pid=int(raw.get("pid") or 0),
                path=list(raw.get("path") or []),
            )
            elements[el.id] = el

        return ElementTable(
            elements=elements,
            app_name=str(data.get("app_name") or ""),
            pid=found_pid,
            table_id=self._table_seq,
            captured_at=time.time(),
        )

    def perform(self, el: UIElement, action: str, *, text: str = "") -> tuple[bool, str, bool]:
        """Run an AT-SPI2 action on `el`. Returns (ok, error, stale_target)."""
        if self.fake:
            return True, "", False
        if not el.path or not Path(SYSTEM_PYTHON).exists():
            return False, "AT-SPI2 element path unavailable", False

        payload = json.dumps(
            {"path": el.path, "pid": el.pid, "role": el.role, "action": action, "text": text}
        )
        try:
            res = subprocess.run(
                [SYSTEM_PYTHON, "-c", _ACT_SCRIPT, payload],
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return False, "AT-SPI2 action process failed", False
            data = json.loads(res.stdout.strip().splitlines()[-1])
            return bool(data.get("ok")), str(data.get("error") or ""), bool(data.get("stale", False))
        except Exception as exc:
            return False, str(exc), False
