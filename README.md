# Skydive Ubuntu

**Open-source, model-agnostic voice & screen computer-use agent built natively for Ubuntu Linux.**

Inspired by [Freefall](https://github.com/walidboulanouar/freefall) (macOS) and OpenAI Skydive, **Skydive Ubuntu** brings a native desktop AI companion and computer-use agent to Ubuntu (22.04 / 24.04+): a full ChatGPT/Gemini-style desktop app with a top-bar model picker, GNOME tray integration, transparent click-through Companion & Guide drawing overlay, GPU-accelerated offline voice transcription (<60 ms on RTX GPUs), fast screenshot-free `agent-desktop` accessibility targeting (`⚡ Fast Tree`), AT-SPI2 Background mode, X11 Drive execution, code-enforced SafetyGate, WebSocket Brain server, and a multimodal MCP server for Claude Code — working with **any model**.

---

## Highlights

### 1. Works With Any Model (`vendor:model`)
Switch models anytime from the top bar or CLI — zero vendor lock-in:

| Prefix | Backend | Notes |
|---|---|---|
| `agy:<model>` | **Google Antigravity CLI** (`agy:gemini-4-hydrogen`, `agy:gemini-4-carbon`, `agy:gemini-4-neon`) | Uses your signed-in local `agy` CLI (`--sandbox`, `--output-format stream-json`). No API key needed. |
| `openrouter:<model>` | **OpenRouter** (200+ vision models) | Built-in live model search in GUI (`openrouter:google/gemini-3.5-flash-lite`, `openrouter:anthropic/claude-haiku-5.5`, `openrouter:openai/gpt-6-luna`, `openrouter:qwen/qwen3.8-omni-flash`, …) |
| `gemini:<model>` | **Google Gemini API** | Native `0–1000` coordinate grounding (`norm1000`) & streaming SSE |
| `anthropic:<model>` | **Anthropic Claude Messages API** | Streaming SSE (`claude:` alias supported) |
| `openai:<model>` | **OpenAI Responses API** | Streaming SSE |
| `deepseek:<model>` / `groq:<model>` | **OpenAI-compatible cloud APIs** | Thin `httpx` SSE client |
| `ollama:<model>` / `lmstudio:<model>` / `vllm:<model>` | **100% Local & Private** | No API key; automatic Ollama model discovery |
| `fake:demo` | **Offline Scripted Demo** | Zero key, zero network |

> **Using Claude Code?** Instead of scraping or reusing OAuth tokens, Skydive exposes an official multimodal MCP server (`skydive mcp`) so Claude Code can directly see and safely operate your Ubuntu desktop through Skydive's SafetyGate.

---

### 2. Native Ubuntu Desktop App (`skydive gui`)
Built with PyQt5 (zero-`sudo` install on Ubuntu 24.04) and GNOME AppIndicator tray integration:

- **Full ChatGPT / Gemini-Style Window (`MainWindow`)**:
  - Collapsible sidebar with persistent multi-thread chat history (`~/.local/share/skydive/chats.json`)
  - Top-bar **Model Picker** + **All Models Browser** (live OpenRouter vision catalog, local Ollama discovery, custom `vendor:model` input, and one-click **Ping**)
  - **5-Mode Switcher**: `Chat` · `Guide` · `Dry-Run` · `Background` · `Drive`
  - **`⚡ Fast Tree` / `◉ Vision` Toggle**: switch between screenshot-free `agent-desktop` tree inspection and full pixel vision
  - Floating composer with Screen toggle, Whole Screen / Private App scope selector, Push-to-Talk mic button, Clear Ink, and Send
- **Compact Floating Bar (`skydive gui --compact`)** — quick command popover toggled from the GNOME top bar
- **Transparent Click-Through Companion Overlay**:
  - Animated Companion Orb (`Idle` / `Listening` voice rings / `Thinking` / `Working` / `Paused` / `Error` / `Done`)
  - Guide mode visual annotations (boxes, circles, arrows, numbered step badges, floating Markdown Answer Card)
  - Interactive Confirmation Pill before irreversible actions
- **4-Step Onboarding Wizard & Settings Dialog** — configure planner, decider, STT engine, API keys in **Ubuntu GNOME Keyring** (`libsecret`), and per-app notes

---

### 3. Five Safe Operating Modes

| Mode | What It Does | Injects Mouse/Keys? |
|---|---|---|
| **Chat** | Conversational assistant with optional live screen vision & Markdown streaming | No |
| **Guide** | Explains how to do something in an Answer Card and draws boxes/arrows/steps on screen | **Refused in code** |
| **Dry-Run** *(CLI default)* | Plans actions and previews them on the overlay without touching your desktop | No |
| **Background** *(GUI default)* | Operates UI controls directly via Ubuntu **AT-SPI2** (`press #N`, `type #N`, `focus #N`) without moving your cursor | Element actions only (no cursor hijack) |
| **Drive** | Full Ubuntu desktop control via X11 XTest + `xdotool`; moving your mouse or typing immediately pauses the agent | Yes (with Takeover Pause & `Esc ×2` KillSwitch) |

---

### 4. Sub-Second Execution & Vision Strategy

Skydive combines four speed layers so common tasks finish in milliseconds instead of waiting on slow screenshot loops:

1. **Instant Commands (<5 ms, Zero LLM, Zero Screenshot)** — matched locally before calling any model:
   - Apps & URLs: `"open firefox"`, `"open youtube in firefox"`, `"hey, open Firefox and in Firefox open YouTube"`, `"open github.com in chrome"`, `"open Downloads"`, `"open settings"`
   - Navigation & edits: `"scroll down"`, `"scroll up 5"`, `"page down"`, `"again"`, `"a little more"`, `"next tab"`, `"previous tab"`, `"zoom in"`, `"zoom out"`, `"find"`, `"go back"`, `"reload"`, `"new tab"`, `"undo"`, `"press ctrl+t"`, `"click"`, `"double click"`, `"right click"`, `"type hello"`
2. **`⚡ Fast Tree` Mode (`tree_first = true`, Zero Screenshot when AT-SPI is available)**:
   - Queries the `agent-desktop` CLI (native Ubuntu AT-SPI2) to extract numbered interactive UI controls (`#1`, `#2`, …) with **no JPEG capture or upload** — especially fast with `agy` CLI.
   - Automatically falls back to full screenshot vision when an app doesn't expose accessible controls (e.g., Snap Firefox web content, canvases) or in `Guide` mode.
3. **`◉ Vision` Hybrid Mode (Screenshot + Native AT-SPI2 `#N`)**:
   - Captures via `mss` (X11) or Wayland fallback with a grayscale **ChangeGate** and **Private App masking**, paired with the native AT-SPI2 `#N` element table.
   - Streams LLM output line-by-line so command #1 executes while command #2 is still generating.
4. **Warm `agy` process (GUI)**: the app keeps one idle `agy` process ready (~330 MB RAM), cutting a simple planner request from ~9 s to ~4–5 s. Each process serves one request, then is replaced.

**Instant searches & same tab** — `"search cricket videos on YouTube"`, `"open YouTube and search …"` (YouTube, Google, GitHub, Reddit, Wikipedia) need no LLM. Add `"in the same tab"` to reuse the browser's current tab: Skydive briefly focuses the browser and uses `Ctrl+L` (also in Background mode). Planner command: `open "https://…" in "Firefox" same tab`.

**Browsers in Drive mode** — Skydive skips the accessibility tree (slow, and empty for web pages) and uses a screenshot taken once the page has settled. Tasks on a known site start by opening the right page without reading the screen. The model must name every button it clicks; Send / Delete / Pay / Create-type and unnamed buttons ask first. Moving the mouse stops the agent only while it is clicking or typing.

**Apps without a usable accessibility tree** (Antigravity, VS Code and other Electron apps) — Skydive detects this and uses a screenshot instead. While typing it checks that the first characters actually appear, and after typing it looks at the result before reporting success. `"open <app> and …"` opens the app immediately, without a model call.

**Memory** (`~/.local/share/skydive/memory.json`, mode 0600) — the last 8 requests (12 h) are given to the model so "that video" or "the same tab" make sense. Say `"remember that …"`, `"what do you remember?"`, `"forget …"` or `"forget everything"`. Memory is sent to your selected model; passwords and keys are refused.

**Honest results** — a task is never reported as done right after a failed action; the model must recover or report the failure.

---

### 5. Offline GPU-Accelerated Voice Pipeline (<60 ms STT)

- Native PipeWire / PulseAudio capture via `parecord` (16 kHz mono PCM, RMS level meter, VAD utterance detection) — zero C-compiler dependencies.
- Global **Push-to-Talk (`Ctrl+Space`)** via X11 XRecord, plus the GUI **Talk** button.
- Pre-warmed in the background on startup so your first voice command runs immediately:

| STT Spec | Engine | Hardware / Key | Measured Latency (2s clip)* |
|---|---|---|---|
| `local:tiny.en` | `faster-whisper` (FP16 CUDA / int8 CPU) | Offline, auto-uses NVIDIA GPU | **~19 ms** (RTX 3050 Ti) |
| `local:base` *(default)* | `faster-whisper` (FP16 CUDA / int8 CPU) | Offline, auto-uses NVIDIA GPU | **~59 ms** (RTX 3050 Ti) |
| `local:large-v3-turbo` | `faster-whisper` (int8/FP16 CUDA) | Offline, NVIDIA GPU, 1.6 GB download | **~360 ms** (RTX 3050 Ti), most accurate with accents and app names; set `stt_language = "en"` |
| `parakeet:v3` / `parakeet:v2` | NVIDIA Parakeet TDT 0.6B int8 (`onnx-asr`, 25 languages) | Offline CPU / CUDA | **~132–192 ms** (Ryzen 7 CPU) |
| `whisper-local` | Loopback-only HTTP server (`127.0.0.1:8178`) | Local daemon | Depends on server |
| `groq:whisper-large-v3-turbo` | Groq Whisper API | `GROQ_API_KEY` | Cloud (~250–400 ms) |
| `openai:gpt-4o-mini-transcribe` | OpenAI Audio API | `OPENAI_API_KEY` | Cloud |
| `gemini:gemini-3.5-flash-lite` | Gemini Inline Audio | `GEMINI_API_KEY` | Cloud |

*\*Measured on Ubuntu 24.04 with NVIDIA RTX 3050 Ti (4 GB VRAM, ~324 MiB used for `local:base`) + AMD Ryzen 7 6800H. End-to-end voice-to-instant-action (`"open youtube in firefox"`) completes in **~108 ms**.*

Optional offline spoken replies via Ubuntu `spd-say` / `espeak-ng` (`speak_replies = true`).

---

### 6. Defense-in-Depth Safety Gate (Enforced in Code)

Safety rules live in Python code ([src/skydive/safety/gate.py](src/skydive/safety/gate.py)) — models cannot bypass them:

- **Hard-denied patterns**: destructive Linux commands (`rm -rf`, `sudo`, `mkfs`, `dd if=`, `curl | sh`, `chmod -R 777 /`, etc.)
- **Always-confirmed actions**: closing/quitting (`Alt+F4`, `Ctrl+Q`, `Ctrl+W`), permanent delete (`Shift+Delete`), screen lock (`Super+L`), send shortcuts (`Ctrl+Return`), multi-line typing, password fields, and risky buttons (`Send`, `Delete`, `Pay`, `Submit`)
- **Guide mode invariant**: every input-injecting command is rejected in code
- **KillSwitch & Takeover Pause**: press **`Esc` twice within 1 second** to abort immediately and release all held keys/buttons; moving your mouse or typing in Drive mode pauses the agent automatically
- **Private Mode**: restricts both screenshots (black-masked outside target window) and AT-SPI2 inspection to a single chosen app
- **Explicit Consent & Keyring Storage**: discloses hosted endpoints before first upload; stores API keys in Ubuntu GNOME Keyring and redacts secrets from logs/errors

---

## Quick Start

```bash
# 1. Install (.venv with PyQt5, local STT, MCP, dev tools — no sudo required)
./scripts/install.sh

# 2. Optional: enable NVIDIA RTX CUDA 12 GPU acceleration for faster-whisper
uv pip install --python .venv/bin/python nvidia-cublas-cu12 nvidia-cudnn-cu12

# 3. Verify your Ubuntu stack (display, XTest, XRecord, AT-SPI2, mic, keyring, GUI)
skydive doctor

# 4. Run the zero-key offline demo
skydive demo
skydive demo --guide

# 5. Launch the native desktop app
skydive gui
```

### Add Desktop Shortcut & Activities Launcher

```bash
# Add to Ubuntu Activities launcher + trusted ~/Desktop/Skydive_Ubuntu.desktop shortcut
skydive install-desktop --desktop

# Also launch automatically when you log into Ubuntu
skydive install-desktop --desktop --autostart
```

The desktop launcher uses [scripts/launch-gui.sh](scripts/launch-gui.sh), which safely loads your shell environment exports, adds `~/.local/bin` to `PATH`, exposes `.venv` NVIDIA CUDA libraries for GPU STT, and writes logs to `~/.local/share/skydive/gui.log`.

---

## Using Models & API Keys

Store API keys securely in **Ubuntu GNOME Keyring** (or export them in your shell / `~/.config/skydive/.env`):

```bash
skydive key set openrouter   # or gemini, anthropic, openai, deepseek, groq
skydive key list
skydive models               # list all vendor prefixes, presets, and local Ollama models
skydive doctor --ping        # verify active model responds
```

Run tasks directly from the terminal (`--dry-run` by default; pass `--mode background` or `--live` for Drive mode):

```bash
# Google Antigravity CLI (no API key needed when signed into `agy`)
skydive run --provider agy:gemini-4-hydrogen --text "open youtube in firefox" --mode background

# OpenRouter (fast direct vision)
skydive run --provider openrouter:google/gemini-3.5-flash-lite --text "summarize this window" --mode guide

# Direct Google Gemini / Anthropic Claude / OpenAI
skydive run --provider gemini:gemini-3.5-flash-lite --text "open Firefox and search Ubuntu 24.04"
skydive run --provider anthropic:claude-haiku-5.5 --text "open Settings"
skydive run --provider openai:gpt-6-luna --text "scroll down"

# 100% Local Ollama (nothing leaves your Ubuntu machine)
skydive run --provider ollama:qwen3.5:9b --max-width 960 --text "open Calculator"

# Voice input from Ubuntu microphone (offline GPU Whisper by default)
skydive run --voice --stt local:base --provider agy:gemini-4-hydrogen --mode background

# Private Mode (restrict screenshot + AT-SPI2 to one app)
skydive run --private Firefox --mode background --text "open a new tab"
```

---

## Claude Code / Cursor / Codex MCP Integration

Skydive ships a stdio MCP server (`skydive mcp`) that automatically restores your Ubuntu X11/D-Bus session variables even when spawned from a stripped MCP environment.

### Connect to Claude Code (One Command)

```bash
claude mcp add -s user skydive -- /path/to/Skydive_Ubuntu/.venv/bin/skydive mcp
claude mcp get skydive   # verify: Status: Connected
```

### Generic MCP JSON Config (Cursor / Codex / Other Clients)

```json
{
  "mcpServers": {
    "skydive": {
      "command": "/path/to/Skydive_Ubuntu/.venv/bin/skydive",
      "args": ["mcp"]
    }
  }
}
```

### Exposed MCP Tools

| Tool | Description |
|---|---|
| `skydive_observe` | Captures live JPEG screenshot (`ImageContent`), active app, mode, and AT-SPI2 `#N` UI elements (supports `private_app` and `include_screenshot`) |
| `skydive_list_windows` | Lists visible Ubuntu desktop windows (app, title, PID, geometry, active flag) |
| `skydive_run_task` | Runs a natural-language task through Skydive's instant commands / planner + SafetyGate |
| `skydive_act` | Executes explicit Skydive command lines (`open`, `click`, `press #N`, `type #N`, `scroll`, …) validated by SafetyGate |
| `skydive_decide` | Runs the configured risk decider on a proposed action |
| `skydive_set_mode` | Switches mode: `dry-run` (default), `background`, `guide`, or `drive` |
| `skydive_stop` | Triggers emergency KillSwitch and releases all held keys/mouse buttons |

---

## CLI Reference

```bash
skydive gui [--compact] [--fake]                 # Launch full GUI (or compact floating bar)
skydive demo [--guide]                           # Offline zero-key scripted demo
skydive run [--text "..." | --voice | --voice-file a.wav] [--mode dry-run|background|drive|guide] [--live] [--private App]
skydive doctor [--ping | --ping-spec vendor:model]
skydive models                                   # List vendors, presets, and local Ollama models
skydive key {list|set|delete} [vendor]           # Manage API keys in Ubuntu GNOME Keyring
skydive notes {list|add|remove|clear} [App] [Note]
skydive replay [path]                            # Print six-clock latency breakdown of a run
skydive serve [--host 127.0.0.1] [--port 8765]   # Start HMAC-authenticated WebSocket Brain server
skydive mcp                                      # Run stdio MCP server
skydive install-desktop [--desktop] [--autostart]
```

---

## Configuration

Saved at `~/.config/skydive/config.toml` (editable in GUI **Settings** or directly):

```toml
provider = "agy:gemini-4-hydrogen"   # Any vendor:model spec
decider = "local"                    # local | structured:vendor:model
stt = "local:base"                   # local:base | local:tiny.en | parakeet:v3 | groq:... | openai:... | gemini:...
stt_language = ""                    # Optional ISO 639-1 hint (e.g. "en", "hi")
speak_replies = false                # Spoken TTS replies via spd-say / espeak-ng
default_mode = "background"          # background | dry-run | drive | guide
tree_first = true                    # Fast screenshot-free agent-desktop tree mode (auto-falls back to vision)
confirmations = true
max_width = 1280
jpeg_quality = 75
talk_shortcut = "ctrl+space"
```

Environment overrides: `SKYDIVE_PROVIDER`, `SKYDIVE_DECIDER`, `SKYDIVE_STT`, `SKYDIVE_STT_LANGUAGE`, `SKYDIVE_<VENDOR>_BASE_URL`.

---

## Architecture & Project Layout

```text
Skydive_Ubuntu/
├── scripts/
│   ├── install.sh              # Zero-sudo .venv setup + ~/.local/bin/skydive + desktop entry
│   └── launch-gui.sh           # Environment & CUDA-aware GUI launcher (logs to ~/.local/share/skydive/gui.log)
├── src/skydive/
│   ├── cli.py                  # `skydive` CLI entrypoint
│   ├── config.py               # XDG paths, TOML config, starter presets, env overrides
│   ├── commands.py             # Streaming LineParser, norm1000 scaling, #N elements, browser-targeted open
│   ├── instant.py              # Sub-5ms instant Ubuntu commands (no LLM, no screenshot)
│   ├── chat_store.py           # Persistent multi-thread chat history
│   ├── secrets.py / consent.py / notes.py / telemetry.py
│   ├── providers/              # agy, openai, anthropic, gemini, openai_compat (OpenRouter/Ollama/…), fake
│   ├── decide/                 # local (offline floor) & structured (JSON LLM decider)
│   ├── safety/                 # SafetyGate (deny/confirm rules) & KillSwitch (Esc x2 + takeover pause)
│   ├── brain/                  # Prompt builder & streaming BrainAgent loop (Fast Tree + Vision + Chat)
│   ├── audio/                  # PipeWire parecord recorder, GPU/CPU offline & cloud STT, spd-say TTS
│   ├── ubuntu/                 # env, mss/Wayland capture + ChangeGate, AT-SPI2, agent_desktop, XTest/xdotool, XRecord hotkeys
│   ├── gui/                    # PyQt5 MainWindow, ModelBrowser, Popover, Companion Overlay, Settings, Onboarding, Tray
│   ├── server/                 # HMAC-SHA256 WebSocket Brain server
│   └── mcp/                    # Multimodal FastMCP stdio server
└── tests/                      # Unit & integration tests (pytest + ruff)
```

---

## X11 vs Wayland on Ubuntu

- **Ubuntu on Xorg (X11)** *(recommended, full feature set)*: fast `mss` screen capture, Private single-window masking, XTest + `xdotool` Drive input, XRecord global `Ctrl+Space` Push-to-Talk & `Esc ×2` KillSwitch, AT-SPI2 + `agent-desktop` Background mode, click-through overlay.
- **Ubuntu on Wayland**: AT-SPI2 Background mode, `agent-desktop` Fast Tree mode, Chat, and Guide overlay work natively. For Drive mode and full-screen capture, install `grim` / `gnome-screenshot` and `wtype` / `ydotool`, or switch to *Ubuntu on Xorg* at the login screen for full global hotkey & XTest support.

---

## Development & Testing

```bash
make test    # Run pytest test suite
make lint    # Run ruff lint checks
make doctor  # Inspect Ubuntu desktop capabilities
make gui     # Launch desktop GUI
```

---

## License

MIT
