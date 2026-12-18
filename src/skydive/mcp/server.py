"""MCP server (`skydive mcp`) for Claude Code, Antigravity, Codex, and Cursor.

Exposes Ubuntu screen observation (including live JPEG screenshot via MCP ImageContent +
AT-SPI2 interactive elements), window listing, safe command execution through SafetyGate,
risk decision checks, mode switching, and emergency stop.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent

from ..brain.loop import BrainAgent
from ..commands import quote
from ..config import Config
from ..overlay_client import OverlayClient
from ..types import ElementTable, Mode, OverlayShape
from ..ubuntu.apps import active_app_name, list_running_windows
from ..ubuntu.env import ensure_ubuntu_session_env


def _shape_to_command(shape: dict[str, Any]) -> str | None:
    kind = str(shape.get("kind") or "").strip().lower()
    label = str(shape.get("label") or "")
    lbl = f" {quote(label)}" if label else ""
    if kind == "clear":
        return "clear"
    if kind in ("box", "highlight"):
        return f"{kind} {int(shape['x'])} {int(shape['y'])} {int(shape['w'])} {int(shape['h'])}{lbl}"
    if kind == "circle":
        return f"circle {int(shape['x'])} {int(shape['y'])} {int(shape.get('r', shape.get('radius', 24)))}{lbl}"
    if kind == "arrow":
        return f"arrow {int(shape['x1'])} {int(shape['y1'])} {int(shape['x2'])} {int(shape['y2'])}{lbl}"
    if kind == "step":
        return f"step {int(shape.get('k', shape.get('step_num', 1)))} {int(shape['x'])} {int(shape['y'])}{lbl}"
    if kind == "point":
        return f"point {int(shape['x'])} {int(shape['y'])}{lbl}"
    if kind == "label":
        text = str(shape.get("text") or label or "")
        return f"label {int(shape['x'])} {int(shape['y'])} {quote(text)}" if text else None
    return None


def format_mcp_config(binary_path: str | None = None) -> str:
    """Return ready-to-paste MCP configs for Claude Code, Cursor, and Codex CLI."""
    cmd = binary_path or shutil.which("skydive") or str(Path(sys.executable).parent / "skydive")
    mcp_json = json.dumps(
        {"mcpServers": {"skydive": {"command": cmd, "args": ["mcp"]}}},
        indent=2,
    )
    return (
        "# Claude Code (one command):\n"
        f"claude mcp add -s user skydive -- {cmd} mcp\n\n"
        "# Cursor (.cursor/mcp.json) / Claude Desktop / generic MCP JSON:\n"
        f"{mcp_json}\n\n"
        "# Codex CLI (~/.codex/config.toml):\n"
        "[mcp_servers.skydive]\n"
        f'command = "{cmd}"\n'
        'args = ["mcp"]\n'
    )


def create_mcp_server(config: Config | None = None, *, fake: bool = False) -> FastMCP:
    if not fake:
        ensure_ubuntu_session_env()
    # Other programs drive this, so risky actions stay blocked even when the user's own app never asks
    cfg = replace(config or Config.load(), confirmations=True)
    agent = BrainAgent(cfg, fake=fake)
    current_mode = Mode.DRY_RUN
    overlay: OverlayClient | None = None
    if not fake:
        overlay = OverlayClient()
        agent.executor.on_overlay = overlay
        agent.capturer.hide_own_windows = overlay.hide
    seen: ElementTable | None = None  # what the caller last looked at: its `#N` must keep their meaning

    def table_for(lines: list[str]) -> ElementTable | None:
        return seen if any("#" in line for line in lines) else None

    mcp = FastMCP(
        "skydive-ubuntu",
        instructions=(
            "Skydive Ubuntu controls the user's Ubuntu Linux desktop safely through a code-enforced "
            "SafetyGate. Start with `skydive_observe` to see the live screen and AT-SPI2 UI elements (#N). "
            "Default mode is `dry-run` (previews without clicking). Use `skydive_set_mode` to switch to "
            "`background` (AT-SPI2 element actions without moving the mouse), `guide` (read-only), or "
            "`drive` (real mouse/keyboard — only when the user explicitly asked you to act on their desktop)."
        ),
    )

    @mcp.tool()
    async def skydive_observe(include_screenshot: bool = True, private_app: str = "") -> list[Any]:
        """Capture the Ubuntu desktop screenshot, active app, mode, and AT-SPI2 interactive UI elements (#N).

        Set `include_screenshot=True` (default) to receive the live JPEG image directly for multimodal vision.
        Optionally set `private_app` (e.g. "Firefox") to restrict capture and AT-SPI2 to that single app.
        """
        nonlocal seen
        if private_app.strip():
            agent.capturer.set_private_app(private_app.strip())
        elif not cfg.private_mode:
            agent.capturer.set_private_app(None)

        frame = agent.capturer.capture(force=True)
        assert frame is not None
        els, withheld = await agent.read_window(app=private_app.strip() or (cfg.private_app if cfg.private_mode else ""))
        seen = els
        app = els.app_name or ("" if fake else active_app_name())
        payload: dict[str, Any] = {
            "mode": current_mode.value,
            "provider": cfg.provider,
            "active_app": app,
            "frame": {
                "width": frame.width,
                "height": frame.height,
                "screen_width": frame.screen_width,
                "screen_height": frame.screen_height,
                "captured_at": frame.captured_at,
                "private_app": frame.private_app,
            },
            "elements_count": len(els),
            "elements": [el.to_prompt_line() for el in list(els.elements.values())[:60]],
            "command_hint": (
                "Pass coordinates in screenshot pixel space (0..width, 0..height), or prefer "
                "AT-SPI2 element commands: press #N, type #N \"text\", focus #N, open \"AppName\"."
            ),
        }
        if withheld:
            payload["elements_withheld"] = withheld
        result: list[Any] = [TextContent(type="text", text=json.dumps(payload, indent=2))]
        if include_screenshot and frame.jpeg:
            result.append(ImageContent(type="image", data=frame.b64(), mimeType=frame.mime))
        return result

    @mcp.tool()
    async def skydive_list_windows() -> str:
        """List visible Ubuntu desktop windows (app name, window title, PID, screen geometry, active status)."""
        wins = [] if fake else list_running_windows()
        data = [
            {
                "app": w.app_name,
                "title": w.title,
                "pid": w.pid,
                "x": w.x,
                "y": w.y,
                "width": w.width,
                "height": w.height,
                "active": w.active,
            }
            for w in wins
        ]
        return json.dumps({"windows": data, "count": len(data)}, indent=2)

    @mcp.tool()
    async def skydive_run_task(text: str, mode: str | None = None) -> str:
        """Run a natural-language desktop task through Skydive's instant commands / planner and SafetyGate."""
        m = Mode.parse(mode) if mode else current_mode
        res = await agent.run(text, mode=m)
        return json.dumps(
            {
                "ok": res.ok,
                "mode": m.value,
                "summary": res.summary,
                "instant": res.instant,
                "turns": res.turns,
                "steps": res.steps_executed,
                "telemetry_path": res.telemetry_path,
            },
            indent=2,
        )

    @mcp.tool()
    async def skydive_act(
        commands: list[str],
        mode: str | None = None,
        screenshot_after: bool = False,
    ) -> Any:
        """Execute explicit Skydive command lines validated through SafetyGate.

        Pass `screenshot_after=True` to receive a fresh post-action JPEG screenshot in the same round-trip.

        Examples:
          ['open "Firefox"']
          ['click 640 360', 'type "ubuntu 24.04"', 'press return']
          ['type #1 "search query"', 'press #2']
          ['scroll 640 360 0 360']
        """
        m = Mode.parse(mode) if mode else current_mode
        res = await agent.execute_lines(commands, mode=m, elements=table_for(commands))
        payload = {"ok": res.ok, "mode": m.value, "summary": res.summary, "steps": res.steps_executed}
        if not screenshot_after:
            return json.dumps(payload, indent=2)
        frame = agent.capturer.capture(force=True)
        out: list[Any] = [TextContent(type="text", text=json.dumps(payload, indent=2))]
        if frame is not None and frame.jpeg:
            out.append(ImageContent(type="image", data=frame.b64(), mimeType=frame.mime))
        return out

    @mcp.tool()
    async def skydive_run_batch(
        steps: list[dict[str, Any]],
        mode: str | None = None,
        stop_on_error: bool = True,
        screenshot_after: bool = False,
    ) -> Any:
        """Run 1 to 100 ordered desktop steps (`{"command": "..."}` or `{"sleep_ms": 250}`) in one round-trip.

        Every command still passes through SafetyGate. Set `screenshot_after=True` to return a fresh frame.
        """
        if not steps or len(steps) > 100:
            return json.dumps({"ok": False, "error": "steps must contain 1 to 100 items"}, indent=2)
        m = Mode.parse(mode) if mode else current_mode
        results: list[dict[str, Any]] = []
        all_ok = True
        agent.killswitch.reset()  # once: a stop between two steps must end the whole batch
        for idx, item in enumerate(steps):
            if agent.killswitch.stopped:
                break
            if not isinstance(item, dict):
                all_ok = False
                results.append({"index": idx, "ok": False, "error": "step must be an object"})
                if stop_on_error:
                    break
                continue
            if "sleep_ms" in item:
                ms = max(0, min(10000, int(item["sleep_ms"])))
                await asyncio.sleep(ms / 1000.0)
                results.append({"index": idx, "ok": True, "summary": f"slept {ms}ms"})
                continue
            cmd_line = str(item.get("command") or "").strip()
            if not cmd_line:
                all_ok = False
                results.append({"index": idx, "ok": False, "error": "missing command or sleep_ms"})
                if stop_on_error:
                    break
                continue
            res = await agent.execute_lines([cmd_line], mode=m, elements=table_for([cmd_line]), keep_stop=True)
            results.append({"index": idx, "ok": res.ok, "summary": res.summary})
            if not res.ok:
                all_ok = False
                if stop_on_error or agent.killswitch.stopped:
                    break
        payload = {"ok": all_ok and not agent.killswitch.stopped, "mode": m.value, "results": results}
        if not screenshot_after:
            return json.dumps(payload, indent=2)
        frame = agent.capturer.capture(force=True)
        out: list[Any] = [TextContent(type="text", text=json.dumps(payload, indent=2))]
        if frame is not None and frame.jpeg:
            out.append(ImageContent(type="image", data=frame.b64(), mimeType=frame.mime))
        return out

    @mcp.tool()
    async def skydive_annotate(shapes: list[dict[str, Any]]) -> str:
        """Draw temporary click-through highlights on screen (`box`, `highlight`, `circle`, `arrow`, `step`, `point`, `label`, `clear`).

        Pass an empty list `[]` or `[{"kind": "clear"}]` to clear the overlay. Always read-only (never clicks).
        """
        if not shapes:
            agent.executor._emit_overlay(OverlayShape(kind="clear"))
            return json.dumps({"ok": True, "drawn": 0, "cleared": True}, indent=2)
        lines: list[str] = []
        for s in shapes[:40]:
            if isinstance(s, dict):
                try:
                    line = _shape_to_command(s)
                except (KeyError, TypeError, ValueError):
                    line = None
                if line:
                    lines.append(line)
        if not lines:
            return json.dumps({"ok": False, "error": "no valid annotation shapes supplied"}, indent=2)
        res = await agent.execute_lines(lines, mode=Mode.GUIDE)
        if overlay is not None and overlay.problem:
            return json.dumps({"ok": False, "error": overlay.problem}, indent=2)
        return json.dumps(
            {"ok": res.ok, "drawn": len(lines), "steps": res.steps_executed},
            indent=2,
        )

    @mcp.tool()
    async def skydive_decide(question: str, target_description: str = "") -> str:
        """Ask Skydive's risk decider whether a planned desktop action is irreversible or sensitive."""
        frame = agent.capturer.latest()
        dec = await agent.decider.assess_risk(question, target_desc=target_description, frame=frame)
        return json.dumps(
            {
                "risky": dec.value,
                "score": dec.score,
                "reason": dec.reason,
                "latency_ms": round(dec.latency_ms, 1),
            },
            indent=2,
        )

    @mcp.tool()
    async def skydive_set_mode(mode: str) -> str:
        """Switch Skydive operating mode: 'dry-run' (safe default), 'background' (AT-SPI2), 'drive', or 'guide'."""
        nonlocal current_mode
        current_mode = Mode.parse(mode)
        return json.dumps({"mode": current_mode.value})

    @mcp.tool()
    async def skydive_stop() -> str:
        """Trigger emergency KillSwitch, stop running tasks, and release all held keys/mouse buttons."""
        agent.killswitch.trigger("Stopped via MCP skydive_stop")
        return json.dumps({"stopped": True})

    return mcp


def run_mcp_stdio(config: Config | None = None, *, fake: bool = False) -> None:
    server = create_mcp_server(config, fake=fake)
    server.run(transport="stdio")
