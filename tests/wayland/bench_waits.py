"""How long TuxDive waits around the same steps on web pages, without the model: scripted replies that come at once.
Every step looks at the page first, so one that is taken before the page is there fails.

    SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/bench_waits.py [out.jsonl]
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time

import check_long_tasks as tasks
from check import APPROVE

from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.config import Config
from skydive.providers.fake import FakeProvider
from skydive.types import Mode
from skydive.ubuntu.apps import work_window
from skydive.ubuntu.cdp import CdpBridge
from skydive.ubuntu.portal import shared_session

MODEL_S = float(os.environ.get("MODEL_S", "0"))  # how long the model takes

# One list per turn. @name is the middle of the control with that name
SCRIPTS = {
    "hotel": [
        ["click @Book a room"],
        ["click @Double room", "click @Nights", 'type "3"', "click @Next"],
        ["click @Full name", 'type "Ravi Menon"', "click @Email", 'type "ravi@example.org"', "click @Next"],
        ["click @Confirm booking"],
    ],
    "slow": [["click @Generate report"], ["wait 5000"], ["click @Report code", 'type "CODE"', "click @Archive report"]],
    "shop": [
        ["click @Search products", 'type "lamp"', "click @Search"],
        ["click @Add to cart/2", "click @Search products", "press ctrl+a", 'type "desk"', "click @Search"],
        ["click @Add to cart/2", "click @Cart (1)"],
        ["click @Full name", 'type "Asha Rao"', "click @City", 'type "Pune"', "click @yes", "click @Shipping"],
        ["press down", "press return"],
        ["click @Place order"],
    ],
}


class Script(FakeProvider):
    def __init__(self, turns: list[list[str]], cdp: CdpBridge):
        super().__init__()
        self.turns, self.cdp, self.missing = [*turns, ['done "Finished."']], cdp, ""
        self.coordinate_space = "pixels"

    async def stream(self, messages, *, images=(), max_tokens=700):
        self.timing = type(self.timing)()
        self.timing.mark_headers()
        turn = self.turns[0] if self.turns else ['done "Finished."']
        els = [e for e in (await self.cdp.snapshot(window=work_window())).elements.values()]
        frame = images[0] if images else None
        lines = []
        for line in turn:
            if m := re.fullmatch(r"click @(.+?)(?:/(\d))?", line):
                found = [e for e in els if m[1] in (e.title, "yes" if "terms" in e.title else "")]
                if not found or frame is None:
                    self.missing = self.missing or f"{m[1]} was not there yet"
                    yield f'done "FAILED: {self.missing}"\n'
                    return
                e = found[int(m[2] or 0) if m[2] else 0]
                x, y = frame.from_screen_coords(e.x + (10 if e.role == "check-box" else e.width // 2), e.y + e.height // 2)
                line = f'click {x} {y} "{m[1]}"'
            if "CODE" in line:
                if not (code := await self.cdp.eval_js("code")):  # a real model would see that it is not there yet
                    yield "wait 1000\n"
                    return
                line = line.replace("CODE", str(code))
            lines.append(line)
        await asyncio.sleep(MODEL_S)  # it decides on what it saw before that
        self.turns = self.turns[1:]  # not reached if the reply was not wanted any more
        self.timing.mark_token()
        yield "\n".join(lines) + "\n"


async def main() -> int:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), tasks.Site)
    tasks.PORT = httpd.server_address[1]
    with tasks.socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        tasks.CDP_PORT = s.getsockname()[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    asker = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
                              "check box|_Remember", "push button|Share"])  # fmt: skip
    shared_session().grab()
    asker.kill()
    failed = 0
    for name, turns in SCRIPTS.items():
        _, proc, judge = tasks.TASKS[name]()
        cdp = CdpBridge(port=tasks.CDP_PORT)
        script = Script(turns, cdp)
        cfg = Config(provider="fake:demo", confirmations=False, default_mode="drive", allow_drive_mode=True)
        agent = BrainAgent(cfg, provider=script)
        t0 = time.monotonic()
        cb = RunCallbacks(on_step=lambda s: print("   ", s.status, s.command[:70], "|", s.detail[:90], flush=True),
                          on_log=lambda m: print(f"    ({m[:120]})", flush=True))  # fmt: skip
        res = await agent.run(f"scripted {name}", mode=Mode.DRIVE, callbacks=cb)
        took = time.monotonic() - t0
        await asyncio.sleep(1.2)
        ok, detail = judge()
        failed += not ok
        print(f"=== {name} {'PASS' if ok else 'FAIL'} {took:.2f} s, {res.turns} turns | {script.missing} {detail}", flush=True)
        if len(sys.argv) > 1:
            with open(sys.argv[1], "a") as f:
                f.write(json.dumps({"task": name, "ok": bool(ok), "seconds": round(took, 2), "turns": res.turns}) + "\n")
        proc.terminate()
        await asyncio.sleep(1)
    shared_session().close()
    return failed


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
