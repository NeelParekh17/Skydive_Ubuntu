"""How long Skydive itself takes, without the model: a scripted model answers at once, and a small window notes when
each click, key and scroll really arrives.

    SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/bench_speed.py [out.json]
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

from check import APPROVE, wait_for

from skydive.brain.loop import BrainAgent
from skydive.config import Config
from skydive.providers.fake import FakeProvider
from skydive.types import Mode
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.portal import PortalInput, shared_session

EVENTS = Path(os.environ["HOME"]) / "events.txt"
ROUNDS = int(os.environ.get("ROUNDS", "12"))
TEXT = "The quick brown fox jumps over it"

WINDOW = """
import sys, time, gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk
def note(what):
    with open(sys.argv[1], 'a') as f: f.write('%f %s\\n' % (time.monotonic(), what))
win = Gtk.Window(title='Speed check', default_width=700, default_height=520)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
entry = Gtk.Entry(); entry.get_accessible().set_name('Full name')
entry.connect('changed', lambda e: note('text ' + e.get_text()))
box.add(entry)
count = [0]
label = Gtk.Label(label='Saved 0 times')
def saved(_b):
    count[0] += 1; note('saved'); label.set_text('Saved %d times' % count[0])
for name in ('Save it', 'Open report', 'Print', 'Share', 'Archive', 'Settings'):
    b = Gtk.Button(label=name); box.add(b)
    if name == 'Save it': b.connect('clicked', saved)
box.add(label)
scroll = Gtk.ScrolledWindow(vexpand=True); scroll.add(Gtk.Label(label='\\n'.join('Line %d' % i for i in range(300))))
box.add(scroll)
win.add(box)
win.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
scroll.get_vadjustment().connect('value-changed', lambda a: note('scrolled'))
win.connect('key-press-event', lambda w, e: note('key ' + (Gdk.keyval_name(e.keyval) or '')))
win.connect('destroy', Gtk.main_quit)
win.show_all(); Gtk.main()
"""


class InstantModel(FakeProvider):
    """Answers immediately from a script and notes when it was asked and when each answer left."""

    def __init__(self, lines) -> None:
        super().__init__("demo")
        self.lines, self.asked, self.answered, self.pictures, self.seen = lines, [], [], [], []

    async def stream(self, messages, *, images=(), max_tokens=700):
        self.timing = type(self.timing)()
        self.timing.mark_headers()
        self.asked.append(time.monotonic())
        self.pictures.append(len(images))
        context = messages[-1].content
        self.seen.append(context)
        line = self.lines[min(len(self.asked) - 1, len(self.lines) - 1)]
        if "{" in line:
            line = re.sub(r"\{(.+?)\}", lambda m: number_of(m[1], context), line)
        self.timing.mark_token()
        self.answered.append(time.monotonic())
        yield line + "\n"
        self.timing.mark_done()


def number_of(name: str, context: str) -> str:
    for row in context.splitlines():
        if name in row and (m := re.search(r"#(\d+)", row)):
            return f"#{m[1]}"
    raise RuntimeError(f"{name!r} is not in the list:\n{context[-1500:]}")


def events(since: float) -> list[tuple[float, str]]:
    if not EVENTS.exists():
        return []
    rows = [line.split(" ", 1) for line in EVENTS.read_text().splitlines()]
    return [(float(t), what) for t, what in rows if float(t) >= since]


def first(since: float, what: str) -> float | None:
    hit = wait_for(lambda: next((t for t, w in events(since) if w.startswith(what)), None), 2.0)
    return hit


def stats(values: list[float]) -> dict[str, float]:
    v = sorted(x * 1000 for x in values)
    return {"n": len(v), "median_ms": round(statistics.median(v)), "p95_ms": round(v[round(0.95 * (len(v) - 1))]), "max_ms": round(v[-1])} if v else {"n": 0}


async def model_tasks(tree_first: bool) -> dict:
    """click, type, click again, done: the time between the model's answers belongs to Skydive."""
    cfg = Config(provider="fake:demo", confirmations=False, default_mode="drive", allow_drive_mode=True, tree_first=tree_first, browser_bridge=False)
    got: dict[str, list[float]] = {}
    failed, pictures, turns = [], 0, 0
    for n in range(ROUNDS):
        model = InstantModel(["press {Save it}", f'type {{Full name}} "{TEXT} {n}"', "press {Save it}", 'done "Saved."'])
        agent = BrainAgent(cfg, provider=model)
        t0 = time.monotonic()
        res = await agent.run(f"save the name for customer {n} of the list and check it", mode=Mode.DRIVE)
        t1 = time.monotonic()
        if not res.ok or len(model.asked) < 4:
            failed.append(res.summary)
            continue
        pictures, turns = pictures + sum(map(bool, model.pictures)), turns + len(model.asked)
        for name, value in (
            ("request to first model call", model.asked[0] - t0),
            ("model answer to click arriving", (first(model.answered[0], "saved") or 0) - model.answered[0]),
            ("model answer to text complete", (first(model.answered[1], f"text {TEXT} {n}") or 0) - model.answered[1]),
            ("click turn: answer to next model call", model.asked[1] - model.answered[0]),
            ("typing turn: answer to next model call", model.asked[2] - model.answered[1]),
            ("whole 4-turn task without the model", t1 - t0),
        ):
            if value > 0:
                got.setdefault(name, []).append(value)
    return {**{k: stats(v) for k, v in got.items()}, "failed": failed, "turns": turns, "turns_with_screenshot": pictures}


async def instant(text: str, effect: str) -> dict:
    cfg = Config(provider="fake:demo", confirmations=False, default_mode="drive", allow_drive_mode=True, browser_bridge=False)
    model = InstantModel(['done "The model was asked."'])
    agent = BrainAgent(cfg, provider=model)
    act, full, missed = [], [], []
    for _ in range(ROUNDS):
        t0 = time.monotonic()
        res = await agent.run(text, mode=Mode.DRIVE)
        full.append(time.monotonic() - t0)
        hit = first(t0, effect) if effect else None
        if hit:
            act.append(hit - t0)
        if (effect and not hit) or not res.ok:
            missed.append(res.summary)
        await asyncio.sleep(0.3)
    return {"to_effect": stats(act), "to_finished": stats(full), "missed": missed, "model_asked": len(model.asked)}


async def main() -> int:
    asker = subprocess.Popen(
        ["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
         "check box|_Remember", "push button|Share"]
    )  # fmt: skip
    shared_session().grab()
    asker.kill()
    app = subprocess.Popen(["/usr/bin/python3", "-c", WINDOW, str(EVENTS)])
    try:
        win = wait_for(lambda: next((w for w in list_running_windows() if w.title == "Speed check"), None))
        if win is None:
            print("the test window did not open")
            return 1
        await asyncio.sleep(1)
        out = {"rounds": ROUNDS}
        for name, tree in (("reads the window as a list", True), ("takes a screenshot every turn", False)):
            out[name] = await model_tasks(tree)
            print(name, json.dumps(out[name], indent=1), flush=True)
        PortalInput().move(win.x + win.width // 2, win.y + win.height - 60)  # "scroll down" scrolls under the pointer
        for text, effect in (("press tab", "key Tab"), ("type hello", "text"), ("scroll down", "scrolled"), ("show numbers", "")):
            if text.startswith("type"):
                await BrainAgent(Config(provider="fake:demo", confirmations=False, allow_drive_mode=True, browser_bridge=False),
                                 provider=InstantModel(["focus {Full name}", 'done "Ready."'])).run("get the name field ready for the next customer please", mode=Mode.DRIVE)  # fmt: skip
            out[text] = await instant(text, effect)
            print(text, json.dumps(out[text]), flush=True)
        if len(sys.argv) > 1:
            Path(sys.argv[1]).write_text(json.dumps(out, indent=1))
    finally:
        app.terminate()
        shared_session().close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
