"""Long tasks with a real model. Each result is judged by files, form data or app state, not by what the model says.

    SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/check_long_tasks.py agy:gemini-helium [task ...]

    --real-home=$HOME   use the sign-in of the CLI providers from there
    --json=FILE         add one line per task: result, seconds, turns and every step
"""

from __future__ import annotations

import asyncio
import functools
import html
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from check import APPROVE, wait_for

from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.config import Config
from skydive.types import Mode
from skydive.ubuntu.apps import list_running_windows
from skydive.ubuntu.cdp import CdpBridge, find_browser
from skydive.ubuntu.portal import shared_session

HOME = Path(os.environ["HOME"])
DOCS = HOME / "Documents"
ORDERS: list[dict[str, str]] = []
BOOKINGS: list[dict[str, str]] = []
CODES: list[str] = []
CDP_PORT = 9392

SHOP = """<!doctype html><title>Tiny Shop</title><meta charset=utf-8><style>body{font:18px sans-serif;margin:30px}
button,input,select{font-size:18px;padding:8px;margin:6px}.p{border:1px solid #999;padding:10px;margin:8px;width:420px}</style>
<div id=app></div><script>
const goods=[['Desk lamp',24],['Floor lamp',61],['Clip lamp',12],['Oak desk',140],['Glass desk',95],['Chair',48]];
let cart=[],q='';const app=document.getElementById('app');
function list(){document.title='Tiny Shop';app.innerHTML='<h2>Tiny Shop</h2><input id=q placeholder="Search products"><button onclick="q=document.getElementById(\\'q\\').value;list()">Search</button> <button onclick="checkout()">Cart ('+cart.length+')</button>'+
(q?goods.filter(g=>g[0].toLowerCase().includes(q.toLowerCase())).map(g=>'<div class=p>'+g[0]+' — $'+g[1]+' <button onclick="cart.push(\\''+g[0]+'\\');list()">Add to cart</button></div>').join(''):'<p>Search to see products.</p>');document.getElementById('q').value=q}
function checkout(){document.title='Checkout - Tiny Shop';app.innerHTML='<h2>Checkout</h2><p>'+cart.join(', ')+'</p><form method=post action=/order><input name=name placeholder="Full name"><br><input name=city placeholder=City><br><select name=ship aria-label=Shipping><option>Standard<option>Express</select><br><label><input type=checkbox name=terms value=yes>I accept the terms</label><br><input type=hidden name=cart value="'+cart.join('|')+'"><button>Place order</button> <button type=button onclick="list()">Back</button></form>'}
list()</script>"""
INVOICE = """<!doctype html><title>Invoice</title><meta charset=utf-8><body style="font:22px sans-serif;margin:40px"><h1>Invoice INV-7731</h1>
<p>Cable: 18.50</p><p>Adapter: 42.25</p><p>Stand: 109.40</p>"""

# Every page answers late and all have the same title, so only the picture tells that the next one has arrived
SLOW_S = 0.9
WIZARD = ("<!doctype html><title>Hill Hotel</title><meta charset=utf-8><style>body{font:20px sans-serif;margin:40px}"
          "input,select,button{font-size:20px;padding:8px;margin:8px}</style><h1>Hill Hotel</h1>")
STEPS = {
    "/hotel": "<p>Welcome.</p><form action=/hotel/room><button>Book a room</button></form>",
    "/hotel/room": "<h2>Step 1 of 3: room</h2><form action=/hotel/guest><p><label><input type=radio name=room value=single>Single room</label>"
    "<p><label><input type=radio name=room value=double>Double room</label><p><label>Nights <input name=nights size=4></label><p><button>Next</button></form>",
    "/hotel/guest": "<h2>Step 2 of 3: guest</h2><form action=/hotel/check>{keep}<p><label>Full name <input name=name></label>"
    "<p><label>Email <input name=email></label><p><button>Next</button></form>",
    "/hotel/check": "<h2>Step 3 of 3: check</h2><p>{shown}</p><form action=/hotel/booked>{keep}<button>Confirm booking</button></form>",
}  # fmt: skip
# "Working" stands still for three seconds: a wait that ends at the first quiet moment ends too early
REPORT = """<!doctype html><title>Reports</title><meta charset=utf-8><style>body{font:20px sans-serif;margin:40px}button,input{font-size:20px;padding:8px}</style>
<h1>Reports</h1><button id=g>Generate report</button><p id=o></p><p><label>Report code <input id=c></label> <button id=s>Archive report</button><p id=r></p><script>
let code='';g.onclick=()=>{o.textContent='Working, please wait';code='';setTimeout(()=>{code='RX-'+Math.floor(1000+Math.random()*9000);o.textContent='Report ready. Its code is '+code},3000)};
s.onclick=()=>{const ok=code&&c.value.trim()===code;r.textContent=ok?'Report archived':'Wrong code';fetch('/code?ok='+(ok?1:0))}</script>"""

FORM = """
import gi, json, sys
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk
def start(app):
    win = Gtk.ApplicationWindow(application=app, title='Staff Registration', default_width=560, default_height=600)
    grid = Gtk.Grid(row_spacing=8, column_spacing=12, margin_top=16, margin_start=16, margin_end=16, margin_bottom=16)
    box = {}
    def add(row, name, w):
        label = Gtk.Label(label=name, xalign=0)
        w.update_property([Gtk.AccessibleProperty.LABEL], [name]); w.set_hexpand(True)
        grid.attach(label, 0, row, 1, 1); grid.attach(w, 1, row, 1, 1); box[name] = w
    for i, n in enumerate(['First name', 'Last name', 'Email', 'Phone', 'Street', 'City', 'Postcode']): add(i, n, Gtk.Entry())
    add(7, 'Department', Gtk.DropDown.new_from_strings(['Sales', 'Finance', 'Research', 'Support']))
    add(8, 'Hours per week', Gtk.SpinButton.new_with_range(0, 40, 1))
    add(9, 'Works remotely', Gtk.CheckButton())
    add(10, 'Remarks', Gtk.Entry())
    def save(_b):
        out = {n: (w.get_text() if isinstance(w, Gtk.Entry) else w.get_active() if isinstance(w, Gtk.CheckButton)
               else w.get_value() if isinstance(w, Gtk.SpinButton) else w.get_selected_item().get_string()) for n, w in box.items()}
        json.dump(out, open(sys.argv[1], 'w')); win.set_title('Registration saved')
    b = Gtk.Button(label='Submit registration'); b.connect('clicked', save); grid.attach(b, 1, 11, 1, 1)
    win.set_child(grid); win.present()
app = Gtk.Application(application_id='org.example.Staff'); app.connect('activate', start); app.run([])
"""


class Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a) -> None:
        pass

    def _page(self, text: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/reports":
            return self._page(REPORT)
        if url.path == "/code":
            CODES.append(url.query)
            return self._page("")
        if url.path.startswith("/hotel"):
            got = {k: v[0] for k, v in parse_qs(url.query).items()}
            time.sleep(SLOW_S)
            if url.path == "/hotel/booked":
                BOOKINGS.append(got)
                return self._page(WIZARD + "<h2>Your room is booked</h2>")
            keep = "".join(f'<input type=hidden name={k} value="{html.escape(v)}">' for k, v in got.items())
            shown = ", ".join(html.escape(v) for v in got.values())
            return self._page(WIZARD + STEPS[url.path].replace("{keep}", keep).replace("{shown}", shown))
        self._page(INVOICE if "invoice" in self.path else SHOP)

    def do_POST(self) -> None:
        body = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        ORDERS.append({k: v[0] for k, v in body.items()})
        self._page("<title>Order placed</title><h1>Thank you, order placed</h1>")


def text_of(path: Path) -> str:
    return path.read_text(errors="replace").strip() if path.is_file() else f"({path.name} missing)"


def open_browser(url: str) -> subprocess.Popen:
    proc = subprocess.Popen(
        [find_browser(), f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={HOME}/chrome", "--no-first-run", "--disable-gpu",
         "--no-default-browser-check", "--password-store=basic", "--disable-sync", "--window-size=1100,640", url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    wait_for(lambda: any(w.wm_class.startswith("google-chrome") for w in list_running_windows()), 20)
    time.sleep(2)
    return proc


def t_editor():
    task = (
        "Open Text Editor and write a shopping list with a heading Shopping and below it milk, eggs and bread on separate "
        "lines. Save it from the editor as shopping.txt in my Documents folder, then close the editor."
    )

    def judge():
        lines = [x.strip(" -*•").lower() for x in text_of(DOCS / "shopping.txt").splitlines() if x.strip()]
        open_still = any("Text Editor" in w.title for w in list_running_windows())
        return lines == ["shopping", "milk", "eggs", "bread"] and not open_still, (lines, f"editor open: {open_still}")

    return task, None, judge


def t_report():
    work = HOME / "work"
    work.mkdir(exist_ok=True)
    rows = [("north", 120), ("south", 340), ("east", 75), ("north", 260), ("west", 410), ("east", 90), ("south", 15)]
    (work / "sales.csv").write_text("region,amount\n" + "\n".join(f"{r},{a}" for r, a in rows) + "\n")
    task = (
        "In the folder work in my home there is sales.csv. Make a subfolder report. In it write totals.csv with the total "
        "amount per region, largest first, with the header region,total. Then write summary.txt there with one sentence that "
        "names the best region and its total. Finally pack the report folder into work/report.zip and tell me the best region."
    )

    def judge():
        want = "region,total\nwest,410\nnorth,380\nsouth,355\neast,165"
        got, summary = text_of(work / "report/totals.csv").replace("\r", "").replace(".0\n", "\n").removesuffix(".0"), text_of(work / "report/summary.txt")
        packed = zipfile.is_zipfile(work / "report.zip") and zipfile.ZipFile(work / "report.zip").namelist()
        ok = got == want and "west" in summary.lower() and "410" in summary and packed and any("totals.csv" in n for n in packed)
        return bool(ok), (got, summary, packed)

    return task, None, judge


def t_shop():
    ORDERS.clear()
    proc = open_browser(f"http://127.0.0.1:{PORT}/")
    task = (
        "In the shop that is open in the browser, put the cheapest lamp and the cheapest desk in the cart. Then check out as "
        "Asha Rao from Pune with express shipping, accept the terms and place the order."
    )

    def judge():
        want = {"name": "Asha Rao", "city": "Pune", "ship": "Express", "terms": "yes"}
        ok = len(ORDERS) == 1 and all(ORDERS[0].get(k) == v for k, v in want.items())
        return ok and sorted(ORDERS[0]["cart"].split("|")) == ["Clip lamp", "Glass desk"], ORDERS

    return task, proc, judge


def t_invoice():
    proc = open_browser(f"http://127.0.0.1:{PORT}/invoice")
    task = (
        "Read the invoice that is open in the browser. Add up its prices with the Calculator app. Then write one line in Text "
        "Editor with the invoice number and the total, and save it as invoice.txt in my Documents folder."
    )

    def judge():
        got = text_of(DOCS / "invoice.txt")
        return "INV-7731" in got and "170.15" in got, got

    return task, proc, judge


def t_files():
    for n in ("old1.txt", "old2.txt", "keep.txt"):
        (DOCS / n).write_text(n)
    task = (
        "With the Files app, make a new folder called Archive inside Documents and move old1.txt and old2.txt into it. "
        "Leave keep.txt where it is."
    )

    def judge():
        inside = sorted(p.name for p in (DOCS / "Archive").glob("*"))
        return inside == ["old1.txt", "old2.txt"] and (DOCS / "keep.txt").exists() and not (DOCS / "old1.txt").exists(), inside

    return task, None, judge


def t_form():
    out = HOME / "staff.json"
    proc = subprocess.Popen(["/usr/bin/python3", "-c", FORM, str(out)])
    wait_for(lambda: any(w.title == "Staff Registration" for w in list_running_windows()))
    want = {
        "First name": "Maya", "Last name": "Iyer", "Email": "maya.iyer@example.org", "Phone": "020 555 0142", "Street": "14 Hill Road",
        "City": "Nashik", "Postcode": "422001", "Department": "Research", "Hours per week": 32.0, "Works remotely": True,
        "Remarks": "Starts in March",
    }  # fmt: skip
    task = (
        "Fill in the staff registration window: Maya Iyer, email maya.iyer@example.org, phone 020 555 0142, lives at 14 Hill Road "
        "in Nashik, postcode 422001. She joins Research for 32 hours per week and works remotely. Remarks: starts in March. "
        "Then submit the registration."
    )

    def judge():
        got = json.loads(out.read_text()) if out.exists() else {}
        wrong = {k: got.get(k) for k, v in want.items() if str(got.get(k)).rstrip(".").lower() != str(v).lower()}
        return bool(got) and not wrong, wrong or "all 11 fields right"

    return task, proc, judge


def t_hotel():
    BOOKINGS.clear()
    proc = open_browser(f"http://127.0.0.1:{PORT}/hotel")
    task = "On the hotel page in the browser, book a double room for 3 nights for Ravi Menon, email ravi@example.org, and confirm the booking."

    def judge():
        return BOOKINGS == [{"room": "double", "nights": "3", "name": "Ravi Menon", "email": "ravi@example.org"}], BOOKINGS

    return task, proc, judge


def t_slow():
    CODES.clear()
    proc = open_browser(f"http://127.0.0.1:{PORT}/reports")
    task = "On the Reports page in the browser, generate a report. When it is ready, type its code into the Report code field and archive the report."

    def judge():
        return CODES == ["ok=1"], CODES

    return task, proc, judge


TASKS = {"hotel": t_hotel, "slow": t_slow, "form": t_form, "report": t_report, "editor": t_editor, "shop": t_shop, "invoice": t_invoice, "files": t_files}


async def main() -> int:
    global PORT, CDP_PORT
    if real := next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--real-home=")), ""):
        # The sign-in of the CLI providers; run.sh deletes this link afterwards, not what it points to
        for sub in (".gemini", ".codex"):
            if (Path(real) / sub).is_dir() and not (HOME / sub).exists():
                (HOME / sub).symlink_to(Path(real) / sub)
        # `agy` keeps its sign-in in the desktop's keyring, so it alone runs with the real home and session bus
        tools = HOME / "real-bin"
        tools.mkdir()
        bus = f"/run/user/{os.getuid()}"
        (tools / "agy").write_text(
            f'#!/bin/sh\nexec env HOME="{real}" XDG_RUNTIME_DIR="{bus}" DBUS_SESSION_BUS_ADDRESS="unix:path={bus}/bus" '
            f'"{real}/.local/bin/agy" "$@"\n'
        )
        (tools / "agy").chmod(0o755)
        os.environ["PATH"] = f"{tools}:{real}/.local/bin:{os.environ['PATH']}"
    out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--json=")), "")
    with socket.socket() as s:  # several of these sessions may run side by side
        s.bind(("127.0.0.1", 0))
        CDP_PORT = s.getsockname()[1]
    spec, only = sys.argv[1], [a for a in sys.argv[2:] if a in TASKS]
    bridge = "--bridge" in sys.argv
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Site))
    PORT = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    asker = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
                              "check box|_Remember", "push button|Share"])  # fmt: skip
    shared_session().grab()
    asker.kill()
    DOCS.mkdir(exist_ok=True)
    os.chdir(DOCS)  # apps started here save into their working folder, which must not be the repository
    (HOME / ".config/user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Documents"\n')
    cfg = Config(provider=spec, confirmations=False, default_mode="drive", allow_drive_mode=True, max_turns=40, max_seconds=300.0,
                 browser_bridge=bridge)  # fmt: skip
    failed = 0
    for name in only or TASKS:
        agent = BrainAgent(cfg, cdp=CdpBridge(port=CDP_PORT))
        task, proc, judge = TASKS[name]()
        print(f"\n### {name}: {task}", flush=True)
        if prewarm := getattr(agent.provider, "prewarm", None):  # as the desktop app does when it starts
            await prewarm()
            await asyncio.sleep(5)
        t0 = time.monotonic()
        cb = RunCallbacks(
            on_step=lambda s, t0=t0: print(f"    [{time.monotonic() - t0:5.0f}s] {s.status:9} {s.command[:110]} | {s.detail[:110]!r}", flush=True),
            on_log=lambda m: print(f"    ({m[:200]})", flush=True),
        )
        res = await agent.run(task, mode=Mode.DRIVE, callbacks=cb)
        took = time.monotonic() - t0
        await asyncio.sleep(0.5)
        ok, detail = judge()
        if out:
            log = Path(res.telemetry_path)
            steps = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
            row = {"task": name, "ok": bool(ok), "said_ok": res.ok, "seconds": round(took, 2), "turns": res.turns, "steps": steps}
            with open(out, "a") as f:
                f.write(json.dumps(row) + "\n")
        failed += not ok
        print(
            f"=== {name} [{spec}{' +bridge' if bridge else ''}] {'PASS' if ok else 'FAIL'}: {res.turns} turns, {took:.0f} s, "
            f"model says ok={res.ok} {res.summary[:200]!r} | really: {detail}", flush=True,
        )  # fmt: skip
        shared_session().grab()[0].save(f"{os.environ.get('SHOTS', str(HOME))}/{spec.split(':')[0]}-{name}.png")
        if close := getattr(agent.provider, "close", None):
            close()
        if proc:
            proc.terminate()
        for app in ("gnome-text-editor", "gnome-calculator", "nautilus"):
            for w in list_running_windows():
                if app.split("-")[-1] in w.wm_class.lower().replace("texteditor", "editor"):
                    os.kill(w.pid, 15)
        await asyncio.sleep(1)
    shared_session().close()
    return 1 if failed else 0


PORT = 0
if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
