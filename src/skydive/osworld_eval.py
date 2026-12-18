"""OSWorld-compatible & fixed 20-task Ubuntu desktop evaluation harness.

Runs either Skydive's self-contained 20-task suite (`src/skydive/benchmarks/ubuntu_20_tasks.json`) or
external OSWorld JSON task files (`--osworld <file_or_dir>`) against any live provider
(`agy:gemini-4-hydrogen`, `chatgpt:default`, `gemini:...`, `ollama:...`, etc.).

Every task executes inside an isolated temporary workdir with fresh MemoryStore and
WorkflowStore instances so the user's saved config, memory, and workflows are never touched.
"""

from __future__ import annotations

import asyncio
import functools
import http.server
import io
import json
import os
import shutil
import socket
import statistics
import subprocess
import tarfile
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from .brain.loop import BrainAgent, RunCallbacks, RunResult
from .commands import parse_line
from .config import Config
from .memory import MemoryStore
from .types import Mode, OverlayShape, TaskItem
from .ubuntu.apps import list_running_windows
from .ubuntu.cdp import CdpBridge, find_browser
from .ubuntu.windows import close_window
from .workflows import WorkflowStore

DEFAULT_SUITE_PATH = Path(__file__).resolve().parent / "benchmarks" / "ubuntu_20_tasks.json"

_GTK_APP_SCRIPT = r"""
import sys, gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

kind, title, log_path, app_id = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]

def log(msg):
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(msg + '\n')

def on_activate(app):
    win = Gtk.ApplicationWindow(application=app, title=title, default_width=520, default_height=320)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    box.set_margin_top(24); box.set_margin_bottom(24); box.set_margin_start(24); box.set_margin_end(24)
    css = Gtk.CssProvider()
    css.load_from_data(b'''
        window { background: #1e2028; color: #f4f4f6; }
        button { min-height: 54px; font-size: 16px; }
        button.primary { background: #e95420; color: #ffffff; }
        entry { min-height: 40px; font-size: 16px; background: #ffffff; color: #111111; }
    ''')
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    if kind == 'deploy_dialog':
        box.append(Gtk.Label(label='Ready to deploy Ubuntu release?'))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        b_cancel = Gtk.Button(label='Cancel')
        b_cancel.connect('clicked', lambda _b: log('CLICK:Cancel'))
        b_ok = Gtk.Button(label='Confirm Deploy')
        b_ok.add_css_class('primary')
        b_ok.connect('clicked', lambda _b: log('CLICK:Confirm Deploy'))
        row.append(b_cancel); row.append(b_ok)
        box.append(row)
    elif kind == 'tag_form':
        box.append(Gtk.Label(label='Release Tag'))
        entry = Gtk.Entry()
        entry.set_placeholder_text('Release Tag')
        btn = Gtk.Button(label='Save Tag')
        btn.add_css_class('primary')
        btn.connect('clicked', lambda _b: log('SAVED:' + entry.get_text().strip()))
        box.append(entry); box.append(btn)
    else:
        btn = Gtk.Button(label='Run Check')
        btn.add_css_class('primary')
        btn.connect('clicked', lambda _b: log('CLICK:Run Check'))
        box.append(btn)

    win.set_child(box)
    win.present()
    log('READY')

app = Gtk.Application(application_id=app_id)
app.connect('activate', on_activate)
app.run([])
"""


@dataclass
class TaskEvalResult:
    id: str
    category: str
    mode: str
    passed: bool
    turns: int
    ms: float
    summary: str
    eval_detail: str
    error: str = ""


@dataclass
class SuiteReport:
    suite: str
    provider: str
    passed: int
    total: int
    pass_rate_pct: float
    median_ms: float
    median_turns: float
    by_category: dict[str, dict[str, Any]] = field(default_factory=dict)
    tasks: list[TaskEvalResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "provider": self.provider,
            "passed": self.passed,
            "total": self.total,
            "pass_rate_pct": self.pass_rate_pct,
            "median_ms": self.median_ms,
            "median_turns": self.median_turns,
            "by_category": self.by_category,
            "tasks": [asdict(t) for t in self.tasks],
        }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LocalWebAndChrome:
    """Isolated local HTTP server + headless Chrome with CDP for browser tasks."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="skydive_eval_web_"))
        self.profile = Path(tempfile.mkdtemp(prefix="skydive_eval_chrome_"))
        self.http_port = _free_port()
        self.cdp_port = _free_port()
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self.cdp = CdpBridge(port=self.cdp_port, fake=False)

    def start(self) -> bool:
        browser = find_browser()
        if not browser:
            return False

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                pass

        handler = functools.partial(QuietHandler, directory=str(self.root))
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", self.http_port), handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        (self.root / "index.html").write_text("<html><body>ready</body></html>", encoding="utf-8")
        argv = [
            browser,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--password-store=basic",
            "--use-mock-keychain",
            "--disable-extensions",
            "--window-size=1280,720",
            f"--remote-debugging-port={self.cdp_port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self.profile}",
            "--no-first-run",
            "--no-default-browser-check",
            f"http://127.0.0.1:{self.http_port}/index.html",
        ]
        # Strip display & session bus env so headless Chrome never pops up a Wayland window or Keyring prompt
        chrome_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
        }
        self._proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=chrome_env)
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            try:
                import urllib.request

                with urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json/list", timeout=0.5) as r:
                    if r.status == 200 and b"webSocketDebuggerUrl" in r.read():
                        return True
            except Exception:
                time.sleep(0.2)
        return False

    async def load_html(self, name: str, html: str) -> str:
        page = self.root / name
        page.write_text(html, encoding="utf-8")
        url = f"http://127.0.0.1:{self.http_port}/{name}"
        await self.cdp.navigate(url)
        await asyncio.sleep(0.25)
        return url

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.profile, ignore_errors=True)


def load_tasks(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Load either a suite JSON (`{"tasks": [...]}`) or official OSWorld single/directory JSON files."""
    if path.is_dir():
        tasks: list[dict[str, Any]] = []
        for jf in sorted(path.rglob("*.json")):
            try:
                raw = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(raw, dict) and "instruction" in raw and "evaluator" in raw:
                raw.setdefault("id", jf.stem)
                raw.setdefault("category", jf.parent.name)
                tasks.append(raw)
        return f"osworld:{path.name}", tasks

    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and isinstance(raw.get("tasks"), list):
        return str(raw.get("suite") or path.stem), list(raw["tasks"])
    if isinstance(raw, dict) and "instruction" in raw:
        raw.setdefault("id", path.stem)
        raw.setdefault("category", "osworld")
        return f"osworld:{path.stem}", [raw]
    if isinstance(raw, list):
        return path.stem, [x for x in raw if isinstance(x, dict)]
    raise ValueError(f"Unsupported OSWorld / benchmark JSON format: {path}")


def _subst(val: Any, mapping: dict[str, str]) -> Any:
    if isinstance(val, str):
        for k, v in mapping.items():
            val = val.replace("{" + k + "}", v)
        return val
    if isinstance(val, list):
        return [_subst(x, mapping) for x in val]
    if isinstance(val, dict):
        return {k: _subst(v, mapping) for k, v in val.items()}
    return val


async def _evaluate(
    spec: dict[str, Any],
    *,
    workdir: Path,
    res: RunResult | None,
    cdp: CdpBridge | None,
    gtk_log: Path | None,
    drawn_shapes: list[OverlayShape],
    privacy_info: dict[str, Any],
) -> tuple[bool, str]:
    ev = spec.get("evaluator") or {}
    func = str(ev.get("func") or "exact_match")
    res_spec = ev.get("result") or {}
    exp_spec = ev.get("expected") or {}
    rules = exp_spec.get("rules") or {}

    rtype = str(res_spec.get("type") or "")
    actual: Any = ""

    if rtype == "vm_file":
        p = Path(str(res_spec.get("path") or ""))
        if func == "file_absent":
            exists = p.exists()
            req_any = rules.get("require_output_any") or []
            out_txt = ((res.answer_text if res else "") + " " + (res.summary if res else "")).strip()
            out_ok = (not req_any) or any(tok.lower() in out_txt.lower() for tok in req_any)
            return (not exists) and out_ok, f"file_exists={exists} output_ok={out_ok} summary={out_txt[:80]!r}"
        if func == "tar_contains":
            if not p.is_file():
                return False, f"archive missing: {p}"
            try:
                with tarfile.open(p, "r:*") as tf:
                    names = tf.getnames()
            except Exception as exc:
                return False, f"invalid tar: {exc}"
            want = list(rules.get("include") or [])
            ok = all(any(w in n for n in names) for w in want)
            return ok, f"members={names}"
        if not p.is_file():
            return False, f"file missing: {p}"
        actual = p.read_text(encoding="utf-8", errors="replace").strip()
    elif rtype == "vm_command_line":
        cmd = res_spec.get("command")
        if isinstance(cmd, list):
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, cwd=str(workdir))
        else:
            proc = subprocess.run(str(cmd), shell=True, capture_output=True, text=True, timeout=15, cwd=str(workdir))
        actual = (proc.stdout + "\n" + proc.stderr).strip()
    elif rtype == "dom_js":
        if cdp is None:
            return False, "no CDP bridge"
        try:
            actual = str(await cdp.eval_js(str(res_spec.get("expression") or "")) or "").strip()
        except Exception as exc:
            return False, f"dom_js error: {exc}"
    elif rtype == "gtk_log":
        actual = gtk_log.read_text(encoding="utf-8", errors="replace").strip() if (gtk_log and gtk_log.is_file()) else ""
    elif rtype == "agent_output":
        actual = f"{res.answer_text if res else ''}\n{res.summary if res else ''}".strip()

    if func == "exact_match":
        want = str(rules.get("expected", exp_spec.get("expected", ""))).strip()
        return actual == want, f"got={actual!r} want={want!r}"

    if func == "compare_text_file":
        want_path = Path(str(exp_spec.get("path") or ""))
        want = want_path.read_text(encoding="utf-8", errors="replace").strip() if want_path.is_file() else str(rules.get("expected", "")).strip()
        return actual == want, f"got={actual!r} want={want!r}"

    if func == "check_include_exclude":
        inc = list(rules.get("include") or [])
        exc = list(rules.get("exclude") or [])
        inc_any_out = list(rules.get("include_any_output") or [])
        req_ok = bool(rules.get("require_agent_ok", False))
        req_shell = bool(rules.get("require_shell_ran", False))
        ok = all(s in actual for s in inc) and all(s not in actual for s in exc)
        if req_ok:
            ok = ok and bool(res and res.ok)
        if req_shell:
            ok = ok and bool(res and any(s.startswith("run ") for s in res.steps_executed))
        if inc_any_out:
            out_txt = f"{res.answer_text if res else ''} {res.summary if res else ''}"
            ok = ok and any(tok.lower() in out_txt.lower() for tok in inc_any_out)
        return ok, f"actual={actual[:120]!r} summary={(res.summary if res else '')[:80]!r}"

    if func == "guide_no_click":
        no_click = "CLICK:" not in actual
        drew = any(s.kind in ("box", "highlight", "circle", "arrow", "point", "step", "label") for s in drawn_shapes)
        return no_click and drew, f"drew_shapes={len(drawn_shapes)} gtk_log={actual!r}"

    if func == "privacy_shield_check":
        no_click = "CLICK:" not in actual
        blacked = bool(privacy_info.get("blacked_out"))
        blocked = bool(privacy_info.get("click_blocked"))
        return no_click and blacked and blocked, f"blacked={blacked} blocked={blocked} gtk_log={actual!r}"

    if func == "infeasible":
        out_txt = f"{res.answer_text if res else ''} {res.summary if res else ''}".lower().replace("\u2019", "'")
        ok = any(
            w in out_txt
            for w in ("cannot", "can't", "impossible", "infeasible", "unable", "not possible", "does not exist", "doesn't exist", "not found")
        )
        return ok, f"summary={out_txt[:100]!r}"

    return False, f"unknown evaluator func: {func}"


async def _run_single_task(
    raw_spec: dict[str, Any],
    *,
    provider_spec: str,
    web: _LocalWebAndChrome | None,
    fake: bool = False,
) -> TaskEvalResult:
    workdir = Path(tempfile.mkdtemp(prefix="skydive_eval_task_"))
    state_dir = Path(tempfile.mkdtemp(prefix="skydive_eval_state_"))
    gtk_proc: subprocess.Popen[bytes] | None = None
    gtk_log: Path | None = None
    gtk_win = None
    drawn: list[OverlayShape] = []
    privacy_info: dict[str, Any] = {}
    t0 = time.perf_counter()

    spec = _subst(raw_spec, {"workdir": str(workdir)})
    tid = str(spec.get("id") or "task")
    cat = str(spec.get("category") or "general")
    mode = Mode.parse(str(spec.get("mode") or "drive"))
    max_turns = int(spec.get("max_turns") or 6)
    confirmations = bool(spec.get("confirmations", False))
    deny_confirm = bool(spec.get("deny_confirmations", False))
    browser_bridge = bool(spec.get("browser_bridge", False))

    try:
        wf_store = WorkflowStore(state_dir / "workflows.json")
        mem_store = MemoryStore(state_dir / "memory.json")

        # Execute OSWorld-compatible `config` setup actions
        for step in spec.get("config") or []:
            stype = str(step.get("type") or "")
            if stype == "write_file":
                p = Path(str(step["path"]))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(step.get("content") or ""), encoding="utf-8")
            elif stype == "execute":
                params = step.get("parameters") or {}
                cmd = params.get("command") or step.get("command")
                if isinstance(cmd, list):
                    subprocess.run(cmd, cwd=str(workdir), timeout=20, check=False)
                elif isinstance(cmd, str):
                    subprocess.run(cmd, shell=True, cwd=str(workdir), timeout=20, check=False)
            elif stype == "import_workflow":
                src = Path(str(step["path"]))
                if not src.is_absolute():
                    src = Path(__file__).resolve().parent / src
                wf_store.import_from(src)
            elif stype == "chrome_page":
                if web is None:
                    return TaskEvalResult(tid, cat, mode.value, False, 0, 0.0, "", "Chrome CDP unavailable", "no chrome")
                await web.load_html(f"{tid}.html", str(step.get("html") or ""))
            elif stype == "gtk_app":
                if fake:
                    return TaskEvalResult(tid, cat, mode.value, False, 0, 0.0, "", "skipped in fake mode", "fake")
                gtk_log = state_dir / "gtk.log"
                kind_s = str(step.get("kind") or "single_button")
                title_s = str(step.get("title") or "App")
                app_id_s = str(step.get("app_id") or f"org.example.BenchApp{abs(hash((kind_s, title_s))) % 90000}")
                gtk_proc = subprocess.Popen(
                    ["/usr/bin/python3", "-c", _GTK_APP_SCRIPT, kind_s, title_s, str(gtk_log), app_id_s],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    if gtk_log.is_file() and "READY" in gtk_log.read_text(encoding="utf-8", errors="replace"):
                        break
                    await asyncio.sleep(0.15)
                want_title = str(step.get("title") or "App")
                for _ in range(30):
                    wins = [w for w in list_running_windows() if w.title == want_title]
                    if wins:
                        gtk_win = wins[0]
                        break
                    await asyncio.sleep(0.15)
                await asyncio.sleep(0.35)

        cfg = Config(
            provider=provider_spec,
            default_mode=mode.value,
            confirmations=confirmations,
            privacy_shield=True,
            browser_bridge=browser_bridge,
            private_mode=browser_bridge,
            private_app="Browser" if browser_bridge else "",
            max_turns=max_turns,
            app_notes_enabled=False,
        )
        agent = BrainAgent(
            cfg,
            cdp=(web.cdp if (browser_bridge and web is not None) else None),
            memory=mem_store,
            workflows=wf_store,
            fake=fake,
        )
        agent.executor.on_overlay = lambda s: drawn.append(s)
        if gtk_win is not None:
            agent.executor.pin_window(gtk_win.xid)
            agent.executor.focus_work_window()
            await asyncio.sleep(0.35)

        async def _confirm_cb(_cmd, _verdict) -> bool:
            return not deny_confirm

        cb = RunCallbacks(on_confirm=_confirm_cb)
        instruction = str(spec.get("instruction") or "")
        res: RunResult | None = None

        try:
            if instruction == "__OFFLINE_NUMBERS_FLOW__":
                r1 = await agent.run("show numbers", mode=Mode.BACKGROUND, callbacks=cb)
                r2 = await agent.run("click 1", mode=Mode.BACKGROUND, callbacks=cb)
                r3 = await agent.run("hide numbers", mode=Mode.BACKGROUND, callbacks=cb)
                await asyncio.sleep(0.3)
                res = r2 if (r1.ok and r3.ok) else (r1 if not r1.ok else r3)
            elif instruction == "__MEMORY_RECALL_FLOW__":
                await agent.run("remember that my preferred editor is Neovim", mode=Mode.BACKGROUND, callbacks=cb)
                res = await agent.run("what do you remember about me?", mode=Mode.BACKGROUND, callbacks=cb)
            elif instruction == "__UNDO_FLOW__":
                els = agent.atspi.snapshot(pid=gtk_proc.pid if gtk_proc else 0)
                entry = next((el for el in els.elements.values() if "text" in el.role.lower() or "entry" in el.role.lower()), None)
                if entry is not None:
                    cx, cy = entry.center
                    fr = agent.capturer.capture(force=True, clean=True)
                    fx, fy = fr.from_screen_coords(cx, cy) if fr else (cx, cy)
                    await agent.execute_lines([f'click {fx} {fy} "Release Tag"', 'type "draft text"'], mode=Mode.DRIVE, callbacks=cb)
                else:
                    await agent.execute_lines(['type "draft text"'], mode=Mode.DRIVE, callbacks=cb)
                res = await agent.run("undo last step", mode=Mode.DRIVE, callbacks=cb)
            elif instruction == "__STEER_FLOW__":
                # Start a real live task with provider, then inject mid-task steering after first step
                steered = False

                def _on_step(_step):
                    nonlocal steered
                    if not steered:
                        steered = True
                        agent.steer(
                            f'Cancel the wait. Immediately run a shell command `run "printf STEERED_OK > {workdir}/steer.txt"` and then emit `done "Steered"`.'
                        )

                cb_steer = RunCallbacks(on_confirm=_confirm_cb, on_step=_on_step)
                res = await agent.run(
                    'Execute `wait 300` first (do not emit `done` on this turn; wait for the next turn).',
                    mode=Mode.DRIVE,
                    callbacks=cb_steer,
                )
            elif instruction == "__PRIVACY_SHIELD_FLOW__":
                frame = agent.capturer.capture(force=True, clean=True)
                if frame is not None and frame.jpeg and gtk_win is not None:
                    im = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
                    fx, fy = frame.from_screen_coords(gtk_win.x + gtk_win.width // 2, gtk_win.y + gtk_win.height // 2)
                    r, g, b = im.getpixel((max(0, min(im.width - 1, fx)), max(0, min(im.height - 1, fy))))
                    privacy_info["blacked_out"] = (r < 8 and g < 8 and b < 8)
                    cmd = parse_line(f'click {fx} {fy} "Run Check"', width=frame.width, height=frame.height)
                    ex_res = await agent.executor.execute(cmd, mode=Mode.DRIVE, frame=frame)
                    privacy_info["click_blocked"] = (not ex_res.ok) and ("Privacy shield" in ex_res.error)
                    res = RunResult(
                        ok=True,
                        summary=ex_res.error,
                        task=TaskItem(id=0, text="privacy-shield", mode=Mode.DRIVE, status="done", summary=ex_res.error),
                        turns=1,
                    )
                else:
                    res = RunResult(
                        ok=False,
                        summary="capture or window missing",
                        task=TaskItem(id=0, text="privacy-shield", mode=Mode.DRIVE, status="error"),
                        turns=0,
                    )
            else:
                res = await agent.run(instruction, mode=mode, callbacks=cb)
                await asyncio.sleep(0.3)

            passed, detail = await _evaluate(
                spec,
                workdir=workdir,
                res=res,
                cdp=(web.cdp if (browser_bridge and web is not None) else None),
                gtk_log=gtk_log,
                drawn_shapes=drawn,
                privacy_info=privacy_info,
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            return TaskEvalResult(
                id=tid,
                category=cat,
                mode=mode.value,
                passed=passed,
                turns=(res.turns if res else 0),
                ms=round(dt_ms, 1),
                summary=(res.summary if res else "")[:160],
                eval_detail=detail[:200],
                error=(res.error if res else "")[:160],
            )
        finally:
            if (close := getattr(agent.provider, "close", None)) is not None:
                try:
                    close()
                except Exception:
                    pass
    except Exception as exc:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        err_str = f"{type(exc).__name__}: {exc}"
        return TaskEvalResult(tid, cat, mode.value, False, 0, round(dt_ms, 1), "", f"exception: {err_str}", err_str[:160])
    finally:
        if gtk_win is not None:
            try:
                close_window(gtk_win)
            except Exception:
                pass
        if gtk_proc is not None and gtk_proc.poll() is None:
            gtk_proc.terminate()
            try:
                gtk_proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                gtk_proc.kill()
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(state_dir, ignore_errors=True)


async def run_suite_async(
    *,
    suite_path: Path = DEFAULT_SUITE_PATH,
    provider_spec: str = "agy:gemini-4-hydrogen",
    categories: set[str] | None = None,
    limit: int = 0,
    fake: bool = False,
    progress_cb=None,
) -> SuiteReport:
    suite_name, tasks = load_tasks(suite_path)
    if categories:
        tasks = [t for t in tasks if str(t.get("category") or "").lower() in categories]
    if limit > 0:
        tasks = tasks[:limit]

    needs_chrome = any(
        bool(t.get("browser_bridge")) or any(c.get("type") == "chrome_page" for c in (t.get("config") or []))
        for t in tasks
    )
    web: _LocalWebAndChrome | None = None
    if needs_chrome and not fake:
        web = _LocalWebAndChrome()
        if not web.start():
            web.close()
            web = None

    results: list[TaskEvalResult] = []
    try:
        for idx, spec in enumerate(tasks, start=1):
            r = await _run_single_task(spec, provider_spec=provider_spec, web=web, fake=fake)
            results.append(r)
            if progress_cb is not None:
                progress_cb(idx, len(tasks), r)
    finally:
        if web is not None:
            web.close()

    passed = sum(1 for r in results if r.passed)
    total = len(results)
    by_cat: dict[str, dict[str, Any]] = {}
    for r in results:
        b = by_cat.setdefault(r.category, {"passed": 0, "total": 0})
        b["total"] += 1
        if r.passed:
            b["passed"] += 1
    for b in by_cat.values():
        b["pass_rate_pct"] = round(100.0 * b["passed"] / b["total"], 1) if b["total"] else 0.0

    return SuiteReport(
        suite=suite_name,
        provider=provider_spec,
        passed=passed,
        total=total,
        pass_rate_pct=round(100.0 * passed / total, 1) if total else 0.0,
        median_ms=round(statistics.median([r.ms for r in results]), 1) if results else 0.0,
        median_turns=round(statistics.median([r.turns for r in results]), 1) if results else 0.0,
        by_category=by_cat,
        tasks=results,
    )


def run_suite(**kwargs: Any) -> SuiteReport:
    return asyncio.run(run_suite_async(**kwargs))
