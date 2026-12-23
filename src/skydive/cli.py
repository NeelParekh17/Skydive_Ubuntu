"""Full CLI entrypoint for TuxDive (`skydive`)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import shutil
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from . import APP_NAME, __version__
from .audio.recorder import MicRecorder
from .audio.stt import get_stt, read_wav_file
from .brain.loop import BrainAgent, RunCallbacks
from .config import MODEL_PRESETS, Config, data_dir, runs_dir, split_spec
from .consent import format_disclosure, record_consent, unaccepted_services
from .notes import AppNotesStore
from .providers import VENDORS, discover_ollama_models, get_provider
from .secrets import VENDOR_KEY_ENVS, keyring_delete, keyring_set, list_available_keys
from .server.ws import BrainWebSocketServer
from .telemetry import format_replay_table, load_run
from .types import Message, Mode
from .ubuntu.env import collect_diagnostics
from .workflows import WorkflowStore

_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <circle cx="64" cy="64" r="56" fill="#14171F" stroke="#FF7A2F" stroke-width="10"/>
  <path d="M32 68 Q64 20 96 68 L64 98 Z" fill="#FF7A2F"/>
  <circle cx="64" cy="56" r="7" fill="#FFFFFF"/>
</svg>
"""


def _apply_common_overrides(cfg: Config, args: argparse.Namespace) -> Config:
    if getattr(args, "provider", None):
        cfg.provider = args.provider
    if getattr(args, "decider", None):
        cfg.decider = args.decider
    if getattr(args, "stt", None):
        cfg.stt = args.stt
    if getattr(args, "stt_language", None):
        cfg.stt_language = args.stt_language
    if getattr(args, "max_width", None):
        cfg.max_width = int(args.max_width)
    if getattr(args, "private", None):
        cfg.private_mode = True
        cfg.private_app = args.private
    return cfg


def _cmd_gui(args: argparse.Namespace) -> int:
    cfg = _apply_common_overrides(Config.load(), args)
    from .gui.app import launch_gui

    return launch_gui(cfg, fake=bool(args.fake), compact=bool(args.compact))


def _cmd_demo(args: argparse.Namespace) -> int:
    cfg = Config.load()
    cfg.provider = "fake:demo"
    cfg.decider = "local"
    mode = Mode.GUIDE if args.guide else Mode.DRY_RUN
    text = "Show me how TuxDive works in Guide mode" if args.guide else "Demo dry-run on my Ubuntu desktop"
    agent = BrainAgent(cfg, fake=True)
    cb = RunCallbacks(
        on_step=lambda s: print(f"  [{s.status}] {s.command}  {s.detail}"),
        on_log=lambda m: print(f"  {m}"),
    )
    print(f"{APP_NAME} v{__version__} — Offline Demo ({mode.value}, zero API key)\n")
    res = asyncio.run(agent.run(text, mode=mode, callbacks=cb))
    print(f"\nResult: {'OK' if res.ok else 'FAILED'} — {res.summary}")
    print(f"Telemetry saved to: {res.telemetry_path}")
    return 0 if res.ok else 1


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = _apply_common_overrides(Config.load(), args)
    if args.mode:
        mode = Mode.parse(args.mode)
    elif args.live:
        mode = Mode.DRIVE
    else:
        mode = Mode.DRY_RUN

    if args.no_confirm:
        cfg.confirmations = False

    # Consent check before sending frames to any hosted service
    if not args.fake:
        pending = unaccepted_services(cfg)
        if pending:
            print(format_disclosure(pending, private_app=cfg.private_app if cfg.private_mode else ""))
            if not args.yes:
                if not sys.stdin.isatty():
                    print("Refusing to send frames non-interactively without --yes.", file=sys.stderr)
                    return 2
                ans = input("\nPress Enter to accept and continue (or Ctrl+C to cancel): ").strip().lower()
                if ans in ("n", "no", "q", "quit"):
                    print("Cancelled.")
                    return 1
            record_consent(pending)

    # Resolve task text from --text, --voice-file, or live --voice microphone
    text = (args.text or "").strip()
    if not text and args.voice_file:
        pcm, rate = read_wav_file(Path(args.voice_file))
        stt = get_stt(cfg.stt, cfg)
        print(f"Transcribing {args.voice_file} via {stt.name}…")
        text = asyncio.run(stt.transcribe(pcm, rate))
        print(f"Heard: {text!r}")
    elif not text and args.voice:
        stt = get_stt(cfg.stt, cfg)
        print(f"Listening on Ubuntu microphone (speak now; stops automatically after silence; STT={stt.name})…")
        rec = MicRecorder()
        pcm, rate = rec.record_utterance()
        text = asyncio.run(stt.transcribe(pcm, rate))
        print(f"Heard: {text!r}")

    if not text:
        print("No task text provided. Pass --text \"...\", --voice, or --voice-file audio.wav", file=sys.stderr)
        return 2

    if mode == Mode.DRIVE and cfg.confirmations and not args.yes and not args.fake and sys.stdin.isatty():
        confirm_drive = input(f"Drive mode will control your Ubuntu mouse & keyboard for {text!r}. Continue? [y/N] ")
        if confirm_drive.strip().lower() not in ("y", "yes"):
            print("Cancelled (use --dry-run to preview safely).")
            return 1

    async def _terminal_confirm(cmd, verdict) -> bool:
        if not sys.stdin.isatty():
            return False
        print(f"\n[CONFIRM] {cmd.describe()}")
        print(f"  Reason: {verdict.reason}")
        ans = await asyncio.to_thread(input, "  Allow this action? [y/N]: ")
        return ans.strip().lower() in ("y", "yes")

    agent = BrainAgent(cfg, fake=bool(args.fake))
    cb = RunCallbacks(
        on_step=lambda s: print(f"  [{s.status}] {s.command}" + (f" -> {s.detail}" if s.detail else "")),
        on_log=lambda m: print(f"  {m}"),
        on_confirm=_terminal_confirm,
    )
    print(f"Running ({mode.value}) via {cfg.provider} [decider={cfg.decider}]…")

    async def _run():
        # Without this, `agy` would be started anew for every turn, which takes 2 to 3 s each time
        if prewarm := getattr(agent.provider, "prewarm", None):
            await prewarm()
        try:
            return await agent.run(text, mode=mode, callbacks=cb)
        finally:
            if close := getattr(agent.provider, "close", None):
                close()

    res = asyncio.run(_run())
    print(f"\n{'OK' if res.ok else 'FAILED'}: {res.summary}")
    if res.telemetry_path:
        print(f"Timing log: {res.telemetry_path} (inspect with `tuxdive replay`)")
    return 0 if res.ok else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = _apply_common_overrides(Config.load(), args)
    srv = BrainWebSocketServer(cfg, fake=bool(args.fake))
    try:
        asyncio.run(srv.serve_forever(host=args.host, port=args.port))
    except KeyboardInterrupt:
        print("\nBrain server stopped.")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp.server import format_mcp_config, run_mcp_stdio

    if getattr(args, "print_config", False):
        print(format_mcp_config())
        return 0
    cfg = _apply_common_overrides(Config.load(), args)
    run_mcp_stdio(cfg, fake=bool(args.fake))
    return 0


def _cmd_browser(args: argparse.Namespace) -> int:
    from .ubuntu.cdp import launch_browser

    ok, msg = launch_browser(port=int(args.port), url=str(args.url or ""))
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def _cmd_sandbox(_args: argparse.Namespace) -> int:
    from .gui.qt_compat import QtWidgets, exec_app
    from .gui.sandbox import PracticeSandboxWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["skydive-sandbox"])
    win = PracticeSandboxWindow()
    win.show()
    return exec_app(app)


def _cmd_bench(args: argparse.Namespace) -> int:
    suite_arg = str(getattr(args, "suite", "") or "").strip()
    osworld_arg = str(getattr(args, "osworld", "") or "").strip()
    if suite_arg or osworld_arg:
        from .osworld_eval import DEFAULT_SUITE_PATH, run_suite

        if args.fake:
            print("--fake does nothing on the desktop, so no task of a suite could pass. Leave it out.", file=sys.stderr)
            return 2
        cfg = Config.load()
        prov = str(getattr(args, "provider", "") or "").strip() or cfg.provider
        suite_path = Path(osworld_arg) if osworld_arg else DEFAULT_SUITE_PATH
        cats = {c.strip().lower() for c in str(getattr(args, "category", "") or "").split(",") if c.strip()} or None

        def _prog(idx: int, total: int, r) -> None:
            if not args.json:
                tag = "PASS" if r.passed else "FAIL"
                print(f"  [{idx:02d}/{total:02d}] [{tag}] {r.id} ({r.category}, {r.turns}t, {r.ms:.0f}ms) — {r.eval_detail[:80]}", flush=True)

        rep = run_suite(
            suite_path=suite_path,
            provider_spec=prov,
            categories=cats,
            limit=int(getattr(args, "limit", 0) or 0),
            progress_cb=_prog,
        )
        if args.json:
            print(json.dumps(rep.to_dict(), indent=2))
            return 0 if rep.passed == rep.total else 1
        print(
            f"\n{APP_NAME} — {rep.suite} ({rep.provider}): "
            f"{rep.passed}/{rep.total} passed ({rep.pass_rate_pct}%), "
            f"median {rep.median_ms:.0f} ms, median {rep.median_turns} turns"
        )
        for cat, stats in sorted(rep.by_category.items()):
            print(f"  {cat:12s}: {stats['passed']}/{stats['total']} ({stats['pass_rate_pct']}%)")
        return 0 if rep.passed == rep.total else 1

    from .bench import run_benchmark

    report = run_benchmark(fake=bool(args.fake))
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"{APP_NAME} v{__version__} — Ubuntu Benchmark ({report['session_type']})\n")
    ic = report["instant_commands"]
    pr = report["command_parser"]
    sg = report["safety_gate"]
    ps = report["privacy_and_stale_guard"]
    ts = report["offline_task_suite"]
    print(f"  Instant commands:  median {ic['median_ms']} ms, p95 {ic['p95_ms']} ms ({ic['matched']}/{ic['expected']})")
    print(f"  Command parser:    median {pr['median_ms']} ms, p95 {pr['p95_ms']} ms ({pr['parsed']}/{pr['expected']})")
    print(f"  SafetyGate:        median {sg['median_ms']} ms ({sg['passed']}/{sg['total']} assertions)")
    print(f"  Privacy shield:    {ps['shield_ms']} ms (ok={ps['shield_ok']})")
    print(f"  Check before click: {ps['stale_patch_ms']} ms (ok={ps['stale_patch_ok']})")
    print(f"  Offline suite:     {ts['passed']}/{ts['total']} tasks passed")
    if live := report.get("live_desktop"):
        cap = live.get("capture")
        ats = live.get("atspi")
        if isinstance(cap, dict) and "median_ms" in cap:
            print(f"  Live capture:      median {cap['median_ms']} ms, p95 {cap['p95_ms']} ms")
        if isinstance(ats, dict) and "ms" in ats:
            print(f"  Live AT-SPI2:      {ats['ms']} ms ({ats['elements']} elements)")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    target = args.setup_target
    if target == "wayland":
        import os

        from .ubuntu import shell_ext
        from .ubuntu.env import check_wayland_gstreamer, check_wayland_portal

        ok_ext, msg_ext = shell_ext.install()
        print(f"GNOME Shell extension: {'OK' if ok_ext else 'SKIP'} — {msg_ext}")
        # GNOME keeps the screen-sharing permission under the app's launcher name
        data_dirs = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")]
        data_dirs += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
        if not any((Path(d) / "applications/skydive-ubuntu.desktop").is_file() for d in data_dirs):
            _cmd_install_desktop(argparse.Namespace(desktop=False, autostart=False))
        portal_ok = check_wayland_portal()
        gst_ok = check_wayland_gstreamer()
        print(f"XDG Desktop Portal (ScreenCast/RemoteDesktop): {'OK' if portal_ok else 'MISSING'}")
        print(f"GStreamer PipeWire bindings:                   {'OK' if gst_ok else 'MISSING'}")
        missing: list[str] = []
        if not gst_ok:
            missing += ["python3-gi", "gir1.2-gstreamer-1.0", "gstreamer1.0-pipewire"]
        if not portal_ok:
            missing += ["xdg-desktop-portal", "xdg-desktop-portal-gnome"]
        if missing:
            print("\nInstall missing Wayland portal packages with:")
            print("  sudo apt update && sudo apt install -y " + " ".join(missing))
        else:
            print("\nWayland portal stack is ready.")
        return 0 if ok_ext or portal_ok else 1

    if target == "gpu":
        from .ubuntu.env import detect_nvidia_gpu

        gpu = detect_nvidia_gpu()
        if not gpu:
            print(
                "No NVIDIA GPU detected via `nvidia-smi`.\n"
                "TuxDive's offline voice (faster-whisper + Kokoro TTS) already works on CPU.\n"
                "If you have an NVIDIA card, install the proprietary driver first (`sudo ubuntu-drivers install`) and reboot."
            )
            return 1
        print(f"Detected NVIDIA GPU: {gpu}")
        py = sys.executable
        cu_pkgs = [
            "nvidia-cublas-cu12",
            "nvidia-cudnn-cu12",
            "nvidia-cuda-runtime-cu12",
            "nvidia-cufft-cu12",
            "nvidia-curand-cu12",
            "nvidia-cuda-nvrtc-cu12",
            "nvidia-nvjitlink-cu12",
        ]
        if shutil.which("uv"):
            cmds = [
                ["uv", "pip", "install", "--python", py, *cu_pkgs],
                ["uv", "pip", "uninstall", "--python", py, "onnxruntime"],
                ["uv", "pip", "install", "--python", py, "onnxruntime-gpu==1.26.0"],
            ]
        else:
            cmds = [
                [py, "-m", "pip", "install", *cu_pkgs],
                [py, "-m", "pip", "uninstall", "-y", "onnxruntime"],
                [py, "-m", "pip", "install", "onnxruntime-gpu==1.26.0"],
            ]
        if args.dry_run:
            print("Dry-run — would execute:")
            for c in cmds:
                print("  " + " ".join(c))
            return 0
        for c in cmds:
            print("Running:", " ".join(c))
            res = subprocess.run(c)
            if res.returncode != 0 and "uninstall" not in c:
                return res.returncode
        print("\nVerifying CUDA support in ctranslate2 and onnxruntime…")
        verify = (
            "from skydive.audio.stt import _preload_nvidia_cuda_libs; _preload_nvidia_cuda_libs(); "
            "import ctranslate2, onnxruntime as ort; "
            "print('ctranslate2 CUDA devices:', ctranslate2.get_cuda_device_count()); "
            "print('onnxruntime providers:   ', ort.get_available_providers())"
        )
        return subprocess.run([py, "-c", verify]).returncode
    return 2


async def _ping_model(spec: str, cfg: Config) -> tuple[bool, str]:
    try:
        prov = get_provider(spec, cfg)
        chunks: list[str] = []
        async for ch in prov.stream([Message("user", "Reply with the single word OK.")], max_tokens=20):
            chunks.append(ch)
        out = "".join(chunks).strip()
        if not out:
            return False, "returned empty response"
        return True, f"replied {out[:40]!r} in {prov.timing.transport_ms + prov.timing.inference_ms:.0f} ms"
    except Exception as exc:
        return False, str(exc)


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = Config.load()
    d = collect_diagnostics()

    def mark(ok: bool) -> str:
        return "OK " if ok else "FIX"

    problems: list[str] = []
    if not d.monitors and d.session_type != "wayland":
        problems.append("No active display detected (ensure DISPLAY is set or run inside your Ubuntu desktop session).")
    if d.session_type == "wayland":
        if not d.wayland_portal_ok or not d.wayland_gstreamer_ok:
            problems.append("Wayland ScreenCast/RemoteDesktop portal or GStreamer PipeWire bindings missing; run `tuxdive setup wayland`.")
        if not d.gnome_extension_ok:
            problems.append("TuxDive GNOME Shell extension is not active (needed on Wayland for window IDs & global shortcuts); run `tuxdive setup wayland`.")

    keys = list_available_keys()
    vendor, _ = split_spec(cfg.provider)
    if (
        vendor not in ("fake", "agy", "antigravity", "chatgpt", "codex", "ollama", "lmstudio", "vllm", "openai-compatible")
        and not cfg.api_key(vendor)
    ):
        problems.append(f"Selected planner `{cfg.provider}` needs a key: run `tuxdive key set {vendor}` or export its env var.")

    ping_result: dict[str, object] | None = None
    if args.ping or args.ping_spec:
        spec = args.ping_spec or cfg.provider
        ok_p, msg_p = asyncio.run(_ping_model(spec, cfg))
        ping_result = {"spec": spec, "ok": ok_p, "detail": msg_p}
        if not ok_p:
            problems.append(f"Ping failed for {spec}: {msg_p}")

    if getattr(args, "json", False):
        payload = {
            "version": __version__,
            "diagnostics": asdict(d),
            "config": {
                "provider": cfg.provider,
                "decider": cfg.decider,
                "stt": cfg.stt,
                "tts_backend": cfg.tts_backend,
                "default_mode": cfg.default_mode,
                "confirmations": cfg.confirmations,
                "privacy_shield": cfg.privacy_shield,
                "browser_bridge": cfg.browser_bridge,
            },
            "keys": sorted(keys.keys()),
            "ping": ping_result,
            "problems": problems,
            "ready": len(problems) == 0,
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(f"{APP_NAME} v{__version__} — Ubuntu System Doctor\n")
    print(f"  OS:               {d.os_name}")
    print(f"  Desktop Session:  {d.session_type} ({d.desktop or 'unknown'})")
    print(f"  Display:          DISPLAY={d.display or '(unset)'} WAYLAND={d.wayland_display or '(unset)'}")
    if d.nvidia_gpu:
        print(f"  [OK ] NVIDIA GPU: {d.nvidia_gpu}")
    if d.monitors:
        mons = ", ".join(f"#{m.index} {m.width}x{m.height}+{m.left}+{m.top}" for m in d.monitors)
        print(f"  [OK ] Monitors:   {mons}")
    elif d.session_type == "wayland":
        print("  [OK ] Monitors:   managed via Wayland XDG ScreenCast portal")
    else:
        print("  [FIX] Monitors:   none detected")

    if d.session_type == "wayland":
        print(
            f"  [{mark(d.wayland_portal_ok and d.wayland_gstreamer_ok)}] Wayland Portal: "
            f"portal={d.wayland_portal_ok}, gstreamer-pipewire={d.wayland_gstreamer_ok}"
        )
        print(
            f"  [{mark(d.gnome_extension_ok)}] GNOME Ext:   "
            f"active={d.gnome_extension_ok} (window list, focus/close, {cfg.talk_shortcut} & Ctrl+Shift+Esc)"
        )
    else:
        print(f"  [{mark(d.xtest_ok or d.tools.get('xdotool', False))}] Input (X11): XTest={d.xtest_ok}, xdotool={d.tools.get('xdotool')}")
        print(f"  [{mark(d.xrecord_ok)}] Global Keys: XRecord={d.xrecord_ok} ({cfg.talk_shortcut} push-to-talk & Esc x2)")

    print(f"  [{mark(d.atspi_ok)}] AT-SPI2:     available={d.atspi_ok} ({d.atspi_apps} desktop apps)")
    print(f"  [{mark(bool(d.mic_sources))}] Microphone:  {len(d.mic_sources)} input source(s) (parecord={d.tools.get('parecord')})")
    print(
        f"  [{mark(d.kokoro_ok or d.tools.get('spd-say', False) or d.tools.get('espeak-ng', False))}] Local TTS:   "
        f"kokoro-onnx={d.kokoro_ok} (GPU or CPU), spd-say={d.tools.get('spd-say')}, espeak-ng={d.tools.get('espeak-ng')}"
    )
    print(f"  [{mark(d.keyring_ok)}] Keyring:     GNOME SecretService={d.keyring_ok}")
    print(f"  [{mark(bool(d.qt_backend))}] Desktop GUI: {d.qt_backend or 'not installed'} (GNOME tray ext={d.tray_extension_ok})")

    print("\nModel & Keys:")
    print(f"  Configured planner: {cfg.provider}")
    print(f"  Configured decider: {cfg.decider}")
    print(f"  Configured STT:     {cfg.stt}")
    print(f"  Configured TTS:     {cfg.tts_backend} (voice={cfg.tts_voice}, speed={cfg.tts_speed:.2f}x, enabled={cfg.speak_replies})")
    if keys:
        for k, src in sorted(keys.items()):
            print(f"  [OK ] Key {k:<12} ({src})")
    else:
        print("  [INF] No cloud API keys detected yet (agy, chatgpt/codex CLI, Ollama local & fake:demo work with no key).")

    if ping_result is not None:
        print(f"\nPinging model `{ping_result['spec']}`…")
        print(f"  [{'OK ' if ping_result['ok'] else 'ERR'}] {ping_result['spec']}: {ping_result['detail']}")

    if problems:
        print("\nWhat to fix:")
        for i, p in enumerate(problems, start=1):
            print(f"  {i}. {p}")
    else:
        print("\nEverything looks ready! Launch the app with `tuxdive gui` or try `tuxdive sandbox`.")
    return 0


def _cmd_models(_args: argparse.Namespace) -> int:
    cfg = Config.load()
    print(f"{APP_NAME} — Any-Model Registry\n")
    print("Supported vendor prefixes:")
    print("  " + ", ".join(f"{v}:<model>" for v in sorted(VENDORS)))
    print("\nStarter presets:")
    for p in MODEL_PRESETS:
        active = " *" if p["spec"] == cfg.provider else ""
        print(f"  {p['spec']:<42} {p['note']}{active}")

    ollama_models = asyncio.run(discover_ollama_models(cfg.base_url("ollama")))
    print("\nLocal Ollama models discovered:")
    if ollama_models:
        for m in ollama_models:
            print(f"  ollama:{m}")
    else:
        print("  (none detected on 127.0.0.1:11434 — run `ollama pull qwen2.5vl:7b` for 100% local vision)")
    return 0


def _cmd_notes(args: argparse.Namespace) -> int:
    store = AppNotesStore()
    action = args.notes_action or "list"
    if action == "list":
        data = store.load()
        if not data:
            print("No per-app notes configured. Add one with: tuxdive notes add Firefox \"Always open links in new tabs\"")
            return 0
        for app, items in sorted(data.items()):
            print(f"[{app}]")
            for i, n in enumerate(items, start=1):
                print(f"  {i}. {n}")
        return 0
    if action == "add":
        if not args.app or not args.note:
            print("Usage: tuxdive notes add <AppName> <NoteText>", file=sys.stderr)
            return 2
        store.add(args.app, args.note)
        print(f"Added note for {args.app}.")
        return 0
    if action == "remove":
        if not args.app:
            print("Usage: tuxdive notes remove <AppName>", file=sys.stderr)
            return 2
        ok = store.remove(args.app)
        print(f"Removed notes for {args.app}." if ok else f"No notes found for {args.app}.")
        return 0
    if action == "clear":
        store.clear()
        print("Cleared all per-app notes.")
        return 0
    return 0


def _cmd_workflows(args: argparse.Namespace) -> int:
    store = WorkflowStore(data_dir() / "workflows.json")
    action = args.wf_action or "list"
    if action == "list":
        items = store.list_all()
        if not items:
            print("No saved workflows yet. Complete a task and say 'save this workflow as <name>'.")
            return 0
        for wf in items:
            ask = f" | asks only: {', '.join(wf.ask_if_missing)}" if wf.ask_if_missing else ""
            print(f"- {wf.name} ({len(wf.steps)} steps{ask})")
        return 0
    if action == "show":
        if not args.name:
            print("Usage: tuxdive workflows show <name>", file=sys.stderr)
            return 2
        wf = store.get(args.name)
        if wf is None:
            print(f"No workflow matches '{args.name}'.", file=sys.stderr)
            return 1
        print("\n".join(wf.format_lines()))
        return 0
    if action == "remove":
        if not args.name:
            print("Usage: tuxdive workflows remove <name>", file=sys.stderr)
            return 2
        ok = store.remove(args.name)
        print(f"Removed workflow '{args.name}'." if ok else f"No workflow matches '{args.name}'.")
        return 0
    if action == "clear":
        store.clear()
        print("Cleared all saved workflows.")
        return 0
    if action == "export":
        if not args.name:
            print("Usage: tuxdive workflows export <output.json> [--workflow <name>]", file=sys.stderr)
            return 2
        count = store.export_to(Path(args.name), name=str(getattr(args, "workflow", "") or ""))
        if count == 0:
            print("No matching workflows to export.", file=sys.stderr)
            return 1
        print(f"Exported {count} workflow(s) to {args.name}.")
        return 0
    if action == "import":
        if not args.name:
            print("Usage: tuxdive workflows import <input.json or the name of a starter workflow>", file=sys.stderr)
            return 2
        src = Path(args.name)
        starters = Path(__file__).parent / "starter_workflows"
        if not src.is_file() and (starters / f"{src.name}.json").is_file():
            src = starters / f"{src.name}.json"
        if not src.is_file():
            print(f"File not found: {src}", file=sys.stderr)
            return 1
        count = store.import_from(src)
        print(f"Imported {count} workflow(s) from {src}.")
        return 0
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    target = Path(args.path) if args.path else runs_dir()
    recs = load_run(target)
    print(format_replay_table(recs))
    return 0


def _cmd_key(args: argparse.Namespace) -> int:
    action = args.key_action
    if args.vendor and args.vendor.lower() not in VENDOR_KEY_ENVS:
        known = ", ".join(v for v in VENDOR_KEY_ENVS if v not in ("claude", "google"))
        print(f"Unknown vendor {args.vendor!r}. Keys can be saved for: {known}", file=sys.stderr)
        return 2
    if action == "list":
        keys = list_available_keys()
        if not keys:
            print("No API keys found in environment or GNOME Keyring.")
            return 0
        for v, src in sorted(keys.items()):
            print(f"  {v:<14} {src}")
        return 0
    if action == "set":
        if not args.vendor:
            print("Usage: tuxdive key set <vendor>", file=sys.stderr)
            return 2
        secret = getpass.getpass(f"Enter API key for {args.vendor} (input hidden): ").strip()
        if not secret:
            print("Empty key ignored.")
            return 1
        if keyring_set(args.vendor.lower(), secret):
            print(f"Saved {args.vendor} API key in Ubuntu GNOME Keyring.")
            return 0
        print("GNOME Keyring unavailable; set the environment variable or add it to ~/.config/skydive/.env.", file=sys.stderr)
        return 1
    if action == "delete":
        if not args.vendor:
            print("Usage: tuxdive key delete <vendor>", file=sys.stderr)
            return 2
        keyring_delete(args.vendor.lower())
        print(f"Deleted {args.vendor} key from GNOME Keyring (if present).")
        return 0
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    from . import updater

    try:
        version = updater.latest_version()
        if not updater.is_newer(version):
            print(f"TuxDive {__version__} is the latest version.")
            return 0
        print(f"Version {version} is available (you have {__version__}): {updater.release_page(version)}")
        if args.check:
            return 0
        updater.install(version, lambda text: print(text, flush=True))
    except updater.UpdateError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Updated to {version}. Restart TuxDive if it is open.")
    return 0


def _cmd_install_desktop(args: argparse.Namespace) -> int:
    import os
    import subprocess

    repo_launcher = Path(__file__).resolve().parents[2] / "scripts" / "launch-gui.sh"
    if repo_launcher.is_file():
        exec_line = f"{repo_launcher}"
    else:
        exe = shutil.which("skydive") or str(Path(sys.executable).parent / "skydive")
        exec_line = f"{exe} gui"

    icons_dir = Path.home() / ".local/share/icons/hicolor/scalable/apps"
    icons_dir.mkdir(parents=True, exist_ok=True)
    icon_path = icons_dir / "skydive-ubuntu.svg"
    icon_path.write_text(_ICON_SVG, encoding="utf-8")

    desktop_content = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=TuxDive\n"
        "GenericName=AI Voice & Screen Agent\n"
        "Comment=Model-agnostic voice and screen computer-use agent for Ubuntu\n"
        f"Exec={exec_line}\n"
        f"Icon={icon_path}\n"
        "Terminal=false\n"
        "StartupNotify=true\n"
        "Categories=Utility;Accessibility;Development;\n"
        "Keywords=ai;agent;voice;tuxdive;skydive;freefall;automation;\n"
    )
    apps_dir = Path.home() / ".local/share/applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = apps_dir / "skydive-ubuntu.desktop"
    desktop_file.write_text(desktop_content, encoding="utf-8")
    os.chmod(desktop_file, 0o755)
    print(f"Installed Ubuntu launcher: {desktop_file}")

    if getattr(args, "desktop", False):
        desk_dir = Path.home() / "Desktop"
        desk_dir.mkdir(parents=True, exist_ok=True)
        desk_file = desk_dir / "Skydive_Ubuntu.desktop"
        desk_file.write_text(desktop_content, encoding="utf-8")
        os.chmod(desk_file, 0o755)
        if shutil.which("gio"):
            subprocess.run(
                ["gio", "set", str(desk_file), "metadata::trusted", "true"],
                capture_output=True,
                timeout=3,
            )
        print(f"Installed Desktop shortcut: {desk_file}")

    if args.autostart:
        auto_dir = Path.home() / ".config/autostart"
        auto_dir.mkdir(parents=True, exist_ok=True)
        auto_file = auto_dir / "skydive-ubuntu.desktop"
        auto_file.write_text(desktop_content, encoding="utf-8")
        os.chmod(auto_file, 0o755)
        print(f"Enabled login autostart:  {auto_file}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tuxdive",
        description=f"{APP_NAME} v{__version__} — Open-source, model-agnostic voice & screen agent for Ubuntu Linux.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd")

    def add_model_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--provider", help="Planner spec: vendor:model (e.g. gemini:gemini-2.5-flash, ollama:qwen2.5vl:7b)")
        sp.add_argument("--decider", help="Decision model: local or structured:vendor:model")
        sp.add_argument("--stt", help="STT backend: openai:..., groq:..., gemini:..., whisper-local, fake:...")
        sp.add_argument("--stt-language", help="ISO 639-1 spoken language hint (e.g. en, hi, es, fr)")
        sp.add_argument("--max-width", type=int, help="Max screenshot width sent to planner (default 1280)")
        sp.add_argument("--private", help="Private Mode: restrict capture & AT-SPI to one Ubuntu app")

    # gui
    p_gui = sub.add_parser("gui", help="Launch ChatGPT/Gemini-style Ubuntu desktop app (tray + chat + overlay)")
    add_model_flags(p_gui)
    p_gui.add_argument("--compact", action="store_true", help="Start in compact floating popover mode")
    p_gui.add_argument("--fake", action="store_true", help="Run with simulated desktop capture/input")
    p_gui.set_defaults(func=_cmd_gui)

    # demo
    p_demo = sub.add_parser("demo", help="Run zero-key offline scripted dry-run demo")
    p_demo.add_argument("--guide", action="store_true", help="Demo Guide mode instead of Dry-run")
    p_demo.set_defaults(func=_cmd_demo)

    # run
    p_run = sub.add_parser("run", help="Run a task from the terminal (dry-run by default)")
    add_model_flags(p_run)
    p_run.add_argument("--text", help="Task text to execute")
    p_run.add_argument("--voice", action="store_true", help="Record spoken request from Ubuntu microphone")
    p_run.add_argument("--voice-file", help="Transcribe spoken request from a WAV file")
    p_run.add_argument("--mode", choices=["dry-run", "background", "drive", "guide"], help="Operating mode")
    p_run.add_argument("--live", action="store_true", help="Shortcut for --mode drive")
    p_run.add_argument("--dry-run", action="store_true", help="Preview only; inject nothing (default)")
    p_run.add_argument("--yes", action="store_true", help="Accept disclosure / drive prompt non-interactively")
    p_run.add_argument("--no-confirm", action="store_true", help="Skip confirmation for ordinary risky actions (dangerous commands such as sudo/rm -rf still ask)")
    p_run.add_argument("--fake", action="store_true", help="Simulate screen capture & input")
    p_run.set_defaults(func=_cmd_run)

    # serve
    p_srv = sub.add_parser("serve", help="Start local WebSocket Brain server")
    add_model_flags(p_srv)
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--fake", action="store_true")
    p_srv.set_defaults(func=_cmd_serve)

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run MCP server over stdio for Claude Code / Codex / Cursor")
    add_model_flags(p_mcp)
    p_mcp.add_argument("--print-config", action="store_true", help="Print ready-to-paste Claude Code / Cursor / Codex MCP config and exit")
    p_mcp.add_argument("--fake", action="store_true")
    p_mcp.set_defaults(func=_cmd_mcp)

    # setup
    p_setup = sub.add_parser("setup", help="Configure optional Ubuntu components (wayland, gpu)")
    p_setup.add_argument("setup_target", choices=["wayland", "gpu"])
    p_setup.add_argument("--dry-run", action="store_true", help="Print actions without installing packages")
    p_setup.set_defaults(func=_cmd_setup)

    # browser
    p_br = sub.add_parser("browser", help="Launch an isolated Chromium/Chrome window for opt-in CDP control")
    p_br.add_argument("--port", type=int, default=9222)
    p_br.add_argument("--url", default="")
    p_br.set_defaults(func=_cmd_browser)

    # sandbox
    p_sb = sub.add_parser("sandbox", help="Open the zero-key Offline Practice Sandbox window")
    p_sb.set_defaults(func=_cmd_sandbox)

    # bench
    p_bn = sub.add_parser("bench", help="Run reproducible local Ubuntu latency, safety, and OSWorld-format benchmarks")
    p_bn.add_argument("--json", action="store_true", help="Emit structured JSON output")
    p_bn.add_argument("--fake", action="store_true", help="Skip live screen capture and AT-SPI2 probes")
    p_bn.add_argument("--suite", choices=["ubuntu20"], default="", help="Run the fixed 20-task live Ubuntu desktop suite")
    p_bn.add_argument("--osworld", default="", help="Run external OSWorld JSON task file or directory")
    p_bn.add_argument("--provider", default="", help="Provider vendor:model override for live suite evaluation")
    p_bn.add_argument("--category", default="", help="Comma-separated category filter (os,chrome,desktop,workflows,safety)")
    p_bn.add_argument("--limit", type=int, default=0, help="Run only the first N tasks")
    p_bn.set_defaults(func=_cmd_bench)

    # doctor
    p_doc = sub.add_parser("doctor", help="Check Ubuntu display, Wayland/X11 input, AT-SPI2, audio, keyring, and models")
    p_doc.add_argument("--json", action="store_true", help="Emit structured JSON diagnostics report")
    p_doc.add_argument("--ping", action="store_true", help="Send a tiny test prompt to the configured model")
    p_doc.add_argument("--ping-spec", help="Test a specific vendor:model spec")
    p_doc.set_defaults(func=_cmd_doctor)

    # models
    p_mod = sub.add_parser("models", help="List supported providers, presets, and local Ollama models")
    p_mod.set_defaults(func=_cmd_models)

    # notes
    p_not = sub.add_parser("notes", help="Manage per-app instructions")
    p_not.add_argument("notes_action", nargs="?", choices=["list", "add", "remove", "clear"], default="list")
    p_not.add_argument("app", nargs="?")
    p_not.add_argument("note", nargs="?")
    p_not.set_defaults(func=_cmd_notes)

    # workflows
    p_wf = sub.add_parser("workflows", help="Manage saved reusable multi-step workflows")
    p_wf.add_argument("wf_action", nargs="?", choices=["list", "show", "remove", "clear", "export", "import"], default="list")
    p_wf.add_argument("name", nargs="?", help="Workflow name (for show/remove) or JSON path (for export/import)")
    p_wf.add_argument("--workflow", default="", help="Optional workflow name when exporting a single workflow")
    p_wf.set_defaults(func=_cmd_workflows)

    # replay
    p_rep = sub.add_parser("replay", help="Print six-clock latency table from a JSONL telemetry run")
    p_rep.add_argument("path", nargs="?", help="Run file or directory (defaults to latest run)")
    p_rep.set_defaults(func=_cmd_replay)

    # key
    p_key = sub.add_parser("key", help="Store or inspect API keys in Ubuntu GNOME Keyring")
    p_key.add_argument("key_action", choices=["list", "set", "delete"])
    p_key.add_argument("vendor", nargs="?")
    p_key.set_defaults(func=_cmd_key)

    # update
    p_upd = sub.add_parser("update", help="Install the latest release")
    p_upd.add_argument("--check", action="store_true", help="Only say whether there is a new version")
    p_upd.set_defaults(func=_cmd_update)

    # install-desktop
    p_desk = sub.add_parser("install-desktop", help="Install Ubuntu Activities .desktop entry, Desktop shortcut & icon")
    p_desk.add_argument("--desktop", action="store_true", help="Also place a trusted shortcut on ~/Desktop")
    p_desk.add_argument("--autostart", action="store_true", help="Also start TuxDive on login")
    p_desk.set_defaults(func=_cmd_install_desktop)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
