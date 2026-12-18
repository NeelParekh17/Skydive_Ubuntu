"""Unit tests for P0-P3 additions: PrivacyShield, stale-patch guard, grounder, numbers, undo,
mid-task steering, barge-in, coding delegate, CDP bridge, Codex provider, MCP upgrades,
replay export, workflow export/import, benchmark, and GUI widgets.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sys
import textwrap

import pytest
from PIL import Image, ImageDraw

from skydive import coding
from skydive.audio.handsfree import VoiceRouter
from skydive.bench import run_benchmark
from skydive.brain.grounder import locate as ground_locate
from skydive.brain.loop import BrainAgent
from skydive.brain.numbers import parse_numbers
from skydive.brain.undo import UNDO_REQUEST, undo_line
from skydive.commands import Command, parse_line
from skydive.config import Config
from skydive.mcp.server import create_mcp_server, format_mcp_config
from skydive.memory import MemoryStore
from skydive.providers import get_provider
from skydive.providers.codex import CodexProvider
from skydive.providers.fake import FakeProvider
from skydive.safety.gate import SafetyGate
from skydive.safety.shield import PrivacyShield
from skydive.telemetry import Telemetry, export_scrubbed_run
from skydive.types import ElementTable, Frame, Mode, OverlayShape, UIElement
from skydive.ubuntu.apps import RunningWindow
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.cdp import CdpBridge
from skydive.workflows import Workflow, WorkflowStore


def _make_frame(color=(60, 80, 100), box=None) -> tuple[Image.Image, Frame]:
    img = Image.new("RGB", (640, 360), color=color)
    if box is not None:
        ImageDraw.Draw(img).rectangle(box, fill=(230, 230, 230))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    frame = Frame(jpeg=buf.getvalue(), width=640, height=360, screen_width=640, screen_height=360)
    return img, frame


def test_privacy_shield_blacks_out_protected_window_respecting_z_order():
    img = Image.new("RGB", (640, 360), color=(200, 180, 160))
    shield = PrivacyShield(enabled=True, extra="My Bank")
    wins = [
        # Topmost normal window covering half of KeePassXC
        RunningWindow(xid=2, pid=20, app_name="Notes", wm_class="notes", title="Notes", x=200, y=50, width=200, height=200, active=True),
        RunningWindow(xid=1, pid=10, app_name="KeePassXC", wm_class="keepassxc", title="Vault", x=50, y=50, width=250, height=200),
    ]
    out, hidden = shield.black_out(img, (0, 0, 640, 360), wins)
    assert hidden == ["KeePassXC"]
    assert out.getpixel((100, 100)) == (0, 0, 0)  # exposed protected area is blacked out
    assert out.getpixel((250, 100)) == (200, 180, 160)  # area covered by normal window stays intact
    assert shield.protects(RunningWindow(xid=3, pid=30, app_name="Firefox", wm_class="firefox", title="My Bank - Login", x=0, y=0, width=100, height=100))


def test_stale_patch_guard_and_preview_crop():
    img, frame = _make_frame(box=[260, 140, 380, 220])
    assert ScreenCapturer.patch_changed(frame, 320, 180, img, (0, 0, 640, 360)) is False

    shifted = img.copy()
    ImageDraw.Draw(shifted).rectangle([280, 150, 360, 210], fill=(10, 10, 10))
    assert ScreenCapturer.patch_changed(frame, 320, 180, shifted, (0, 0, 640, 360)) is True

    crop_bytes = ScreenCapturer.preview_crop(frame, 320, 180)
    assert len(crop_bytes) > 200
    crop_img = Image.open(io.BytesIO(crop_bytes))
    assert crop_img.width <= 260


@pytest.mark.asyncio
async def test_click_grounder_refines_coordinates():
    _, frame = _make_frame()
    prov = FakeProvider(script=["310 175"])
    pt = await ground_locate(prov, frame, "Submit", 290, 160)
    assert pt == (310, 175)

    prov_none = FakeProvider(script=["none"])
    assert await ground_locate(prov_none, frame, "Submit", 290, 160) is None


def test_numbered_targets_parser_and_offline_show_hide():
    assert parse_numbers("show numbers") == ("show", "")
    assert parse_numbers("hide the numbers") == ("hide", "")
    assert parse_numbers("click 12") == ("act", "press #12")
    assert parse_numbers("double click three") == ("act", "double #3")
    assert parse_numbers("right click 7") == ("act", "click #7 right")
    assert parse_numbers("type hello world into 4") == ("act", 'type #4 "hello world"')
    assert parse_numbers("open Firefox") is None


@pytest.mark.asyncio
async def test_agent_numbered_targets_and_undo():
    els = ElementTable(
        app_name="Notes",
        elements={1: UIElement(id=1, role="button", title="Save", x=50, y=60, width=80, height=30)},
    )
    shapes: list[OverlayShape] = []
    cfg = Config(provider="fake:demo", confirmations=False)
    agent = BrainAgent(cfg, memory=MemoryStore(None), fake=True)
    agent.atspi.snapshot = lambda **_kw: els  # type: ignore[method-assign]
    agent.executor.on_overlay = shapes.append

    r_show = await agent.run("show numbers", mode=Mode.BACKGROUND)
    assert r_show.ok and r_show.instant
    assert any(s.kind == "number" and s.step_num == 1 for s in shapes)

    r_hide = await agent.run("hide numbers", mode=Mode.BACKGROUND)
    assert r_hide.ok and shapes[-1].kind == "clear"

    # Undoable step recording & offline undo
    assert UNDO_REQUEST.match("undo last step")
    cmd_type = parse_line('type "hello"', width=640, height=360)
    assert isinstance(cmd_type, Command) and undo_line(cmd_type) == "press ctrl+z"
    cmd_scroll = parse_line("scroll 100 200 0 120", width=640, height=360)
    assert isinstance(cmd_scroll, Command) and undo_line(cmd_scroll) == "scroll 100 200 0 -120"

    await agent.execute_lines(['type "hello"'], mode=Mode.DRIVE)
    assert agent.can_undo is True
    r_undo = await agent.run("undo last step", mode=Mode.DRIVE)
    assert r_undo.ok and "ctrl+z" in r_undo.summary


@pytest.mark.asyncio
async def test_mid_task_steering_cancels_stale_plan_and_pivots():
    seen_prompts: list[str] = []

    class _SteerProvider:
        name = "fake:steer"
        supports_images = True
        coordinate_space = "pixels"

        def __init__(self):
            from skydive.providers.base import StreamTiming

            self.timing = StreamTiming()
            self.turn = 0

        async def stream(self, messages, *, images=(), max_tokens=700):
            self.turn += 1
            seen_prompts.append(messages[-1].content)
            if self.turn == 1:
                yield 'wait 10\n'
                agent.steer("actually open Calculator instead")
                yield 'open "Firefox"\n'
                yield 'done "Should not finish turn 1"\n'
            else:
                yield 'open "Calculator"\ndone "Opened Calculator."\n'

    cfg = Config(provider="fake:demo", confirmations=False)
    agent = BrainAgent(cfg, provider=_SteerProvider(), memory=MemoryStore(None), fake=True)
    res = await agent.run("inspect the desktop and prepare apps", mode=Mode.DRIVE)
    assert res.ok and "Calculator" in res.summary
    assert len(seen_prompts) == 2
    assert "actually open Calculator instead" in seen_prompts[1]


def test_voice_router_busy_steering():
    r = VoiceRouter()
    assert r.route("Hey Skydive, click the second one", busy=True) == ("steer", "click the second one")
    assert r.route("background chatter", busy=True) == ("ignore", "")
    assert r.route("stop", busy=True) == ("stop", "")


@pytest.mark.asyncio
async def test_coding_delegate_grammar_safety_and_fake_exec():
    line = coding.delegate_line("Ask Claude Code to fix the failing tests in my Skydive Ubuntu project")
    assert line == 'delegate "claude" "fix the failing tests" in "Skydive Ubuntu"'
    cmd = parse_line(line, width=640, height=360)
    assert isinstance(cmd, Command) and cmd.verb == "delegate"

    # Always asks even when confirmations=False
    gate = SafetyGate(confirmations=False)
    verdict = await gate.evaluate(cmd, mode=Mode.DRIVE)
    assert verdict.decision == "confirm" and verdict.dangerous is True
    assert (await gate.evaluate(cmd, mode=Mode.GUIDE)).decision == "deny"

    cfg = Config(provider="fake:demo", confirmations=False)
    agent = BrainAgent(cfg, memory=MemoryStore(None), fake=True)
    # Without approval callback, delegate is safely cancelled
    res_denied = await agent.run("Ask Codex to refactor parser in my Skydive folder", mode=Mode.DRIVE)
    assert not res_denied.ok and "CANCELLED" in res_denied.summary


@pytest.mark.asyncio
async def test_codex_provider_parses_jsonl_and_fallback(tmp_path):
    fake_codex = tmp_path / "codex"
    fake_codex.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            """
            import json, sys
            _ = sys.stdin.read()
            print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
            print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": 'done "ok"'}}))
            print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}}))
            """
        ).lstrip(),
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)
    prov = CodexProvider("default", binary=str(fake_codex))
    _, frame = _make_frame()
    chunks = [c async for c in prov.stream([__import__("skydive.types", fromlist=["Message"]).Message("user", "hi")], images=[frame])]
    assert "".join(chunks) == 'done "ok"'
    assert prov.timing.input_tokens == 12 and prov.timing.output_tokens == 3
    assert isinstance(get_provider("chatgpt:default", Config()), CodexProvider)


@pytest.mark.asyncio
async def test_cdp_bridge_snapshot_and_perform(monkeypatch):
    bridge = CdpBridge(port=9222, fake=False)

    async def _fake_active(_window=None):
        return {"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/page/1"}

    async def _fake_eval(_ws, expr, timeout=3.0):
        if "data-skydive-ref" in expr and "querySelectorAll" in expr:
            return {
                "title": "Ubuntu Docs",
                "url": "https://ubuntu.com",
                "items": [
                    {"ref": "cdp:1", "role": "push-button", "name": "Download", "value": "", "is_password": False, "focused": False, "enabled": True, "x": 10, "y": 20, "w": 90, "h": 32}
                ],
            }
        return {"ok": True}

    monkeypatch.setattr(bridge, "_active_target", _fake_active)
    monkeypatch.setattr(bridge, "_eval", _fake_eval)

    els = await bridge.snapshot()
    assert len(els) == 1 and els.get(1).ref_id == "cdp:1"
    ok, err, stale = await bridge.perform(els.get(1), "press")
    assert ok is True and err == "" and stale is False


@pytest.mark.asyncio
async def test_mcp_new_tools_and_execute_lines_error_status():
    mcp = create_mcp_server(Config(provider="fake:demo"), fake=True)
    # Invalid command must report ok=False now (regression fix for execute_lines)
    res_bad = await mcp.call_tool("skydive_act", {"commands": ["nonsense_verb 1 2"], "mode": "dry-run"})
    assert '"ok": false' in str(res_bad).lower()

    res_act_shot = await mcp.call_tool(
        "skydive_act", {"commands": ['open "Firefox"'], "mode": "dry-run", "screenshot_after": True}
    )
    assert "image/jpeg" in str(res_act_shot)

    res_batch = await mcp.call_tool(
        "skydive_run_batch",
        {"steps": [{"command": 'open "Firefox"'}, {"sleep_ms": 1}, {"command": 'say "hi"'}], "mode": "dry-run"},
    )
    assert '"ok": true' in str(res_batch).lower()

    res_ann = await mcp.call_tool(
        "skydive_annotate",
        {"shapes": [{"kind": "box", "x": 10, "y": 20, "w": 100, "h": 40, "label": "Click here"}]},
    )
    assert '"drawn": 1' in str(res_ann)

    cfg_txt = format_mcp_config("/usr/local/bin/skydive")
    assert "claude mcp add" in cfg_txt and "[mcp_servers.skydive]" in cfg_txt


def test_telemetry_frame_recording_and_scrubbed_export(tmp_path):
    tel = Telemetry(run_id="test1", directory=tmp_path, record_frames=True)
    _, frame = _make_frame()
    rel = tel.save_frame(1, frame.jpeg)
    assert rel and (tmp_path / rel).is_file()
    tel.record("frame", turn=1, frame_file=rel)
    tel.record("start", task="use key sk-1234567890abcdef12345678")

    out = export_scrubbed_run(tel.path, tmp_path / "scrubbed.json")
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "sk-1234567890" not in out.read_text(encoding="utf-8")
    assert all("frame_file" not in r for r in data["records"])


def test_workflow_export_and_import_sanitizes_secrets(tmp_path):
    s1 = WorkflowStore(tmp_path / "w1.json")
    s1.upsert(Workflow(name="Deploy Check", triggers=["deploy check"], steps=["Check git status", "Run pytest"]))
    exp_path = tmp_path / "export.json"
    assert s1.export_to(exp_path) == 1

    # Inject a secret and prompt-injection marker into exported file before importing
    raw = json.loads(exp_path.read_text(encoding="utf-8"))
    raw["workflows"][0]["steps"].append("Use api key sk-secret12345678901234567890")
    exp_path.write_text(json.dumps(raw), encoding="utf-8")

    s2 = WorkflowStore(tmp_path / "w2.json")
    assert s2.import_from(exp_path) == 1
    wf = s2.get("Deploy Check")
    assert wf is not None and len(wf.steps) == 2
    assert all("sk-secret" not in st for st in wf.steps)


def test_benchmark_fake_mode_passes_all():
    rep = run_benchmark(fake=True)
    assert rep["instant_commands"]["matched"] == rep["instant_commands"]["expected"]
    assert rep["command_parser"]["parsed"] == rep["command_parser"]["expected"]
    assert rep["safety_gate"]["passed"] == rep["safety_gate"]["total"]
    assert rep["privacy_and_stale_guard"]["shield_ok"] is True
    assert rep["privacy_and_stale_guard"]["stale_patch_ok"] is True
    assert rep["offline_task_suite"]["passed"] == rep["offline_task_suite"]["total"]


def test_gui_confirm_pill_hover_and_sandbox_and_replay(tmp_path):
    qt_compat = pytest.importorskip("skydive.gui.qt_compat")
    from skydive.gui.overlay import ConfirmationPillWindow
    from skydive.gui.replay import ReplayDialog
    from skydive.gui.sandbox import PracticeSandboxWindow

    app = qt_compat.QtWidgets.QApplication.instance() or qt_compat.QtWidgets.QApplication(["test"])
    assert app is not None

    _, frame = _make_frame()
    preview = ScreenCapturer.preview_crop(frame, 300, 150)
    pill = ConfirmationPillWindow()
    results: list[bool] = []
    pill.ask("click Submit", "sends message", results.append, timeout_s=10, anchor=(300, 150, 40, 20), preview=preview)
    assert pill.waiting is True
    assert not pill.lbl_preview.isHidden()
    pill._paused_hover = True
    before = pill._remaining
    pill._tick()
    assert pill._remaining == before  # paused while hovering
    pill._paused_hover = False
    pill._tick()
    assert pill._remaining == before - 1
    pill.answer(True)
    assert results == [True]
    pill.close()

    emitted: list[OverlayShape] = []
    sb = PracticeSandboxWindow(on_emit_overlay=emitted.append)
    sb.btn_new.click()
    assert "Practice Note #1" in sb.txt_title.text()
    sb.preview_guide_ink()
    assert any(s.kind == "box" for s in emitted)
    sb.close()

    tel = Telemetry(run_id="gui1", directory=tmp_path)
    tel.record("start", task="open Firefox", mode="dry-run", provider="fake:demo")
    dlg = ReplayDialog(directory=tmp_path)
    assert dlg.lst_runs.count() == 1
    dlg.close()


def test_cdp_selector_escaping_for_colon_ref():
    from skydive.types import UIElement
    from skydive.ubuntu.cdp import CdpBridge

    cdp = CdpBridge(port=19999, fake=False)
    cdp._last_ws_url = "ws://127.0.0.1:19999/devtools/page/1"
    captured_expr: list[str] = []

    async def fake_eval(_ws_url: str, expr: str, timeout: float = 3.0):
        captured_expr.append(expr)
        return {"ok": True}

    cdp._eval = fake_eval  # type: ignore[method-assign]
    el = UIElement(id=1, role="push-button", title="Submit", ref_id="cdp:1")
    ok, err, stale = asyncio.run(cdp.perform(el, "press"))
    assert ok is True and err == "" and stale is False
    assert captured_expr and '[data-skydive-ref="' in captured_expr[0] and "CSS.escape(" in captured_expr[0]


def test_recorder_echo_cancel_detection_and_module_lifecycle(monkeypatch):
    from skydive.audio import recorder

    monkeypatch.setattr(recorder.shutil, "which", lambda cmd: "/usr/bin/pactl" if cmd == "pactl" else None)
    monkeypatch.setattr(
        recorder.subprocess,
        "check_output",
        lambda *_a, **_kw: "42\tskydive_aec_src\tPipeWire\ts16le 1ch 16000Hz\tRUNNING\n",
    )
    assert recorder.echo_cancel_source() == "skydive_aec_src"

    calls: list[list[str]] = []

    class _FakeRun:
        def __init__(self, stdout: str = ""):
            self.returncode = 0
            self.stdout = stdout

    def fake_run(argv, **_kw):
        calls.append(list(argv))
        return _FakeRun("99\n" if "load-module" in argv else "")

    monkeypatch.setattr(recorder.subprocess, "run", fake_run)
    monkeypatch.setattr(recorder, "echo_cancel_source", lambda: None)
    mod_id = recorder.load_echo_cancel_module()
    assert mod_id == "99"
    assert any("module-echo-cancel" in c for c in calls)
    recorder.unload_echo_cancel_module("99")
    assert any("unload-module" in c and "99" in c for c in calls)


def test_ensure_ubuntu_session_env_prefers_systemctl(monkeypatch):
    from skydive.ubuntu import env as env_mod

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XAUTHORITY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    monkeypatch.setattr(env_mod.shutil, "which", lambda c: "/usr/bin/systemctl" if c == "systemctl" else None)
    monkeypatch.setattr(
        env_mod.subprocess,
        "check_output",
        lambda *_a, **_kw: "DISPLAY=:1\nXAUTHORITY=/run/user/1000/gdm/Xauthority\nXDG_SESSION_TYPE=x11\n",
    )
    env_mod.ensure_ubuntu_session_env()
    assert env_mod.os.environ["DISPLAY"] == ":1"
    assert env_mod.os.environ["XAUTHORITY"] == "/run/user/1000/gdm/Xauthority"


def test_grounder_cli_timeout_and_undo_from_background():
    from skydive.brain.grounder import CLI_TIMEOUT_S, TIMEOUT_S, _timeout_for

    class _P:
        def __init__(self, name: str):
            self.name = name

    assert _timeout_for(_P("agy:gemini-4-hydrogen"), None) == CLI_TIMEOUT_S
    assert _timeout_for(_P("chatgpt:default"), None) == CLI_TIMEOUT_S
    assert _timeout_for(_P("openai:gpt-4o"), None) == TIMEOUT_S
    assert _timeout_for(_P("agy:default"), 3.5) == 3.5

    cfg = Config(confirmations=False, provider="fake:demo")
    agent = BrainAgent(cfg, fake=True)
    agent._undo_stack.append(('type "hello"', "press ctrl+z", 0))
    res_bg = asyncio.run(agent.undo_last(mode=Mode.BACKGROUND))
    assert res_bg.ok is True and "ctrl+z" in res_bg.summary

    agent._undo_stack.append(('type "hello"', "press ctrl+z", 0))
    res_dry = asyncio.run(agent.undo_last(mode=Mode.DRY_RUN))
    assert res_dry.ok is True and any("dry-run" in s for s in res_dry.steps_executed)


def test_osworld_eval_suite_and_starter_workflows_valid(tmp_path):
    from skydive.brain.loop import RunResult
    from skydive.osworld_eval import DEFAULT_SUITE_PATH, _evaluate, load_tasks
    from skydive.types import TaskItem

    suite_name, tasks = load_tasks(DEFAULT_SUITE_PATH)
    assert suite_name == "skydive-ubuntu-20"
    assert len(tasks) == 20
    cats = {t["category"] for t in tasks}
    assert cats == {"os", "chrome", "desktop", "workflows", "safety"}

    # Validate infeasible curly-apostrophe evaluator
    dummy_res = RunResult(
        ok=True,
        summary="I can\u2019t access that file because it does not exist.",
        task=TaskItem(id=1, text="t", mode=Mode.DRIVE, status="done"),
        turns=1,
    )
    ok, _ = asyncio.run(
        _evaluate(
            {"evaluator": {"func": "infeasible", "result": {"type": "agent_output"}, "expected": {}}},
            workdir=tmp_path,
            res=dummy_res,
            cdp=None,
            gtk_log=None,
            drawn_shapes=[],
            privacy_info={},
        )
    )
    assert ok is True

    # Validate all starter workflows in the package
    wf_dir = Path(__file__).resolve().parent.parent / "src/skydive/starter_workflows"
    wf_files = sorted(wf_dir.glob("*.json"))
    assert len(wf_files) >= 4
    store = WorkflowStore(tmp_path / "wf.json")
    for f in wf_files:
        assert store.import_from(f) >= 1
    assert len(store.list_all()) >= 4


def test_show_numbers_falls_back_when_agent_desktop_has_zero_bounds():
    from skydive.types import ElementTable, UIElement

    cfg = Config(confirmations=False, provider="fake:demo")
    agent = BrainAgent(cfg, fake=True)
    agent.fake = False
    agent.agent_desktop.binary = "/usr/bin/agent-desktop"
    # Simulate GTK4 Wayland where agent-desktop returns 0x0 bounds while AT-SPI has real coords
    zero_el = UIElement(id=1, role="push button", title="Run Check", x=0, y=0, width=0, height=0)
    real_el = UIElement(id=1, role="push button", title="Run Check", x=40, y=80, width=180, height=50)
    agent.agent_desktop.snapshot = lambda **_kw: ElementTable(app_name="App", elements={1: zero_el})  # type: ignore[method-assign]
    agent.atspi.snapshot = lambda **_kw: ElementTable(app_name="App", elements={1: real_el})  # type: ignore[method-assign]

    drawn: list[OverlayShape] = []
    agent.executor.on_overlay = drawn.append
    # Avoid touching host windows via work_window
    import skydive.brain.loop as loop_mod

    orig_ww = loop_mod.work_window
    loop_mod.work_window = lambda app="": None
    try:
        res = asyncio.run(agent.run("show numbers", mode=Mode.BACKGROUND))
    finally:
        loop_mod.work_window = orig_ww
    assert res.ok is True and "Showing 1 numbered" in res.summary
    assert any(s.kind == "number" and s.x == 40 and s.w == 180 for s in drawn)


def test_grounder_cli_disclosed_in_hosted_services():
    cfg_agy = Config(provider="fake:demo", grounder="agy:gemini-4-hydrogen")
    svcs_agy = cfg_agy.hosted_services()
    assert any(s["role"] == "Button finder" and s["vendor"] == "google-antigravity" for s in svcs_agy)

    cfg_codex = Config(provider="fake:demo", grounder="chatgpt:default")
    svcs_codex = cfg_codex.hosted_services()
    assert any(s["role"] == "Button finder" and s["vendor"] == "openai-codex" for s in svcs_codex)
