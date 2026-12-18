"""Live check of Skydive's own features with synthetic requests, judged by what really happened on screen.

No model is needed. Run through run.sh, which starts a separate GNOME session without a monitor:
    SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/check_features.py
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from check import APPROVE, check, wait_for
from PIL import Image

import check as base
from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.config import Config
from skydive.overlay_client import OverlayClient
from skydive.providers.fake import FakeProvider
from skydive.types import Mode
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.cdp import CdpBridge, find_browser
from skydive.ubuntu.portal import shared_session

HOME = Path(os.environ["HOME"])
PAGE = """<!doctype html><title>Shop Test</title><style>body{margin:0;height:3000px;font:20px sans-serif}
*{box-sizing:border-box}.a{position:absolute;width:220px;height:50px}</style>
<button class=a style="left:40px;top:40px" onmousedown="log('real '+event.isTrusted)" onclick="log('buy')">Buy now</button>
<input class=a style="left:40px;top:120px" placeholder="Your name" oninput="log('name='+this.value)">
<select class=a style="left:40px;top:200px" aria-label="Size" onchange="log('size='+this.value)"><option>Small<option>Large</select>
<div class=a style="left:40px;top:280px;border:1px solid" contenteditable=true role=textbox aria-label="Note" oninput="log('note='+this.innerText)">old</div>
<label class=a style="left:300px;top:40px"><input type=checkbox name=terms value=yes>I accept the terms</label>
<button class=a style="left:40px;top:1800px" onclick="log('far')">Far away</button>
<script>window.seen=[];function log(t){seen.push(t)}</script>"""


READ = """
import gi, sys
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi
def walk(n):
    if n is None: return
    t = n.get_text_iface()
    if t: print(Atspi.Text.get_text(t, 0, Atspi.Text.get_character_count(t)))
    for i in range(n.get_child_count()): walk(n.get_child_at_index(i))
d = Atspi.get_desktop(0)
for i in range(d.get_child_count()):
    a = d.get_child_at_index(i)
    if a and a.get_process_id() == int(sys.argv[1]): walk(a)
"""


class Script:
    """Stands in for the model: replies with prepared lines."""

    name, coordinate_space = "script", "pixels"

    def __init__(self, *turns):
        self.turns, self.asked, self.timing = list(turns), [], FakeProvider().timing

    async def stream(self, messages, images=(), max_tokens=0):
        self.asked.append(messages[-1].content)
        for line in (self.turns.pop(0) if self.turns else 'done "end"\n').splitlines(keepends=True):
            yield line
            await asyncio.sleep(0.05)


async def real_apps(agent: BrainAgent) -> None:
    """GNOME's own apps nest deeper and draw shadows, unlike the small test windows."""
    proc = subprocess.Popen(["gnome-calculator"], stderr=subprocess.DEVNULL)
    win = wait_for(lambda: next((w for w in list_running_windows() if w.title == "Calculator"), None))
    await asyncio.sleep(1.2)
    els = agent.atspi.snapshot(pid=proc.pid)
    inside = [e for e in els.elements.values() if win.x <= e.x and e.x + e.width <= win.x + win.width + 2 and win.y <= e.y]
    check("Calculator: every control lies inside its window", len(els) > 25 and len(inside) == len(els), (len(inside), len(els)))
    frame = agent.capturer.capture()
    for name in ("7", "×", "8", "="):
        el = next(e for e in els.elements.values() if e.title == name)
        x, y = frame.from_screen_coords(*el.center)
        res = await agent.execute_lines([f'click {x} {y} "{name}"'], mode=Mode.DRIVE)
        if not res.ok:
            print("   ", res.summary)
        await asyncio.sleep(0.3)
    read = subprocess.run(["/usr/bin/python3", "-c", READ, str(proc.pid)], capture_output=True, text=True).stdout
    check("Calculator: 7 × 8 = with the mouse", "56" in read, read[:80])
    proc.terminate()
    for cmd, want in ((["gnome-text-editor", "--standalone"], "New tab"), (["nautilus", "--new-window"], "Back")):
        proc = subprocess.Popen(cmd, stderr=subprocess.DEVNULL)
        await asyncio.sleep(3.5)
        await agent.run("show numbers", mode=Mode.DRIVE)
        els = agent._numbered_elements
        names = [e.title for e in els.elements.values()] if els else []
        check(f"numbers in {cmd[0]}", want in names, names)
        await agent.run("hide numbers", mode=Mode.DRIVE)
        proc.terminate()
        await asyncio.sleep(0.5)


async def editor(agent: BrainAgent) -> None:
    note = HOME / "note.txt"
    note.write_text("")
    proc = subprocess.Popen(["gnome-text-editor", "--standalone", str(note)], stderr=subprocess.DEVNULL)
    win = wait_for(lambda: next((w for w in list_running_windows() if "note.txt" in w.title), None))
    check("editor opened", win is not None)
    await asyncio.sleep(1)
    res = await agent.run("type hello world", mode=Mode.DRIVE)
    await agent.run("press ctrl+s", mode=Mode.DRIVE)
    await asyncio.sleep(0.6)
    check("instant: type and save", res.instant and note.read_text().strip() == "hello world", repr(note.read_text()))

    await agent.execute_lines(['type " mistake"'], mode=Mode.DRIVE)
    other = subprocess.Popen(["/usr/bin/python3", "-c", base.WINDOW, "4.0", str(base.OUT)])
    wait_for(lambda: any(w.title == "Check 4.0" and w.active for w in list_running_windows()))
    await asyncio.sleep(0.6)
    res = await agent.run("undo last step", mode=Mode.DRIVE)  # while another window is in front
    await asyncio.sleep(0.4)
    front = next((w.title for w in list_running_windows() if w.active), "")
    await agent.run("press ctrl+s", mode=Mode.DRIVE)
    await asyncio.sleep(0.6)
    check("undo goes back to the right window", res.ok and "note.txt" in front, (res.summary, front))
    check("undo removed the text", "mistake" not in note.read_text(), repr(note.read_text()))
    res = await agent.run("undo last step", mode=Mode.DRIVE)
    check("undo refuses after a step that cannot be undone", not res.ok, res.summary)

    res = await agent.execute_lines(['open "note.txt"', 'open "Check 4.0"'], mode=Mode.DRIVE)
    await asyncio.sleep(0.6)
    check("switch window", any(w.title == "Check 4.0" and w.active for w in list_running_windows()), res.summary)
    res = await agent.run("show numbers", mode=Mode.DRIVE)
    els = agent._numbered_elements
    save = next((e for e in els.elements.values() if e.display_name == "Save it"), None) if els else None
    check("numbers shown", res.ok and save is not None, res.summary)
    if save:
        await asyncio.sleep(0.4)
        pic = agent.capturer.grab()
        badge = pic.crop((save.x, save.y - 12, save.x + 24, save.y + 12)).convert("RGB")
        orange = sum(1 for r, g, b in badge.get_flattened_data() if r > 200 and 70 < g < 180 and b < 90)
        if os.environ.get("QT_QPA_PLATFORM") == "xcb":  # native Wayland lets no app put a window above the others
            check("number badge is drawn at its button", orange > 60, orange)
        clean = Image.open(io.BytesIO(agent.capturer.capture().jpeg)).crop((save.x, save.y - 12, save.x + 24, save.y + 12))
        left = sum(1 for r, g, b in clean.convert("RGB").get_flattened_data() if r > 200 and 70 < g < 180 and b < 90)
        check("numbers are not in the model's picture", left < 10, left)
        res = await agent.run(f"click {save.id}", mode=Mode.DRIVE)
        await asyncio.sleep(0.5)
        check("click by number", res.ok and base.OUT.exists() and "clicked" in base.OUT.read_text(), res.summary)
        agent.executor.pin_window(next(w.xid for w in list_running_windows() if "note.txt" in w.title))
        agent.executor.focus_work_window()
        await asyncio.sleep(0.5)
        res = await agent.run("click 1", mode=Mode.DRIVE)
        check("old numbers are refused in another window", not res.ok and "changed" in res.summary, res.summary)
    other.terminate()

    for name, mode in (("dry-run", Mode.DRY_RUN), ("guide", Mode.GUIDE)):
        before = note.read_text()
        await agent.execute_lines(['type "XX"', "press ctrl+s"], mode=mode)
        await asyncio.sleep(0.5)
        check(f"{name} changes nothing", note.read_text() == before)
    agent.config.confirmations = True
    agent.reconfigure(agent.config)
    agent.provider = Script('run "rm -rf ~/precious"\n')
    (HOME / "precious").mkdir(exist_ok=True)
    asked = []

    async def refuse(cmd, verdict):
        asked.append(verdict.reason)
        return False

    await agent.run("tidy up", mode=Mode.DRIVE, callbacks=RunCallbacks(on_confirm=refuse))
    check("a refused question stops the command", bool(asked) and (HOME / "precious").is_dir(), asked)

    agent.provider = Script('wait 1500\nrun "touch ~/wrong"\n', 'run "touch ~/right"\ndone "steered"\n')
    task = asyncio.create_task(agent.run("make the file", mode=Mode.DRIVE, callbacks=RunCallbacks(on_confirm=_yes)))
    await asyncio.sleep(1.2)
    agent.steer("name it right instead")
    res = await task
    check(
        "steering drops the old plan", (HOME / "right").exists() and not (HOME / "wrong").exists(), (res.summary, res.steps_executed)
    )
    check("steering reaches the model", "name it right instead" in agent.provider.asked[-1])
    agent.provider = Script('wait 4000\nrun "touch ~/late"\n')
    task = asyncio.create_task(agent.run("do the long thing", mode=Mode.DRIVE, callbacks=RunCallbacks(on_confirm=_yes)))
    await asyncio.sleep(1.5)
    agent.killswitch.trigger("test")
    t0 = time.monotonic()
    res = await task
    check("stop ends a task at once", not res.ok and time.monotonic() - t0 < 1.5 and not (HOME / "late").exists(), res.summary)
    agent.config.confirmations = False
    agent.reconfigure(agent.config)
    res = await agent.execute_lines(['close "note.txt"'], mode=Mode.DRIVE)
    gone = wait_for(lambda: not any("note.txt" in w.title for w in list_running_windows()), 4)
    check("close window by name", bool(gone), res.summary)
    proc.terminate()


async def _yes(_cmd, _verdict) -> bool:
    return True


async def browser(agent: BrainAgent) -> None:
    binary = find_browser()
    if not binary:
        return
    page = HOME / "shop.html"
    page.write_text(PAGE)
    proc = subprocess.Popen(
        [binary, "--remote-debugging-port=9391", f"--user-data-dir={HOME}/chrome", "--no-first-run", "--disable-gpu",
         "--no-default-browser-check", "--password-store=basic", "--window-size=1000,640", "--disable-sync", page.as_uri()],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        agent.cdp = agent.executor.cdp = CdpBridge(port=9391)
        agent.config.browser_bridge = True
        win = wait_for(lambda: next((w for w in list_running_windows() if w.title.startswith("Shop Test")), None), 20)
        check("browser opened", win is not None, win)
        if win is None:
            return
        await asyncio.sleep(2)
        agent.executor.pin_window(win.xid)
        agent.executor.focus_work_window()

        async def seen():
            return await agent.cdp.eval_js("window.seen")

        table = await agent.cdp.snapshot(window=win, scale=agent.capturer.display_scale())
        by = {e.title: e for e in table.elements.values()}
        check("page controls found", {"Buy now", "Your name", "Size", "Note"} <= set(by) and "Far away" not in by, list(by))
        box = by.get("I accept the terms")
        await agent.execute_lines([f"press #{box.id}"] if box else ["wait 1"], mode=Mode.BACKGROUND, elements=table)
        again = await agent.cdp.snapshot(window=win, scale=agent.capturer.display_scale())
        ticked = next((e.checked for e in again.elements.values() if e.title == "I accept the terms"), None)
        check("a box to tick is named and shows its state", box is not None and box.checked is False and ticked, (box, ticked))
        table, by = again, {e.title: e for e in again.elements.values()}
        frame = agent.capturer.capture()
        x, y = frame.from_screen_coords(*by["Buy now"].center)
        await agent.execute_lines([f'click {x} {y} "Buy now"'], mode=Mode.DRIVE)  # with the real mouse
        await asyncio.sleep(0.4)
        check("a page control's position on screen is right", await seen() == ["real true", "buy"], (await seen(), (x, y)))
        lines = [f'press #{by["Buy now"].id}', f'type #{by["Your name"].id} "Zoë 42"', f'select #{by["Size"].id} "Large"',
                 f'type #{by["Note"].id} "new note"']  # fmt: skip
        res = await agent.execute_lines(lines, mode=Mode.BACKGROUND, elements=table)
        got = await seen()
        check("browser bridge: press, type, select, rich text", res.ok and got[-1] == "note=new note" and "name=Zoë 42" in got
              and "size=Large" in got and got[2:4] == ["real true", "buy"], (res.summary, got))  # fmt: skip
        await agent.cdp.eval_js("scrollTo(0,1700)")
        await asyncio.sleep(0.4)
        low = await agent.cdp.snapshot(window=win)
        far = next(e for e in low.elements.values() if e.title == "Far away")
        ok, err, _ = await agent.cdp.perform(far, "press")
        check("after scrolling, a number means the new control", ok and (await seen())[-1] == "far", (far.id, err, (await seen())[-1]))
        await agent.cdp.eval_js("scrollTo(0,0)")
        res = await agent.run("show numbers", mode=Mode.DRIVE)
        els = agent._numbered_elements
        check("numbers in a page", res.ok and any(e.title == "Buy now" for e in els.elements.values()), res.summary)
        await agent.run("hide numbers", mode=Mode.DRIVE)
        t0 = await agent.cdp.eval_js("scrollY")
        await agent.run("scroll down", mode=Mode.DRIVE)
        await asyncio.sleep(0.8)
        check("instant: scroll down", (await agent.cdp.eval_js("scrollY")) > t0, await agent.cdp.eval_js("scrollY"))
    finally:
        agent.config.browser_bridge = False
        proc.terminate()
        proc.wait(5)


async def mcp() -> None:
    """Talk to `skydive mcp` the way an editor does."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    proc = subprocess.Popen(["/usr/bin/python3", "-c", base.WINDOW, "4.0", str(base.OUT)])
    base.OUT.unlink(missing_ok=True)
    wait_for(lambda: any(w.title == "Check 4.0" for w in list_running_windows()))
    server = StdioServerParameters(command=str(Path(sys.executable).parent / "skydive"), args=["mcp"], env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        seen = await s.call_tool("skydive_observe", {})
        info = json.loads(seen.content[0].text)
        check("MCP observe", len(seen.content) == 2 and any("Save it" in e for e in info["elements"]), info["elements"])
        line = next(e for e in info["elements"] if "Save it" in e)
        res = await s.call_tool("skydive_act", {"commands": [f"press {line.split()[0]}"]})
        check("MCP acts only as a preview by default", not base.OUT.exists(), res.content[0].text[:160])
        res = await s.call_tool(
            "skydive_run_batch", {"mode": "background", "steps": [{"command": f"press {line.split()[0]}"}, {"sleep_ms": 500}]}
        )
        check("MCP batch presses the button", base.OUT.exists() and "clicked" in base.OUT.read_text(), res.content[0].text[:200])
        res = await s.call_tool("skydive_annotate", {"shapes": [{"kind": "box", "x": 700, "y": 400, "w": 200, "h": 120, "label": "here"}]})
        await asyncio.sleep(1)
        area = shared_session().grab()[0].crop((690, 360, 910, 530)).convert("RGB")
        ink = sum(1 for r, g, b in area.get_flattened_data() if r > 200 and 70 < g < 180 and b < 90)
        check("MCP annotate really draws", ink > 200 and json.loads(res.content[0].text)["ok"], (ink, res.content[0].text[:120]))
        res = await s.call_tool("skydive_stop", {})
        check("MCP stop", "true" in res.content[0].text)
    proc.terminate()


async def main() -> int:
    asker = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
                              "check box|_Remember", "push button|Share"])  # fmt: skip
    shared_session().grab()
    asker.kill()
    cfg = Config(provider="fake:demo", confirmations=False, default_mode="drive", allow_drive_mode=True, speak_replies=False)
    agent = BrainAgent(cfg, provider=Script())
    overlay = OverlayClient()
    agent.executor.on_overlay = overlay
    agent.capturer.hide_own_windows = overlay.hide
    agent.executor._press_combo_drive(["shift"])
    only = sys.argv[1:]
    for part in [f(agent) for f in (editor, real_apps, browser) if not only or f.__name__ in only]:
        try:
            await part
        except Exception as exc:
            import traceback

            traceback.print_exc(file=sys.stdout)
            check("part ended early", False, repr(exc))
    overlay.close()
    if not only or "mcp" in only:
        await mcp()
    shared_session().close()
    shutil.rmtree(HOME / "chrome", ignore_errors=True)
    print(f"{base.failed} failed")
    return 1 if base.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
