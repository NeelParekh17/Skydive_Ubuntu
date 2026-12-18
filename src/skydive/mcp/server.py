"""MCP server (`skydive mcp`) for Claude Code, Antigravity, Codex, and Cursor.

Exposes Ubuntu screen observation (including live JPEG screenshot via MCP ImageContent +
AT-SPI2 interactive elements), window listing, safe command execution through SafetyGate,
risk decision checks, mode switching, and emergency stop.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent

from ..brain.loop import BrainAgent
from ..config import Config
from ..types import Mode
from ..ubuntu.apps import active_app_name, list_running_windows
from ..ubuntu.env import ensure_ubuntu_session_env


def create_mcp_server(config: Config | None = None, *, fake: bool = False) -> FastMCP:
    if not fake:
        ensure_ubuntu_session_env()
    # Other programs drive this, so risky actions stay blocked even when the user's own app never asks
    cfg = replace(config or Config.load(), confirmations=True)
    agent = BrainAgent(cfg, fake=fake)
    current_mode = Mode.DRY_RUN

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
        if private_app.strip():
            agent.capturer.set_private_app(private_app.strip())
        elif not cfg.private_mode:
            agent.capturer.set_private_app(None)

        frame = agent.capturer.capture(force=True)
        assert frame is not None
        els = agent.atspi.snapshot(app_name=private_app.strip() or (cfg.private_app if cfg.private_mode else ""))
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
    async def skydive_act(commands: list[str], mode: str | None = None) -> str:
        """Execute explicit Skydive command lines validated through SafetyGate.

        Examples:
          ['open "Firefox"']
          ['click 640 360', 'type "ubuntu 24.04"', 'press return']
          ['type #1 "search query"', 'press #2']
          ['scroll 640 360 0 360']
        """
        m = Mode.parse(mode) if mode else current_mode
        res = await agent.execute_lines(commands, mode=m)
        return json.dumps(
            {"ok": res.ok, "mode": m.value, "summary": res.summary, "steps": res.steps_executed},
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
