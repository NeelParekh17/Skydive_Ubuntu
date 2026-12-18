"""Local WebSocket Brain Server (`skydive serve`) with optional HMAC-SHA256 owner verification."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from dataclasses import replace
from typing import Any

import websockets

from ..brain.loop import BrainAgent, RunCallbacks
from ..config import Config
from ..types import CompanionState, Mode, TaskStep


def compute_hmac(token: str, nonce: str, role: str) -> str:
    msg = f"{role}:{nonce}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class BrainWebSocketServer:
    """Exposes BrainAgent over ws://127.0.0.1:8765/v1/session for GUI, remote, or scripted clients."""

    def __init__(
        self,
        config: Config,
        *,
        owner_token: str | None = None,
        fake: bool = False,
    ):
        # Other programs connect here, so they must still get risky actions approved
        self.config = config = replace(config, confirmations=True)
        self.owner_token = owner_token or os.environ.get("SKYDIVE_OWNER_TOKEN") or ""
        self.agent = BrainAgent(config, fake=fake)

    async def _handle_client(self, ws) -> None:
        session_ok = False
        pending_confirms: dict[str, asyncio.Future[bool]] = {}
        confirm_seq = 0

        async def send_json(obj: dict[str, Any]) -> None:
            try:
                await ws.send(json.dumps(obj, ensure_ascii=False))
            except Exception:
                pass

        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await send_json({"type": "error", "message": "invalid JSON"})
                continue

            kind = msg.get("type")
            if kind == "session.create":
                nonce = str(msg.get("nonce") or "")
                proof = str(msg.get("owner_proof") or "")
                server_proof = ""
                if self.owner_token:
                    expected = compute_hmac(self.owner_token, nonce, "client")
                    if not nonce or not hmac.compare_digest(proof, expected):
                        await send_json({"type": "error", "message": "owner token verification failed"})
                        await ws.close(code=4003, reason="unauthorized")
                        return
                    server_proof = compute_hmac(self.owner_token, nonce, "server")
                session_ok = True
                await send_json(
                    {
                        "type": "session.created",
                        "platform": "linux",
                        "provider": self.config.provider,
                        "decider": self.config.decider,
                        "hosted_services": self.config.hosted_services(),
                        "owner_proof": server_proof,
                    }
                )
                continue

            if not session_ok:
                await send_json({"type": "error", "message": "send session.create first"})
                continue

            if kind == "confirm.reply":
                cid = str(msg.get("id") or "")
                fut = pending_confirms.pop(cid, None)
                if fut and not fut.done():
                    fut.set_result(bool(msg.get("approved", False)))
                continue

            if kind == "stop":
                self.agent.killswitch.trigger("Stopped via WebSocket client")
                await send_json({"type": "stopped"})
                continue

            if kind == "task.run":
                text = str(msg.get("text") or "").strip()
                mode = Mode.parse(str(msg.get("mode") or self.config.default_mode))
                ev_loop = asyncio.get_running_loop()

                def on_state(
                    state: CompanionState, detail: str, _loop: asyncio.AbstractEventLoop = ev_loop
                ) -> None:
                    _loop.create_task(send_json({"type": "state", "state": state.value, "detail": detail}))

                def on_step(step: TaskStep, _loop: asyncio.AbstractEventLoop = ev_loop) -> None:
                    _loop.create_task(
                        send_json(
                            {
                                "type": "step",
                                "command": step.command,
                                "status": step.status,
                                "detail": step.detail,
                            }
                        )
                    )

                async def on_confirm(
                    cmd, verdict, _loop: asyncio.AbstractEventLoop = ev_loop
                ) -> bool:
                    nonlocal confirm_seq
                    if verdict.dangerous:
                        return False  # sudo, rm -rf, ...: a connected program must not approve these itself
                    confirm_seq += 1
                    cid = f"c-{confirm_seq}"
                    fut: asyncio.Future[bool] = _loop.create_future()
                    pending_confirms[cid] = fut
                    await send_json(
                        {
                            "type": "confirm.request",
                            "id": cid,
                            "command": cmd.describe(),
                            "reason": verdict.reason,
                            "timeout_s": 30,
                        }
                    )
                    try:
                        return await asyncio.wait_for(fut, timeout=30.0)
                    except asyncio.TimeoutError:
                        pending_confirms.pop(cid, None)
                        return False

                cb = RunCallbacks(on_state=on_state, on_step=on_step, on_confirm=on_confirm)
                result = await self.agent.run(text, mode=mode, callbacks=cb)
                await send_json(
                    {
                        "type": "task.result",
                        "ok": result.ok,
                        "summary": result.summary,
                        "instant": result.instant,
                        "turns": result.turns,
                        "steps": result.steps_executed,
                    }
                )

    async def serve_forever(self, host: str | None = None, port: int | None = None) -> None:
        h = host or self.config.brain_host
        p = port or self.config.brain_port
        async with websockets.serve(self._handle_client, h, p):
            print(
                f"Skydive Brain listening on ws://{h}:{p}/v1/session "
                f"(provider={self.config.provider}, decider={self.config.decider})",
                flush=True,
            )
            await asyncio.Future()
