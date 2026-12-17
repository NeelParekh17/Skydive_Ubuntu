"""Fast accessibility-tree backend powered by the `agent-desktop` CLI (no screenshots needed!).

When `agent-desktop` is installed on Ubuntu, Skydive can observe interactive UI elements
as a compact JSON tree (~200 ms) and execute headless semantic clicks/typing via qualified
`@<snapshot_id>:e<N>` refs — skipping screenshot encoding and vision tokens completely.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from ..types import ElementTable, UIElement


def find_agent_desktop_bin() -> str | None:
    if p := shutil.which("agent-desktop"):
        return p
    local = Path.home() / ".local/bin/agent-desktop"
    if local.is_file():
        return str(local)
    return None


class AgentDesktopBridge:
    """Fast semantic desktop observation & execution via `agent-desktop`."""

    def __init__(self, *, fake: bool = False):
        self.fake = fake
        self.binary = None if fake else find_agent_desktop_bin()
        self._table_seq = 0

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
        except Exception:
            return None
        return None

    def list_windows(self) -> list[dict[str, Any]]:
        data = self._run_json(["list-windows"], timeout=3.0)
        if not data or not data.get("ok"):
            return []
        wins = data.get("data")
        return wins if isinstance(wins, list) else []

    def pick_target_app(self, preferred_app: str = "") -> tuple[str, int]:
        """Choose target app: explicit `preferred_app`, else focused non-Skydive visible window."""
        if preferred_app.strip():
            return preferred_app.strip(), 0
        wins = self.list_windows()
        # Prefer focused visible window that isn't Skydive itself
        non_self = [
            w
            for w in wins
            if isinstance(w, dict)
            and w.get("accessible", True)
            and not str(w.get("title") or "").startswith("Skydive Ubuntu")
            and "skydive" not in str(w.get("app_name") or "").lower()
        ]
        for w in non_self:
            if w.get("is_focused") and w.get("visible", True):
                return str(w.get("app_name") or ""), int(w.get("pid") or 0)
        for w in non_self:
            if w.get("visible", True) and not w.get("minimized", False):
                return str(w.get("app_name") or ""), int(w.get("pid") or 0)
        if non_self:
            return str(non_self[0].get("app_name") or ""), int(non_self[0].get("pid") or 0)
        return "", 0

    def snapshot(
        self,
        *,
        app_name: str = "",
        max_elements: int = 60,
        max_depth: int = 6,
    ) -> ElementTable:
        """Capture interactive accessibility elements via `agent-desktop snapshot -i --compact`."""
        self._table_seq += 1
        if self.fake or not self.binary:
            return ElementTable(table_id=self._table_seq)

        target_app, target_pid = self.pick_target_app(app_name)
        if not target_app:
            return ElementTable(table_id=self._table_seq)

        resp = self._run_json(
            ["snapshot", "--app", target_app, "-i", "--compact", "--max-depth", str(max_depth)],
            timeout=4.0,
        )
        if not resp or not resp.get("ok"):
            return ElementTable(table_id=self._table_seq)

        payload = resp.get("data") or {}
        tree = payload.get("tree")
        if not isinstance(tree, dict):
            return ElementTable(app_name=target_app, pid=target_pid, table_id=self._table_seq)

        elements: dict[int, UIElement] = {}
        next_id = 1

        def _walk(node: dict[str, Any], ancestor: str = "", dialog: str = "") -> None:
            nonlocal next_id
            if len(elements) >= max_elements:
                return
            role = str(node.get("role") or "").strip().lower()
            name = str(node.get("name") or "").strip()
            ref_id = str(node.get("ref_id") or "").strip()
            states = {str(s).lower() for s in (node.get("states") or [])}
            actions = [str(a) for a in (node.get("available_actions") or [])]

            # Skip hidden / offscreen controls so the model only sees actionable visible controls
            if "hidden" in states or "offscreen" in states:
                return

            cur_dialog = name if role in {"dialog", "alert", "sheet"} and name else dialog
            cur_ancestor = name if (name and not ref_id) else ancestor

            if ref_id:
                bounds = node.get("bounds") or {}
                is_pw = "password" in role
                el = UIElement(
                    id=next_id,
                    role=role or "element",
                    title=name,
                    help_text=str(node.get("description") or "").strip(),
                    x=int(bounds.get("x") or 0),
                    y=int(bounds.get("y") or 0),
                    width=int(bounds.get("width") or 0),
                    height=int(bounds.get("height") or 0),
                    enabled=("disabled" not in states),
                    focused=("focused" in states),
                    is_password=is_pw,
                    dialog=cur_dialog,
                    ancestor="" if name else cur_ancestor,
                    actions=actions,
                    app_name=target_app,
                    pid=target_pid,
                    ref_id=ref_id,
                )
                elements[next_id] = el
                next_id += 1

            for child in node.get("children") or []:
                if isinstance(child, dict):
                    _walk(child, cur_ancestor, cur_dialog)

        _walk(tree)
        return ElementTable(
            elements=elements,
            app_name=str(payload.get("app") or target_app),
            pid=target_pid,
            table_id=self._table_seq,
            captured_at=time.time(),
        )

    def perform(self, el: UIElement, action: str, *, text: str = "") -> tuple[bool, str, bool]:
        """Execute a semantic action on an `agent-desktop` ref. Returns (ok, error, stale_target)."""
        if not self.binary or not el.ref_id:
            return False, "agent-desktop ref unavailable", False

        if action == "press":
            resp = self._run_json(["click", el.ref_id, "--timeout-ms", "2500"], timeout=4.0)
        elif action == "type":
            resp = self._run_json(["type", el.ref_id, text, "--timeout-ms", "3500"], timeout=6.0)
            if not (resp and resp.get("ok")):
                # Fallback to set-value for controls that prefer semantic Value setter
                resp = self._run_json(["set-value", el.ref_id, text], timeout=4.0)
        elif action == "focus":
            resp = self._run_json(["--headed", "focus", el.ref_id, "--timeout-ms", "2000"], timeout=4.0)
        else:
            return False, f"unsupported agent-desktop action {action!r}", False

        if resp and resp.get("ok"):
            return True, "", False
        err = (resp or {}).get("error") or {}
        code = str(err.get("code") or "")
        msg = str(err.get("message") or code or "agent-desktop action failed")
        stale = code in {"STALE_REF", "SNAPSHOT_NOT_FOUND"}
        return False, f"{code}: {msg}" if code else msg, stale
