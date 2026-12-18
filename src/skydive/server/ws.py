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


async def _messages(ws):
    """Incoming messages until the client is gone, however it left."""
    try:
        async for raw in ws:
            yield raw
    except websockets.ConnectionClosed:
        return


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
        self._busy = False

    async def _handle_client(self, ws) -> None:
        session_ok = False
        pending_confirms: dict[str, asyncio.Future[bool]] = {}
        confirm_seq = 0
        running: asyncio.Task[None] | None = None
        outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def send_all() -> None:
            while True:
                obj = await outbox.get()
                try:
                    await ws.send(json.dumps(obj, ensure_ascii=False))
                except Exception:
                    pass
                finally:
                    outbox.task_done()

        def post(obj: dict[str, Any]) -> None:
            outbox.put_nowait(obj)

        async def send_json(obj: dict[str, Any]) -> None:
            post(obj)

        # One sender, so that every message arrives in order: the result of a task after its last step
        sender = asyncio.create_task(send_all())

        async for raw in _messages(ws):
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
                        await outbox.join()
                        sender.cancel()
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

            if kind == "stop":  # an emergency stop: any trusted client may end whatever is running
                self.agent.killswitch.trigger("Stopped via WebSocket client")
                await send_json({"type": "stopped"})
                continue

            if kind == "steer":
                if running is not None and not running.done():
                    self.agent.steer(str(msg.get("text") or ""))
                else:
                    await send_json({"type": "error", "message": "no task is running"})
                continue

            if kind == "task.run":
                if self._busy:
                    await send_json({"type": "error", "message": "a task is already running"})
                    continue
                text = str(msg.get("text") or "").strip()
                mode = Mode.parse(str(msg.get("mode") or self.config.default_mode))
                ev_loop = asyncio.get_running_loop()

                def on_state(
                    state: CompanionState, detail: str, _loop: asyncio.AbstractEventLoop = ev_loop
                ) -> None:
                    _loop.call_soon_threadsafe(post, {"type": "state", "state": state.value, "detail": detail})

                def on_step(step: TaskStep, _loop: asyncio.AbstractEventLoop = ev_loop) -> None:
                    _loop.call_soon_threadsafe(
                        post,
                        {
                            "type": "step",
                            "command": step.command,
                            "status": step.status,
                            "detail": step.detail,
                        },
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
                self._busy = True

                async def run_task(text: str = text, mode: Mode = mode, cb: RunCallbacks = cb) -> None:
                    try:
                        result = await self.agent.run(text, mode=mode, callbacks=cb)
                    except Exception as exc:
                        await send_json({"type": "task.result", "ok": False, "summary": f"{type(exc).__name__}: {exc}"})
                        return
                    finally:
                        self._busy = False
                    await asyncio.sleep(0)  # steps reported just now are queued first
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

                # In the background, so that confirmations, corrections and "stop" are read while it runs
                running = asyncio.create_task(run_task())

        if running is not None and not running.done():
            self.agent.killswitch.trigger("The client that started this task has disconnected")
            for fut in pending_confirms.values():
                if not fut.done():
                    fut.set_result(False)
            await running
        sender.cancel()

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
