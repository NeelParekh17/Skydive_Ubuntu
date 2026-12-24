# TuxDive: voice control and AI agent for the Ubuntu Linux desktop

[![CI](https://github.com/NeelParekh17/TuxDive/actions/workflows/ci.yml/badge.svg)](https://github.com/NeelParekh17/TuxDive/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Ubuntu](https://img.shields.io/badge/Ubuntu-22.04%20%7C%2024.04%2B%20(X11%20%26%20Wayland)-E95420.svg)](docs/wayland.md)

**Talk to your Ubuntu desktop and it does the work.** TuxDive is a free, open-source alternative to OpenAI Skydive for Ubuntu Linux. It works on GNOME Wayland and X11, with any model, including local ones.

[![Watch the demo: TuxDive controlling an Ubuntu desktop by voice](docs/media/voice-demo.jpg)](https://neelparekh17.github.io/TuxDive/)

**[▶ Watch the demo](https://neelparekh17.github.io/TuxDive/)** (6 minutes, with sound; recorded when TuxDive was still called Skydive Ubuntu). By voice, TuxDive sends WhatsApp messages, writes and sends an email, makes a thumbnail in Canva and puts it on a YouTube video, then has Claude Code build a small website and tests it.

*Waiting time is sped up (labelled on screen), and two waits for AI output are cut. Other chats, older messages and the email inbox are blurred.*

**Install on Ubuntu 24.04:** download the `.deb` from the [latest release](https://github.com/NeelParekh17/TuxDive/releases/latest), then run this in that folder ([other ways to install](#quick-start)):

```bash
sudo apt install ./skydive-ubuntu_*_amd64.deb
```

### Your password manager stays hidden from the AI

![Left: the desktop with a password manager open. Right: the same moment as the model sees it, with that window painted black](docs/media/privacy-shield.png)

*Left: your screen. Right: what the model is sent. Password managers and password prompts are painted black on your computer before a screenshot goes anywhere, and TuxDive will not click or type in them. Passwords inside an ordinary web page are not covered.*

Inspired by [Freefall](https://github.com/walidboulanouar/freefall) (MIT — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) and OpenAI Skydive, **TuxDive** pairs a native Ubuntu desktop app, GNOME tray, click-through Guide overlay, offline voice (`faster-whisper` + `Parakeet` + `Kokoro-82M` on GPU or CPU), hands-free `"Hey TuxDive"` wake-word mode with mid-task steering, AT-SPI2 / `agent-desktop` Background control, opt-in Browser CDP DOM targeting, Privacy Shield, Saved Workflows, background shell & GitHub uploads, coding-agent delegation, and a multimodal MCP server — working with **any model**.

---

## Contents

- [What Makes It Different](#what-makes-it-different)
- [Quick Start](#quick-start)
  - [Install](#1-install-x11-or-gnome-wayland-cpu-or-nvidia-gpu)
  - [Updating](#updating)
  - [Verify & Launch](#2-verify--launch)
- [Works With Any Model](#works-with-any-model-vendormodel)
- [Core Capabilities](#core-capabilities)
  - [Operating Modes](#five-operating-modes)
  - [Voice, Hands-Free & Barge-In](#offline-voice-hands-free-mode-steering--barge-in)
  - [Safety & Privacy](#safety-privacy--oversight-enforced-in-python)
  - [Power-User & Developer Tools](#power-user--developer-productivity)
- [MCP Server & Claude Code Plugin](#mcp-server--claude-code-plugin)
- [CLI Quick Reference](#cli-quick-reference)
- [Documentation](#documentation)
- [License](#license)

---

## What Makes It Different

| Area | What TuxDive does |
|---|---|
| **Platform** | Built for Ubuntu: X11, and GNOME Wayland through the official `ScreenCast` + `RemoteDesktop` portals and a small bundled GNOME Shell extension. Fractional scaling (1.25×, 1.5×) is handled. |
| **Voice** | Works offline: "Hey TuxDive" (Silero VAD), `faster-whisper` or Parakeet, Kokoro-82M speech, on GPU or CPU, and you can talk over it: it goes quiet and listens. |
| **Finding controls** | Built-in commands without a model → accessibility tree → optional browser bridge (Chrome DevTools Protocol) → numbered targets → screenshots. |
| **Safety, enforced in code** | Asks before risky actions, hides password managers from screenshots, compares the screen around the target right before a click, and does not accept "done" until the result of the last actions has been looked at. |
| **Every day** | Steering during a task, undo, memory, saved workflows, session replay, background shell, GitHub uploads, handing coding jobs to Claude Code, Codex or Antigravity, and an MCP server with 9 tools. |
| **Models** | Antigravity and ChatGPT through their signed-in command line tools, OpenRouter, Gemini, Claude, OpenAI, DeepSeek, Groq, or local models with Ollama, LM Studio or vLLM. |

TuxDive is an independent project. It is not made by, affiliated with or endorsed by OpenAI.

Similar projects: [Freefall](https://github.com/walidboulanouar/freefall) (macOS first), Opendive, OpenSky and DeskDive.

---

## Quick Start

### 1. Install (X11 or GNOME Wayland, CPU or NVIDIA GPU)

**Ubuntu 24.04, easiest:** download the `.deb` from the [latest release](https://github.com/NeelParekh17/TuxDive/releases/latest), then in that folder run:

```bash
sudo apt install ./skydive-ubuntu_*_amd64.deb
```

Or from source:

```bash
git clone https://github.com/NeelParekh17/TuxDive.git
cd TuxDive
./scripts/install.sh --install-sys-deps
```

Or run the standalone bootstrapper (`--dry-run` previews every command first):

```bash
curl -fsSL https://raw.githubusercontent.com/NeelParekh17/TuxDive/master/scripts/get-tuxdive.sh | bash
```

Optional one-command extras:
- **GNOME Wayland** (window tracking, Unicode clipboard paste, global `Ctrl+Space` & `Ctrl+Shift+Esc`): `tuxdive setup wayland`
- **NVIDIA GPU acceleration** (CUDA 12 + `onnxruntime-gpu==1.26.0` for fast local STT + Kokoro TTS): `tuxdive setup gpu`
- **Ubuntu `.deb` package**: `./scripts/build-deb.sh && sudo apt install ./dist/skydive-ubuntu_*.deb`

Full fresh-machine instructions, model inventory, and troubleshooting live in [docs/setup.md](docs/setup.md) and [docs/wayland.md](docs/wayland.md).

### Updating

TuxDive looks for a new version once a day and shows **"Version … is available"**. Click **Update now** and enter your password; it checks the download, installs it and starts again. `tuxdive update` does the same in a terminal. Settings, chats and workflows are kept.

The daily check only asks GitHub for the latest version number and sends nothing about you or your computer (GitHub sees your IP address, as any website does). Turn it off in **Settings**, or with `check_updates = false`.

Versions 0.2.1 and older cannot do this yet: install the new `.deb` once as above, or run the bootstrapper or `git pull` and `./scripts/install.sh` again.

### 2. Verify & Launch

TuxDive was called **Skydive Ubuntu** until version 0.2.3. In those versions the command is `skydive`; it and "Hey Skydive" keep working in newer ones. The package, settings folder and MCP tools keep their old names, so nothing is lost when you update.

```bash
tuxdive doctor            # Check display, portals/X11, AT-SPI2, mic, TTS, keyring & models
tuxdive sandbox           # Try the zero-key, zero-risk Offline Practice Sandbox
tuxdive gui               # Launch the Ubuntu desktop app + GNOME tray + overlay
```

---

## Works With Any Model (`vendor:model`)

| Prefix | Backend | Notes |
|---|---|---|
| `agy:<model>` | **Google Antigravity CLI** (`agy:gemini-helium` (default), `agy:gemini-4-hydrogen`, `agy:gemini-4-carbon`, `agy:gemini-4-neon`) | Uses your signed-in local `agy` CLI (warm subprocess). No API key needed. |
| `chatgpt:<model>` / `codex:<model>` | **OpenAI Codex CLI** (`chatgpt:default`) | Uses your signed-in local `codex` CLI in read-only ephemeral mode. No API key needed. |
| `openrouter:<model>` | **OpenRouter** (200+ vision models) | Built-in live model browser in GUI. |
| `gemini:<model>` / `anthropic:<model>` / `openai:<model>` | **Direct Cloud APIs** | Streaming SSE; API keys stored in Ubuntu GNOME Keyring (`tuxdive key set <vendor>`). |
| `deepseek:<model>` / `groq:<model>` | **OpenAI-compatible cloud APIs** | Thin `httpx` SSE client. |
| `ollama:<model>` / `lmstudio:<model>` / `vllm:<model>` | **100% Local & Private** | No key, nothing leaves your computer; automatic Ollama discovery. |
| `fake:demo` | **Offline Scripted Demo** | Zero key, zero network. |

On first run (when `~/.config/skydive/config.toml` does not exist yet), TuxDive automatically picks `agy` → `codex`/`chatgpt` → configured API keys → `fake:demo`.

---

## Core Capabilities

### Five Operating Modes
- **Chat**: Conversational Markdown assistant with optional live screen vision.
- **Guide**: Explains steps in an Answer Card and draws click-through boxes, arrows, circles, and numbered steps — **every acting command is refused in code**.
- **Dry-Run** *(CLI & MCP default)*: Previews targets on the overlay without touching your desktop.
- **Background** *(GUI default)*: Operates UI controls via `agent-desktop`, AT-SPI2, or opt-in Browser CDP (`#N` controls) without moving your cursor.
- **Drive** *(opt-in)*: Full Ubuntu desktop control (X11 XTest + `xdotool`, or GNOME Wayland `RemoteDesktop` portal) with cooperative mouse pause, a check of the screen right before each click and after typing, and instant stop (`Esc ×2` on X11, `Ctrl+Shift+Esc` on Wayland).

### Offline Voice, Hands-Free Mode, Steering & Barge-In
- **Local STT**: `faster-whisper` (`local:tiny.en`, `local:base`, `local:large-v3-turbo`) and NVIDIA `parakeet:v3` (25 languages), auto-using CUDA when available or int8 CPU otherwise.
- **Local Neural TTS (`Kokoro-82M ONNX`)**: Runs on NVIDIA CUDA (~320 ms) and falls back automatically to multi-threaded CPU on laptops without a GPU, with warm voice presets and weighted voice blending.
- **Hands-Free `"Hey TuxDive"`**: Local Silero VAD + 60 s follow-up window (it opens while the result of a spoken task is still being checked) + spoken `"yes"`/`"no"` confirmation + silent-when-locked protection.
- **[Live companion](docs/live-companion.md)** lets you pause, correct a task, ask a separate question and follow progress in a floating panel. Start it with `tuxdive gui --compact`.
- **Mid-Task Steering & Barge-In**: Address TuxDive while a task is running (`"Hey TuxDive, pick the 2026 one"`) or type in the composer to drop the stale plan and pivot immediately. Start talking while TuxDive speaks and it goes quiet and listens (it subtracts what the speakers play from the microphone; `barge_in = false` turns this off). With loud speakers it can still cut itself off now and then; a headset avoids that.

### Safety, Privacy & Oversight (Enforced in Python)
- **Safer defaults**: `confirmations = true` and `default_mode = "background"` out of the box. Dangerous shell commands (`rm -rf`, `sudo`, `mkfs`, `dd if=`, pipe-to-shell) and coding-agent `delegate` actions **always** require interactive approval, even if confirmations are turned off.
- **Automatic Privacy Shield** (`privacy_shield = true`): Automatically blacks out password managers (`KeePassXC`, `Bitwarden`, `1Password`, `Seahorse`, etc.), separate `polkit`/sudo prompt windows, and custom `shield_apps` titles from screenshots and blocks input while they are focused. GNOME's own password dialog is drawn by the desktop itself, not as a window, so it is **not** hidden (it shows dots, not the password).
- **Last Check Before a Click**: Hides TuxDive's own overlay during captures and checks the local pixels around `(x, y)` immediately before clicking so a popup or layout shift at the last moment does not receive the click.
- **Confirmation Next to the Target**: Appears right beside the target control with a zoomed crop preview and hover-to-pause countdown.
- **Session Replay & Undo**: Inspect past runs in the GUI **Session Replay** timeline (with optional local `record_frames = true` screenshots and secret-scrubbed JSON export) and undo reversible steps via tray **Undo Last Step** or saying `"undo last step"`.

### Power-User & Developer Productivity
- **Offline Numbered Targets**: Say or type `"show numbers"`, `"click 12"`, `"type hello in 5"`, `"hide numbers"` with zero LLM calls.
- **Opt-In Browser CDP Bridge**: Run `tuxdive browser` (isolated profile on `127.0.0.1:9222`) with `browser_bridge = true` for direct background DOM `#N` actions in Chromium/Chrome. It talks to whatever browser listens on that port, so do not open the port on your everyday profile.
- **Optional Click Grounder**: Set `grounder = "vendor:model"` to double-check named pixel click targets with a dedicated vision model.
- **Voice-to-Coding-Agent Delegation**: Say `"Ask Claude Code to fix the tests in my TuxDive project"` (supports `claude`, `codex`, and `agy`) — always asks confirmation before letting the coding agent edit files.
- **Saved Workflows (Shareable)**: Record repeatable routines with trigger words and safety pause points, share them safely via `tuxdive workflows export` / `import`, or import a starter template by name (`tuxdive workflows import ubuntu-system-check`; all are in [`src/skydive/starter_workflows/`](src/skydive/starter_workflows/)).
- **Background Shell & GitHub Uploads**: Secret-redacted `run "command"` and fuzzy-matched `upload "folder" to "repo"` via `git` + `gh`.

---

## MCP Server & Claude Code Plugin

Print ready-to-paste configs for Claude Code, Cursor, Claude Desktop, and Codex CLI:

```bash
tuxdive mcp --print-config
```

Exposed MCP tools (always runs with `confirmations = true`, starting in `dry-run`):
- `skydive_observe` — Live JPEG screenshot + active app + AT-SPI2 `#N` controls
- `skydive_list_windows` — Visible Ubuntu windows and geometry
- `skydive_act` — Execute command lines (`screenshot_after=True` for single round-trip)
- `skydive_run_batch` — Execute 1–100 ordered commands and `sleep_ms` pauses with optional `screenshot_after=True`
- `skydive_annotate` — Draw click-through `box`, `highlight`, `circle`, `arrow`, `step`, `point`, `label`, or `clear` on the user's screen
- `skydive_run_task` / `skydive_decide` / `skydive_set_mode` / `skydive_stop`

Plugin metadata and skill instructions for Claude Code live in [.claude-plugin/plugin.json](.claude-plugin/plugin.json) and [.claude-plugin/skills/skydive-ubuntu/SKILL.md](.claude-plugin/skills/skydive-ubuntu/SKILL.md).

---

## CLI Quick Reference

```bash
tuxdive gui [--compact] [--fake]                  # Desktop app + tray + overlay
tuxdive sandbox                                   # Zero-key Offline Practice Sandbox
tuxdive run --text "..." [--mode background|drive|guide|dry-run] [--voice]
tuxdive setup {wayland|gpu} [--dry-run]           # Configure GNOME Wayland or NVIDIA CUDA 12
tuxdive browser [--port 9222]                     # Launch isolated Chromium/Chrome for CDP bridge
tuxdive doctor [--json] [--ping]                  # System & model readiness diagnostics
tuxdive bench [--json] [--suite ubuntu20] [--osworld PATH]  # Local latency, safety & OSWorld-format benchmarks
tuxdive mcp [--print-config]                      # Stdio MCP server
tuxdive serve [--host 127.0.0.1] [--port 8765]    # HMAC-SHA256 WebSocket Brain server
tuxdive workflows {list|show|remove|clear|export|import}
tuxdive key {list|set|delete} [vendor]
tuxdive notes {list|add|remove|clear} [App] [Note]
tuxdive replay [path]
tuxdive update [--check]                          # Install the latest release
tuxdive install-desktop [--desktop] [--autostart]
```

---

## Documentation

- [Setup, GPU/CPU Models & Configuration](docs/setup.md)
- [GNOME Wayland Architecture & Setup](docs/wayland.md)
- [Benchmarks & Evaluation](docs/benchmarks.md)
- [Hardware & OS Test Matrix](docs/hardware-matrix.md)
- [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Third-Party Notices](THIRD_PARTY_NOTICES.md)

## License

MIT — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
