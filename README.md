# Skydive Ubuntu

**Open-source, model-agnostic voice & screen computer-use agent built natively for Ubuntu Linux.**

Inspired by [Freefall](https://github.com/walidboulanouar/freefall) (macOS) and OpenAI Skydive, **Skydive Ubuntu** brings a native desktop AI companion and computer-use agent to Ubuntu (22.04 / 24.04+): a full ChatGPT/Gemini-style desktop app with a top-bar model picker, GNOME tray integration, transparent click-through Companion & Guide drawing overlay, GPU-accelerated offline voice transcription (<60 ms on RTX GPUs), local GPU neural speech (Kokoro-82M ONNX), local hands-free `"Hey Skydive"` wake-word mode with concise spoken results, fast screenshot-free `agent-desktop` accessibility targeting (`⚡ Fast Tree`) with hybrid auto-vision escalation, AT-SPI2 Background mode, X11 Drive execution, background shell & GitHub uploads, persistent memory & reusable Saved Workflows, code-enforced SafetyGate, WebSocket Brain server, and a multimodal MCP server for Claude Code — working with **any model**.

---

## Highlights

### 1. Works With Any Model (`vendor:model`)
Switch models anytime from the top bar, Settings, or CLI — zero vendor lock-in:

| Prefix | Backend | Notes |
|---|---|---|
| `agy:<model>` | **Google Antigravity CLI** (`agy:gemini-4-hydrogen`, `agy:gemini-4-carbon`, `agy:gemini-4-neon`; `antigravity:` alias) | Uses your signed-in local `agy` CLI (`--sandbox`, `--input-format`/`--output-format stream-json`). No API key needed. |
| `openrouter:<model>` | **OpenRouter** (200+ vision models) | Built-in live model search in GUI (`openrouter:google/gemini-3.5-flash-lite`, `openrouter:anthropic/claude-haiku-5.5`, `openrouter:openai/gpt-6-luna`, `openrouter:qwen/qwen3.8-omni-flash`, …) |
| `gemini:<model>` | **Google Gemini API** (`google:` alias) | Native `0–1000` coordinate grounding (`norm1000`) & streaming SSE |
| `anthropic:<model>` | **Anthropic Claude Messages API** (`claude:` alias) | Streaming SSE |
| `openai:<model>` | **OpenAI Responses API** | Streaming SSE |
| `deepseek:<model>` / `groq:<model>` | **OpenAI-compatible cloud APIs** | Thin `httpx` SSE client |
| `ollama:<model>` / `lmstudio:<model>` / `vllm:<model>` / `openai-compatible:<model>` | **100% Local & Private** | No API key required; automatic Ollama model discovery via `/api/tags` |
| `fake:demo` | **Offline Scripted Demo** | Zero key, zero network |

- **First-run auto-selection**: when no `~/.config/skydive/config.toml` exists yet, Skydive automatically picks `agy:gemini-4-hydrogen` if `agy` is installed, else the first vendor with a configured API key (`openrouter` → `gemini` → `anthropic` → `openai` → `deepseek`), falling back to `fake:demo`.
- **Warm `agy` process (GUI)**: keeps one idle `agy` subprocess ready (~330 MB RAM), cutting a simple planner request from ~9 s to ~4–5 s. Each process serves exactly one turn and is replaced so no context leaks.

> **Using Claude Code?** Instead of scraping or reusing OAuth tokens, Skydive exposes an official multimodal MCP server (`skydive mcp`) so Claude Code can directly see and safely operate your Ubuntu desktop through Skydive's SafetyGate.

---

### 2. Native Ubuntu Desktop App (`skydive gui`)
Built with PyQt5 (zero-`sudo` install on Ubuntu 24.04; optional `gui-qt6` extra for PyQt6) and GNOME AppIndicator tray integration:

- **Full ChatGPT / Gemini-Style Window (`MainWindow`)**:
  - Collapsible sidebar with persistent multi-thread chat history (up to 60 threads in `~/.local/share/skydive/chats.json`)
  - Top-bar **Model Picker** + **All Models Browser** (live OpenRouter vision catalog, local Ollama discovery, custom `vendor:model` input, and one-click **Test / Ping**)
  - **5-Mode Switcher**: `Chat` · `Guide` · `Dry-Run` · `Background` · `Drive`
  - **`⚡ Fast Tree` / `◉ Vision` Toggle**: switch between screenshot-free `agent-desktop` tree inspection (`tree_first = true`) and full pixel vision
  - Floating composer with Screen toggle, Whole Screen / Private App scope selector, one-click **Talk** (or **Say “Hey Skydive”**) mic button, Clear Ink, and Send / Stop
- **Compact Floating Bar (`skydive gui --compact`)** — quick command popover toggled from the GNOME top bar
- **Transparent Click-Through Companion Overlay**:
  - Animated Companion Orb (`Idle` / `Listening` voice rings / `Thinking` / `Working` / `Paused` / `Error` / `Done`)
  - Guide mode visual annotations (`box`, `highlight`, `circle`, `arrow`, numbered `step` badges, `point`, `label`, and floating Markdown Answer Card)
  - Interactive 60 s Confirmation Pill before risky actions (clickable or answerable by voice with `"yes"` / `"no"`)
- **4-Step Onboarding Wizard & 2-Tab Settings Dialog** (`General` & `Advanced`) — configure planner, mode, API keys in **Ubuntu GNOME Keyring** (`libsecret`), STT, hands-free voice, Kokoro neural voice & live **Test** preview, screen scope, and system diagnostics

---

### 3. Five Operating Modes

| Mode | What It Does | Injects Mouse/Keys? |
|---|---|---|
| **Chat** | Conversational Markdown assistant with optional live screen vision | No |
| **Guide** | Explains how to do something in an Answer Card and draws boxes/arrows/steps on screen | **Refused in code** |
| **Dry-Run** *(CLI & MCP default)* | Plans actions and previews targets on the overlay without touching your desktop | No |
| **Background** *(GUI default)* | Operates UI controls via `agent-desktop` / Ubuntu **AT-SPI2** (`press #N`, `type #N`, `focus #N`), `open`, `run`, and `upload` without moving your cursor | Element actions only (no cursor hijack) |
| **Drive** *(opt-in via `allow_drive_mode`)* | Full Ubuntu desktop control via X11 XTest + `xdotool` (or Wayland `wtype`) with window pinning so Skydive never types into itself | Yes (with Takeover Pause & `Esc ×2` KillSwitch) |

In **Drive** mode, pressing any key stops the agent immediately. Using your mouse only makes it wait: clicking and typing continue once the mouse has been still for 1 second. If you clicked or scrolled meanwhile, Skydive looks at the screen again first. Background work (`run`, `upload`, `open`) is not interrupted.

---

### 4. Sub-Second Execution, Smart Vision & Reliable Verification

Skydive stacks multiple speed and reliability layers so common tasks finish in milliseconds instead of waiting on slow screenshot loops:

1. **Instant Commands (<5 ms, Zero LLM, Zero Screenshot)** — matched locally before calling any model:
   - Apps, folders & URLs: `"open firefox"`, `"open youtube in firefox"`, `"hey, open Firefox and in Firefox open YouTube"`, `"open github.com in chrome"`, `"open Downloads"`, `"open settings"`
   - Direct site searches: `"search cricket videos on YouTube"`, `"open YouTube and search …"` (YouTube, Google, GitHub, Reddit, Wikipedia)
   - Same-tab reuse: append `"in the same tab"` to load a URL in the browser's current tab via `Ctrl+L` (works in Background mode too; planner command: `open "https://…" in "Firefox" same tab`)
   - Navigation & edits: `"scroll down"`, `"scroll up 5"`, `"page down"`, `"half a page down"`, `"again"`, `"a little more"` (within 15 s), `"next tab"`, `"previous tab"`, `"zoom in"`, `"zoom out"`, `"find"`, `"go back"`, `"go forward"`, `"reload"`, `"new tab"`, `"undo"`, `"press ctrl+t"`, `"click"`, `"double click"`, `"right click"`, `"type hello"`
2. **Pre-Launch & Turn-1 Screen Skip**:
   - `"open <app> and …"` opens the target app immediately before Turn 1 instead of spending an LLM turn on it.
   - Pure open, known-site, and file/git tasks skip capturing the screen on Turn 1 and jump straight to `open` / `run` / `upload`.
3. **`⚡ Fast Tree` Mode (`tree_first = true`, Zero Screenshot when AT-SPI is usable)**:
   - Queries `agent-desktop snapshot` with screen bounds, static text, sibling form labels, deep window trees, and open popup menu surfaces (`--surface menu`) to extract numbered interactive controls (`#1`, `#2`, …) with **no JPEG capture or vision upload**.
   - Automatically detects browsers, Electron apps, and custom/unexposed popups whose accessibility trees lack usable named controls (e.g., Antigravity, VS Code, or owner-drawn menus) and escalates directly to pixel vision.
4. **`◉ Vision` Hybrid Mode (Screenshot + AT-SPI2 `#N` + Streaming Dispatch)**:
   - Captures via `mss` (X11) or `grim`/`gnome-screenshot` (Wayland) with a 64×36 grayscale **ChangeGate**, `wait_until_settled()` page-load detection, **Private App masking**, and `inspect X Y W H` zoom crops, paired with native AT-SPI2 `#N` controls.
   - Streams plain-text command lines from the LLM so command #1 executes while command #2 is still generating, with automatic `0–1000` (`norm1000`) coordinate scaling for Gemini, Qwen3-VL, and Holo models.
5. **Verified Typing & Honest Results**:
   - In Drive mode, typing sends a 12-character probe and diffs idle vs. post-probe frames (ignoring already-animating regions like playing videos) to verify a text field actually has focus before typing the rest.
   - A task is never marked `done` right after a failed action, unread `run` output, unseen typed text, or an unchanged screen — the model must verify, recover, or report `FAILED`.

---

### 5. Offline GPU Voice Pipeline, Hands-Free Mode & Spoken Results

- **Capture & Shortcuts**: Native PipeWire / PulseAudio capture via `parecord` (16 kHz mono PCM, RMS level meter, zero C-compiler deps), global **Push-to-Talk (`Ctrl+Space`)** via X11 XRecord, plus a one-click **Talk** button (automatically sends when you stop speaking).
- **Pre-warmed STT**: The configured local speech model warms on a background thread at GUI startup with vocabulary hints for Ubuntu apps and common site names.

| STT Spec | Engine | Hardware / Key | Measured Latency (2s clip)* |
|---|---|---|---|
| `local:base` *(default)* | `faster-whisper` (FP16 CUDA / int8 CPU) | Offline, auto-uses NVIDIA GPU | **~59 ms** (RTX 3050 Ti) |
| `local:tiny.en` | `faster-whisper` (FP16 CUDA / int8 CPU) | Offline, auto-uses NVIDIA GPU | **~19 ms** (RTX 3050 Ti) |
| `local:large-v3-turbo` | `faster-whisper` (int8_float16 CUDA / int8 CPU) | Offline, NVIDIA GPU, ~1.6 GB download | **~360 ms** (RTX 3050 Ti), best for accents & app names; set `stt_language = "en"` |
| `parakeet:v3` / `parakeet:v2` | NVIDIA Parakeet TDT 0.6B int8 (`onnx-asr`, 25 languages) | Offline CPU / CUDA | **~132–192 ms** (Ryzen 7 CPU) |
| `whisper-local` | Loopback-only HTTP server (`127.0.0.1:8178`) | Local daemon | Depends on server |
| `groq:whisper-large-v3-turbo` | Groq Whisper API | `GROQ_API_KEY` | Cloud (~250–400 ms) |
| `openai:gpt-4o-mini-transcribe` | OpenAI Audio API | `OPENAI_API_KEY` | Cloud |
| `gemini:gemini-3.5-flash-lite` | Gemini Inline Audio | `GEMINI_API_KEY` | Cloud |

*\*Measured on Ubuntu 24.04 with NVIDIA RTX 3050 Ti (4 GB VRAM, ~324 MiB used for `local:base`) + AMD Ryzen 7 6800H. End-to-end voice-to-instant-action (`"open youtube in firefox"`) completes in **~108 ms**.*

- **Hands-Free Voice** (`hands_free = false` by default; enable in **Settings → General**):
  - Strictly requires a **local STT backend** (`local:*`, `parakeet:*`, `whisper-local`) so room audio never leaves your computer. Uses Silero VAD (32 ms frames, pre-roll, speaker-level gating); speech not addressed to Skydive is dropped immediately and never logged or sent.
  - Say `"Hey Skydive, open Firefox"` (sends when you pause), or `"Hey Skydive"` alone to hear a chime and wait for your request. Unfinished sentences ending in `"and"`, `"to"`, etc. wait for the rest.
  - After a hands-free task finishes, Skydive keeps listening for **60 seconds** (`follow_up_seconds = 60`, `0` = off) so follow-ups need no wake phrase; requests that could do harm (`delete this`, `send it`, `pay`, `upload`, …) only need a spoken "yes", and `"that's all"` ends follow-up early.
  - Say `"stop"` while a task is running, and `"yes"` / `"no"` when Skydive asks to confirm (it speaks the prompt aloud). Ignored while the Ubuntu screen is locked (`loginctl LockedHint`).
- **Spoken Results** (`speak_replies = false` by default; **Kokoro-82M ONNX** neural voice on the NVIDIA GPU):
  - Uses **`kokoro-onnx`** (`kokoro-v1.0.onnx` + `voices-v1.0.bin`, ~338 MB in `~/.local/share/skydive/kokoro/`), on NVIDIA CUDA (`~320 ms` for a 2.6 s reply on an RTX 3050 Ti, ~630 MiB VRAM — ~1.7 GiB total alongside `faster-whisper` `large-v3-turbo`), streaming 24 kHz PCM directly to `paplay` / `aplay`.
  - Defaults to `af_heart` (warm, natural US female voice) and includes curated warm female presets (`af_heart`, `af_bella`, `af_nicole`, `af_sarah`, `af_sky`, `bf_emma`, `bf_isabella`, `hf_alpha`, `hf_beta`) plus **weighted voice blending** (e.g. `af_heart:0.75+hf_alpha:0.25`) and speed control (`tts_speed`), all previewable from **Settings → General → Voice → Test**.
  - Everything is spoken on your computer: no account, no credits, nothing sent out. The voice runs **only on the GPU**; if the GPU cannot be used, Skydive shows why instead of switching to a slower or robotic voice. The plain system voice (`spd-say` / `espeak-ng`) is available only if you pick it in Settings.
  - Speaks as little as possible so it doesn't get in the way: just "Done." for tasks taking longer than 5 seconds, and one short sentence (≤90 chars) for failures, follow-up questions, or answers to voice requests. Quick tasks and typed questions stay silent.
  - Automatically strips Markdown, URLs, long file paths, and email addresses, never reads aloud password/OTP/token/secret details, stays silent while the screen is locked, mutes the mic while speaking, and stops immediately on `Esc ×2` or the talk shortcut.

---

### 6. Background Shell, GitHub Uploads, Persistent Memory & Saved Workflows

- **Background Shell (`run "command"`)**: Runs commands in the background from `$HOME` without opening or hijacking a terminal window (120 s timeout, secret-redacted output, process-group kill on Stop). Destructive commands are always hard-blocked; plain read-only checks (`ls`, `pwd`, `df`, `du`, `git status`/`log`/`branch`/`remote`, …) run without prompting; state-changing commands and typing into an open terminal window ask first when `confirmations = true`.
- **Window targeting (`open W2`, `close W2`)**: Every open window has a short id that stays the same while Skydive runs, and the model picks windows by id instead of by look-alike titles. `close` (and `Alt+F4`) is sent to exactly one window and then checked: if the window is still there, for example because it asks to save, the task is not reported as done. If a spoken name fits several windows equally well, Skydive never guesses which one to close. Window titles are sent to the model only for terminals, the front window, and apps with several windows open.
- **Apps on a folder (`open "Antigravity" in "~/path"`)**: starts an app on a folder or file. If a `run` command opens an app window, Skydive continues right away and leaves the app running.
- **Loosely spoken names**: `"open desktop slash personal project slash REA"`, `"open REA terminal"` and `"open personal projects"` find the folder, window or app; exact names win over partial ones. If an instant command doesn't work as spoken, the request goes to the model instead of stopping.
- **GitHub Uploads (`upload "folder" to "repo"`)**: Handles requests like `"Upload my skydive ubuntu folder to the skydive ubuntu GitHub repo"` using `git` and your signed-in `gh` CLI. Fuzzy-matches loosely dictated folder and repository names, refuses broad roots (`/`, `~`, `Desktop`, `Documents`, `Downloads`), respects `.gitignore` and default excludes (`.venv/`, `node_modules/`, `__pycache__/`, `.env`), enforces GitHub's 100 MB file limit, scans for secret filenames and credential token patterns, previews file count / size / public-or-private status / key warnings when `confirmations = true`, never force-pushes, and verifies the pushed commit SHA on GitHub via `git ls-remote`.
- **Persistent Memory (`~/.local/share/skydive/memory.json`, mode `0600`)**: Feeds the last **8 requests** (within 12 hours) and up to **50 user-saved facts** into planner and chat prompts so `"that video"` or `"the same tab"` resolve naturally. Say `"remember that …"`, `"what do you remember?"`, `"forget …"`, or `"forget everything"`. Passwords and API keys are refused; on-screen text can never write facts.
- **Saved Workflows (`~/.local/share/skydive/workflows.json`, mode `0600`)**: Stores repeatable multi-step routines (with trigger keywords, required variable inputs, step-by-step instructions, and safety pause points such as captcha/login/payment). Say `"save this workflow as <name>"`, `"list workflows"`, or `"forget workflow <name>"` — or manage them via `skydive workflows`. When you later ask to repeat a saved routine, Skydive asks only for missing run-specific inputs (e.g. route/date/train) and follows the saved steps automatically.

---

### 7. Defense-in-Depth Safety Gate & Privacy (Enforced in Code)

Safety rules live in Python ([src/skydive/safety/gate.py](src/skydive/safety/gate.py)) — models cannot override them:

- **Dangerous commands always ask yes or no, even with `confirmations = false`**: administrator and destructive Linux commands (`rm -rf`, `sudo`, `pkexec`, `doas`, `mkfs`, `dd if=`, fork bombs, `curl`/`wget` piped to shell/interpreter, `chmod -R 777 /`, `shutdown`/`reboot`, self-spawning `skydive --no-confirm`), evaluated after NFKC Unicode normalization and quote/backslash de-obfuscation. `sudo` then uses the password saved in **Settings → General** (kept in GNOME Keyring, never sent to the model), or asks for it in its own window if none is saved. MCP and WebSocket clients cannot approve these.
- **Optional confirmations** (`confirmations = false` by default in GUI/CLI; enable in **Settings → General** or `confirmations = true`): state-changing `run` commands, GitHub `upload`, typing/pressing into an open terminal, closing/quitting (`close`, `Alt+F4`, `Ctrl+Q`, `Ctrl+W`, `Ctrl+F4`), permanent delete (`Shift+Delete`), screen lock (`Super+L`), send shortcuts (`Ctrl+Return`, `Alt+Return`), multi-line typing, password fields, risky buttons/dialogs (`Send`, `Delete`, `Pay`, `Submit`, `Create repository`, …), and unnamed pixel clicks in browsers.
- **External clients are always checked**: MCP (`skydive mcp`) and WebSocket (`skydive serve`) force `confirmations = true` regardless of `config.toml` (MCP has no confirmation prompt, so risky actions are refused).
- **Deterministic local floor + optional LLM decider**: `decider = "local"` (default) or `structured:vendor:model`; an LLM decider can never lower the local risk floor.
- **Guide mode invariant**: Every mutating command is rejected in both `SafetyGate` and `UbuntuExecutor`.
- **KillSwitch & Takeover Pause**: Press **`Esc` twice within 1 second** to abort immediately and release every held key/mouse button (`release_all()`).
- **Private Mode (fail-closed)**: Blacks out every pixel outside the chosen app's X11 windows, restricts AT-SPI2 to that app, disables `run`/`upload`, and refuses to fall back to whole-screen capture if the app isn't visible.
- **Per-App Notes, Consent & Keyring**: Per-app custom instructions (`~/.config/skydive/app-notes.json`, max 10 apps × 5 notes) are sanitized against prompt-injection markers. Hosted endpoints require one-time explicit disclosure (`~/.config/skydive/consent.json`). API keys live in **Ubuntu GNOME Keyring** (`secretstorage`) and are redacted from logs, errors, telemetry, shell output, and memory. AT-SPI2 never reads password field values.

---

## Complete Setup Guide (Fresh Ubuntu Machine + Full GPU & Models)

Follow these steps in order to set up **Skydive Ubuntu** from scratch on any Ubuntu machine — including system packages, Python environment, NVIDIA CUDA 12 GPU acceleration, all offline voice models (STT, VAD, Kokoro TTS), and your planner/vision model.

### Prerequisites & Hardware

| Component | Minimum (CPU-only) | Recommended (Full Local Voice + GPU) |
|---|---|---|
| **OS** | Ubuntu 22.04 / 24.04+ (`x86_64` or `aarch64`) | Ubuntu 24.04 LTS on **X11 (Ubuntu on Xorg)** |
| **Python** | Python `3.11+` | Python `3.12` + [`uv`](https://docs.astral.sh/uv/) |
| **GPU** | None required (CPU `faster-whisper` / `parakeet` + `spd-say`/`espeak-ng` TTS) | **NVIDIA RTX / GTX GPU (≥ 4 GB VRAM)** with proprietary NVIDIA driver supporting CUDA 12 (`nvidia-smi` working; driver ≥ 525). Tested on RTX 3050 Ti 4 GB VRAM. |
| **Disk space** | ~1.5 GB (venv + `local:base`) | ~4–5 GB (venv + CUDA 12 wheels + `large-v3-turbo` + Kokoro-82M), plus ~6–8 GB if running a local Ollama vision model |

> **Display server note:** For the complete feature set (fast `mss` screen capture, Private Mode window masking, XTest Drive input, global `Ctrl+Space` Push-to-Talk, and `Esc ×2` KillSwitch), select **Ubuntu on Xorg** at the Ubuntu login screen (gear icon bottom-right). See [X11 vs Wayland on Ubuntu](#x11-vs-wayland-on-ubuntu) for Wayland extras.

---

### Step 1: Ubuntu System Packages & Accessibility

Install the Ubuntu desktop, audio, accessibility, keyring, and helper packages used by Skydive:

```bash
sudo apt update
sudo apt install -y \
  git curl \
  xdotool xclip xdg-utils \
  pulseaudio-utils alsa-utils \
  zenity \
  python3-venv python3-gi gir1.2-atspi-2.0 at-spi2-core \
  gnome-keyring libsecret-1-0 \
  speech-dispatcher espeak-ng \
  gnome-shell-extension-appindicator
```

What each package provides:
- `xdotool`, `xclip`, `xdg-utils`: X11 typing, window activation, same-tab browser URLs (`Ctrl+L`), clipboard region `copy`, and opening files/URLs.
- `pulseaudio-utils` (`parecord`, `paplay`, `pactl`) & `alsa-utils` (`arecord`, `aplay`): 16 kHz mic recording, RMS level metering, and 24 kHz Kokoro PCM playback over PipeWire/PulseAudio.
- `zenity`: graphical password dialog fallback (`SUDO_ASKPASS`) when an approved `sudo` command has no saved password.
- `python3-gi`, `gir1.2-atspi-2.0`, `at-spi2-core`: native Ubuntu AT-SPI2 accessibility bridge (called via `/usr/bin/python3`).
- `gnome-keyring`, `libsecret-1-0`: encrypted storage for API keys and optional `sudo` password (`secretstorage`).
- `speech-dispatcher` (`spd-say`), `espeak-ng`: optional CPU-only fallback voice (`tts_backend = "local"`).
- `gnome-shell-extension-appindicator`: GNOME top-bar tray icon support (enable via `gnome-extensions enable ubuntu-appindicators@ubuntu.com` if not already enabled).

**If using Ubuntu on Wayland** (optional, skip on X11):
```bash
sudo apt install -y grim gnome-screenshot wl-clipboard wtype ydotool
```

**Enable Ubuntu Desktop Accessibility (recommended for Qt / GTK apps like OBS Studio, VLC, Files):**
```bash
gsettings set org.gnome.desktop.interface toolkit-accessibility true
```
*(Skydive also automatically sets `QT_ACCESSIBILITY=1`, `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`, and `ACCESSIBILITY_ENABLED=1` for apps it launches, and removes `NO_AT_BRIDGE`.)*

**Optional external CLIs (install any you plan to use):**

| Tool | What it enables | Setup |
|---|---|---|
| **`agent-desktop`** | `⚡ Fast Tree` mode (bounded semantic snapshots, open menu surfaces, click/select/toggle/type without screenshots) | Place binary at `~/.local/bin/agent-desktop` (or on `PATH`); ensure `~/.agent-desktop` has mode `0700` |
| **`agy`** *(Google Antigravity CLI)* | Planner models `agy:gemini-4-hydrogen`, `agy:gemini-4-carbon`, `agy:gemini-4-neon` with zero API keys | Install `agy` to `~/.local/bin/agy` (or on `PATH`) and sign in |
| **`gh`** *(GitHub CLI)* | `upload "folder" to "repo"` voice/chat command | `sudo apt install -y gh && gh auth login` |
| **`ollama`** | 100% local private vision & chat LLMs (`ollama:<model>`) | `curl -fsSL https://ollama.com/install.sh \| sh` |

---

### Step 2: Clone & Install Skydive Python Environment

Install [`uv`](https://docs.astral.sh/uv/) (recommended, fast Python 3.12 virtualenv management) if not already installed:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
```

Clone the repository and run the installer (no `sudo` required):

```bash
git clone https://github.com/NeelParekh17/Skydive_Ubuntu.git
cd Skydive_Ubuntu
./scripts/install.sh
```

What `./scripts/install.sh` does (you can also run these manually):
1. Creates `.venv` with Python 3.12 (`uv venv --python 3.12 .venv`, or falls back to `python3 -m venv .venv`).
2. Installs Skydive in editable mode with the `gui` and `dev` extras (`-e ".[gui,dev]"`), which installs:
   - Desktop UI & X11/capture: `PyQt5`, `mss`, `python-xlib`, `Pillow`
   - Offline voice stack: `faster-whisper` (`ctranslate2` + bundled **Silero VAD**), `onnx-asr`, CPU `onnxruntime`, `kokoro-onnx` (`espeakng-loader`)
   - Core, secrets & protocols: `httpx`, `websockets`, `pydantic`, `secretstorage`, `mcp`, `pytest`, `ruff`
3. Symlinks `~/.local/bin/skydive` → `.venv/bin/skydive` and installs the Ubuntu Activities desktop entry.

> Make sure `~/.local/bin` is on your `PATH` (add `export PATH="$HOME/.local/bin:$PATH"` to `~/.bashrc` and reload your shell). Optional extras: `.[gui-qt6]` for PyQt6, or `.[voice]` for headless CLI/MCP with offline voice but no PyQt.

---

### Step 3: NVIDIA GPU & CUDA 12 Setup (GPU STT + Kokoro Neural TTS)

Skip this step **only** if your machine has no NVIDIA GPU (see [CPU-Only Fallback](#cpu-only-machines-no-nvidia-gpu) below).

First verify your NVIDIA driver is active:

```bash
nvidia-smi
```

*(If `nvidia-smi` is not found on a fresh Ubuntu install, install the recommended proprietary NVIDIA driver first with `sudo ubuntu-drivers install` — or via Ubuntu **Software & Updates → Additional Drivers** — and reboot.)*

You do **not** need to install the system-wide CUDA Toolkit (`nvidia-cuda-toolkit`) via `apt`. Installing the official NVIDIA CUDA 12 / cuDNN 9 pip wheels inside `.venv` is self-contained, and both Skydive's runtime loader (`_preload_nvidia_cuda_libs()`) and [scripts/launch-gui.sh](scripts/launch-gui.sh) preload them automatically.

Run these two commands from the `Skydive_Ubuntu` directory:

```bash
# 1. Install CUDA 12 & cuDNN 9 runtime libraries inside .venv
uv pip install --python .venv/bin/python \
  nvidia-cublas-cu12 \
  nvidia-cudnn-cu12 \
  nvidia-cuda-runtime-cu12 \
  nvidia-cufft-cu12 \
  nvidia-curand-cu12 \
  nvidia-cuda-nvrtc-cu12 \
  nvidia-nvjitlink-cu12

# 2. Replace CPU `onnxruntime` with GPU `onnxruntime-gpu` (pinned to CUDA 12 compatible 1.26.0)
uv pip uninstall --python .venv/bin/python onnxruntime
uv pip install --python .venv/bin/python "onnxruntime-gpu==1.26.0"
```

> **Important GPU notes:**
> - **Never keep both `onnxruntime` and `onnxruntime-gpu` installed** in the same `.venv` — they share the `onnxruntime` module namespace and CPU wheels will shadow GPU execution. Always uninstall `onnxruntime` first.
> - **Why pin `onnxruntime-gpu==1.26.0`?** This build links directly against CUDA 12 (`libcudart.so.12`, `libcublas.so.12`, `libcublasLt.so.12`, `libcufft.so.11`, `libcurand.so.10`, `libcudnn.so.9`), matching the `nvidia-*-cu12` wheels above without triggering CUDA 13 (`.so.13`) missing-library errors.
> - **If using `pip` instead of `uv`**: replace `uv pip install --python .venv/bin/python` with `.venv/bin/pip install` (and `.venv/bin/pip uninstall -y onnxruntime`).

#### CPU-Only Machines (No NVIDIA GPU)

- **Offline STT & Hands-Free VAD still work** out of the box on CPU (4-thread int8): use `stt = "local:tiny.en"`, `stt = "local:base"`, or `stt = "parakeet:v3"`.
- **Kokoro TTS is strictly GPU-only** (`CUDAExecutionProvider`) and refuses to fall back to slow CPU synthesis. On CPU-only machines, switch to the Ubuntu system voice or silence replies in `~/.config/skydive/config.toml`:
  ```toml
  tts_backend = "local"   # uses spd-say / espeak-ng (or set "off")
  ```

---

### Step 4: All Models to Install & Pre-Download

Skydive uses up to **four model roles**: **VAD** (wake-word gating), **STT** (speech-to-text), **TTS** (spoken replies), and **Planner / Vision LLM** (screen reasoning & chat).

#### Complete Model Inventory & Resource Budget

| Role | Model / Spec | Source & Local Cache Path | Disk Size | GPU VRAM | Runs On |
|---|---|---|---|---|---|
| **Wake-Word VAD** | **Silero VAD** | Bundled inside `faster-whisper` (no download needed) | Bundled | 0 MiB | CPU (32 ms frames) |
| **STT (Fast GPU Default)** | `local:base` (`Systran/faster-whisper-base`) | Hugging Face → `~/.cache/huggingface/hub/` | ~142 MB | ~324 MiB (`float16`) | NVIDIA CUDA (or CPU `int8`) |
| **STT (Ultra-Fast EN)** | `local:tiny.en` (`Systran/faster-whisper-tiny.en`) | Hugging Face → `~/.cache/huggingface/hub/` | ~75 MB | ~150 MiB (`float16`) | NVIDIA CUDA (or CPU `int8`) |
| **STT (Best GPU Accuracy)** | `local:large-v3-turbo` (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`) | Hugging Face → `~/.cache/huggingface/hub/` | ~1.6 GB | ~1.1 GiB (`int8_float16`) | NVIDIA CUDA (or CPU `int8`) |
| **STT (Multilingual ONNX)** | `parakeet:v3` (`istupakov/parakeet-tdt-0.6b-v3-onnx`, 25 langs) | Hugging Face → `~/.cache/huggingface/hub/` | ~636 MB | ~700 MiB (if CUDA) | CUDA or 4-thread CPU `int8` |
| **TTS (Neural Voice)** | **Kokoro-82M ONNX** (`kokoro-v1.0.onnx` + `voices-v1.0.bin`) | GitHub Releases (`thewh1teagle/kokoro-onnx` `model-files-v1.1`) → `~/.local/share/skydive/kokoro/` | ~338 MB (311 + 27 MB) | ~630 MiB | **NVIDIA CUDA only** (`onnxruntime-gpu`) |
| **Planner / Vision LLM** | `agy:gemini-4-hydrogen` / `openrouter:…` / `gemini:…` / `anthropic:…` / `openai:…` | Cloud API or signed-in `agy` CLI | 0 MB | 0 MiB | Remote (zero local VRAM) |
| **Planner / Vision LLM (100% Local)** | `ollama:qwen3.5:9b` or `ollama:qwen2.5vl:7b` | Ollama → `/usr/share/ollama/.ollama/models/` (or `~/.ollama/models/`) | ~5–7 GB | ~6–8+ GB VRAM | Local GPU (Ollama / LM Studio / vLLM) |

> **4 GB VRAM Laptop Tip (e.g., RTX 3050 / 3050 Ti):** Running **`local:large-v3-turbo` (~1.1 GiB)** + **Kokoro-82M ONNX (~630 MiB)** simultaneously uses **~1.7 GiB VRAM total**, leaving plenty of headroom for your desktop compositor. Pair this with `agy:gemini-4-hydrogen` or a cloud vision API (`openrouter:`, `gemini:`, `anthropic:`, `openai:`). If you want a 100% local Ollama vision model alongside local GPU STT + Kokoro TTS, an **8–12+ GB VRAM** GPU is recommended (or keep STT on `local:tiny.en` / CPU `parakeet:v3`).

#### A. Pre-Download Offline Voice Models (STT + Kokoro GPU TTS)

Local STT and Kokoro models auto-download on first use, **or you can pre-download and warm everything right now** so the first voice command is instant:

```bash
# Pre-download recommended GPU Whisper model (large-v3-turbo, ~1.6 GB) + default base (~142 MB) + Kokoro-82M TTS (~338 MB)
.venv/bin/python -c '
from skydive.audio.stt import LocalFasterWhisperSTT
from skydive.audio.tts import ensure_kokoro_models

for size in ("base", "large-v3-turbo"):
    print(f"Downloading & warming faster-whisper local:{size} ...")
    stt = LocalFasterWhisperSTT(size, language="en")
    stt.warm_sync()
    print(f"  -> ready on device: {stt.active_device}")

print("Downloading Kokoro-82M ONNX model + voices (~338 MB) ...")
model_path, voices_path = ensure_kokoro_models()
print(f"  -> ready: {model_path} and {voices_path}")
'
```

Optional additional local STT models (only if you want them):
```bash
# Ultra-fast English-only Whisper (~75 MB)
.venv/bin/python -c 'from skydive.audio.stt import LocalFasterWhisperSTT; LocalFasterWhisperSTT("tiny.en").warm_sync()'

# NVIDIA Parakeet TDT 0.6B v3 int8 (~636 MB, 25 languages, great on CPU-only machines)
.venv/bin/python -c 'from skydive.audio.stt import ParakeetOnnxSTT; ParakeetOnnxSTT("v3").warm_sync()'
```

*(Manual Kokoro download URLs if setting up offline: download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from `https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/` into `~/.local/share/skydive/kokoro/`.)*

#### B. Configure Your Planner / Vision LLM (Pick One or More)

1. **Option 1 — Google Antigravity CLI (`agy`, no API key required):**
   Install and sign into `agy`, then use `agy:gemini-4-hydrogen` (fast default), `agy:gemini-4-carbon`, or `agy:gemini-4-neon`.
2. **Option 2 — Cloud Vision APIs (stored securely in Ubuntu GNOME Keyring):**
   ```bash
   skydive key set openrouter   # or gemini, anthropic, openai, deepseek, groq
   skydive key list
   ```
   *(Alternatively export `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, or `GROQ_API_KEY` in `~/.config/skydive/.env`.)*
3. **Option 3 — 100% Local Vision LLM via Ollama (nothing leaves your machine):**
   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ollama pull qwen3.5:9b      # or: ollama pull qwen2.5vl:7b
   ```
   Then set `provider = "ollama:qwen3.5:9b"` (or select it in the GUI **Model Picker** — Skydive auto-discovers installed Ollama models on `http://127.0.0.1:11434`).

---

### Step 5: Recommended Full-GPU `config.toml` Preset

Create or edit `~/.config/skydive/config.toml` (or configure the same toggles in GUI **Settings → General**):

```toml
# Recommended full NVIDIA GPU + hands-free setup (~1.7 GiB VRAM for STT + TTS)
provider = "agy:gemini-4-hydrogen"   # Or openrouter:google/gemini-3.5-flash-lite / ollama:qwen3.5:9b
decider = "local"
stt = "local:large-v3-turbo"         # Best accuracy on GPU (~360 ms); use "local:base" (~59 ms) or "parakeet:v3" on CPU
stt_language = "en"                  # Recommended with large-v3-turbo; leave "" for auto-detect
speak_replies = true                 # Concise spoken results via Kokoro-82M ONNX
tts_backend = "kokoro"               # Use "local" (spd-say/espeak-ng) or "off" if no NVIDIA GPU
tts_voice = "af_heart"               # Or blend e.g. "af_heart:0.75+hf_alpha:0.25"
tts_speed = 1.00
talk_shortcut = "ctrl+space"         # Global X11 Push-to-Talk hotkey
hands_free = true                    # Local "Hey Skydive …" wake-word mode (Silero VAD + local STT)
follow_up_seconds = 60
default_mode = "drive"               # Full desktop control (use "background" for cursor-free mode)
allow_drive_mode = true
confirmations = false                # Set true to prompt before risky actions (dangerous commands always ask)
tree_first = true                    # Fast agent-desktop tree with automatic vision escalation
max_turns = 40
```

---

### Step 6: Verify Full Setup, GPU Acceleration & Launch

Run all four checks to confirm your desktop stack, NVIDIA GPU acceleration, and planner model are working end-to-end:

```bash
# 1. Verify Ubuntu stack (display, XTest, XRecord, AT-SPI2, mic, TTS, keyring, GUI)
skydive doctor

# 2. Verify your configured planner model responds
skydive doctor --ping

# 3. Verify NVIDIA CUDA works for BOTH faster-whisper (ctranslate2) AND Kokoro TTS (onnxruntime-gpu)
.venv/bin/python -c '
from skydive.audio.stt import _preload_nvidia_cuda_libs
_preload_nvidia_cuda_libs()
import ctranslate2, onnxruntime as ort
from skydive.audio.tts import synthesize_kokoro_pcm, kokoro_device

print("ctranslate2 CUDA devices:", ctranslate2.get_cuda_device_count())
print("onnxruntime providers:   ", ort.get_available_providers())
pcm, rate = synthesize_kokoro_pcm("Skydive GPU voice is ready.", download=False)
print(f"Kokoro synthesis OK:      device={kokoro_device()}, rate={rate} Hz, bytes={len(pcm)}")
'

# 4. Run the offline dry-run demo, then launch the desktop app
skydive demo
skydive gui
```

Expected GPU verification output:
```text
ctranslate2 CUDA devices: 1
onnxruntime providers:    ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']
Kokoro synthesis OK:      device=cuda, rate=24000 Hz, bytes=...
```

### Add Desktop Shortcut & Activities Launcher

```bash
# Add to Ubuntu Activities launcher + trusted ~/Desktop/Skydive_Ubuntu.desktop shortcut
skydive install-desktop --desktop

# Also launch automatically when you log into Ubuntu
skydive install-desktop --desktop --autostart
```

The desktop launcher runs [scripts/launch-gui.sh](scripts/launch-gui.sh), which safely loads shell `export` lines, adds `~/.local/bin` to `PATH`, exports all `.venv` NVIDIA CUDA 12 library directories to `LD_LIBRARY_PATH`, and writes logs to `~/.local/share/skydive/gui.log`.

### Setup Troubleshooting

- **`Voice is silent: no NVIDIA GPU support (onnxruntime-gpu) found`** or **`libcublasLt.so.13: cannot open shared object file`**: CPU `onnxruntime` is still installed or a CUDA 13 `onnxruntime-gpu` wheel was pulled. Re-run Step 3 (`uv pip uninstall --python .venv/bin/python onnxruntime && uv pip install --python .venv/bin/python "onnxruntime-gpu==1.26.0"` plus the 7 `nvidia-*-cu12` packages).
- **`skydive: command not found`**: Add `export PATH="$HOME/.local/bin:$PATH"` to `~/.bashrc` (or run `.venv/bin/skydive`).
- **`AT-SPI2: available=True (0 desktop apps)` or Qt apps show no controls**: Run `gsettings set org.gnome.desktop.interface toolkit-accessibility true` and restart the target app (or let Skydive launch it).
- **No GNOME top-bar tray icon**: Install `gnome-shell-extension-appindicator`, run `gnome-extensions enable ubuntu-appindicators@ubuntu.com`, and log out/in.
- **No `Ctrl+Space` Push-to-Talk or `Esc ×2` KillSwitch**: Confirm `echo $XDG_SESSION_TYPE` prints `x11`; Wayland blocks global XRecord listeners.
- **No microphone detected**: Run `pactl list short sources` to confirm your input device is active and unmuted in Ubuntu Sound Settings.

---

## Using Models & API Keys

Store API keys securely in **Ubuntu GNOME Keyring** (or export them in your shell / `.env` / `~/.config/skydive/.env`):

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

Skydive ships a stdio MCP server (`skydive mcp`) that automatically restores your Ubuntu X11/D-Bus session variables (`DISPLAY`, `XAUTHORITY`, `DBUS_SESSION_BUS_ADDRESS`, `XDG_RUNTIME_DIR`) even when spawned from a stripped MCP environment. Safety confirmations are always enforced (`confirmations = true`), and the server starts in `dry-run` mode by default.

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
| `skydive_observe` | Captures live JPEG screenshot (`ImageContent`), active app, mode, and AT-SPI2 `#N` UI elements (`include_screenshot=True`, optional `private_app`) |
| `skydive_list_windows` | Lists visible Ubuntu desktop windows (app, title, PID, geometry, active flag) |
| `skydive_run_task` | Runs a natural-language task through Skydive's instant commands / planner + SafetyGate |
| `skydive_act` | Executes explicit Skydive command lines (`open`, `click`, `press #N`, `type #N`, `scroll`, …) validated by SafetyGate |
| `skydive_decide` | Runs the configured risk decider on a proposed action |
| `skydive_set_mode` | Switches mode: `dry-run` (default), `background`, `guide`, or `drive` |
| `skydive_stop` | Triggers emergency KillSwitch and releases all held keys/mouse buttons |

---

## WebSocket Brain Server (`skydive serve`)

Exposes `BrainAgent` over `ws://127.0.0.1:8765/v1/session` for remote, custom UI, or scripted clients:

- Always enforces `confirmations = true` via interactive `confirm.request` / `confirm.reply` messages (30 s timeout).
- Set `SKYDIVE_OWNER_TOKEN` to require mutual HMAC-SHA256 verification (`client:<nonce>` / `server:<nonce>`) during `session.create`.
- Message flow: `session.create` → `session.created`, `task.run` → streamed `state` / `step` / `confirm.request` → `task.result`, and `stop` → `stopped`.

---

## CLI Reference

Common overrides accepted by `gui`, `run`, `serve`, and `mcp`:
`--provider VENDOR:MODEL`, `--decider local|structured:...`, `--stt SPEC`, `--stt-language CODE`, `--max-width PX`, `--private APP`, `--fake`.

```bash
skydive --version
skydive gui [--compact] [--fake] [model flags]
skydive demo [--guide]
skydive run [--text "..." | --voice | --voice-file a.wav] [--mode dry-run|background|drive|guide] [--live] [--dry-run] [--yes] [--no-confirm] [model flags]
skydive doctor [--ping | --ping-spec vendor:model]
skydive models
skydive key {list|set|delete} [vendor]
skydive notes {list|add|remove|clear} [App] [Note]
skydive workflows {list|show|remove|clear} [name]
skydive replay [path]                            # Six-clock latency breakdown (latest run by default)
skydive serve [--host 127.0.0.1] [--port 8765] [model flags]
skydive mcp [model flags]
skydive install-desktop [--desktop] [--autostart]
```

---

## Configuration & Data Paths

Saved at `~/.config/skydive/config.toml` (editable in GUI **Settings** or directly). Below are all **current defaults** from [src/skydive/config.py](src/skydive/config.py):

```toml
# Planner, decider & voice
provider = "fake:demo"               # First run auto-picks agy:gemini-4-hydrogen if `agy` is installed,
                                     # else the first vendor with an API key, else fake:demo
decider = "local"                    # local | structured:vendor:model
stt = "local:base"                   # local:base | local:tiny.en | local:large-v3-turbo | parakeet:v3 | whisper-local | groq:... | openai:... | gemini:...
stt_language = ""                    # Optional ISO 639-1 hint (e.g. "en", "hi"); empty = auto
speak_replies = false                # Say one short result aloud when a task ends
tts_backend = "kokoro"               # kokoro (on the GPU) | local (spd-say / espeak-ng) | off
tts_voice = "af_heart"               # Kokoro voice or blend (e.g. "af_heart", "af_bella", "af_heart:0.75+hf_alpha:0.25")
tts_speed = 1.00                     # Voice playback speed (0.70–1.50)
talk_shortcut = "ctrl+space"         # Global X11 Push-to-Talk hotkey
hands_free = false                   # Always listen locally for "Hey Skydive …" (requires local STT)
follow_up_seconds = 60               # Post-voice follow-up window without wake phrase (0 = off)

# Operating mode & safety
default_mode = "background"          # background | dry-run | drive | guide
allow_drive_mode = false             # Set true automatically after confirming Drive mode in the GUI
confirmations = false                # true = ask before risky actions (MCP & WebSocket always force true)
tree_first = true                    # Fast screenshot-free agent-desktop tree mode (auto-falls back to vision)
private_mode = false                 # Restrict capture + AT-SPI2 to private_app; disables run & upload
private_app = ""
app_notes_enabled = true             # Send per-app notes while that app is active

# Vision & planner limits
max_width = 1280                     # Max screenshot width (px) sent to vision models
jpeg_quality = 75
max_turns = 40
max_seconds = 300.0
max_tokens = 700
coordinate_space = "auto"            # auto | pixels | norm1000

# WebSocket server & onboarding
brain_host = "127.0.0.1"
brain_port = 8765
onboarding_complete = false

# Optional custom endpoint or API-key env overrides:
# [base_urls]
# "ollama" = "http://127.0.0.1:11434/v1"
# [key_envs]
# "openai" = "MY_OPENAI_KEY"
```

**Environment overrides**: `SKYDIVE_PROVIDER`, `SKYDIVE_DECIDER`, `SKYDIVE_STT`, `SKYDIVE_STT_LANGUAGE`, `SKYDIVE_TTS_BACKEND`, `SKYDIVE_TTS_VOICE`, `SKYDIVE_<VENDOR>_BASE_URL`, `SKYDIVE_OWNER_TOKEN`.

**Local XDG files & model caches**:
- `~/.config/skydive/config.toml`, `app-notes.json`, `consent.json`, `.env`
- `~/.local/share/skydive/chats.json`, `memory.json` (`0600`), `workflows.json` (`0600`), `kokoro/` (Kokoro-82M ONNX model & voices), `runs/run-*.jsonl` (six-clock telemetry), `gui.log`
- `~/.cache/huggingface/hub/` (offline `faster-whisper` & `parakeet` STT models)
- `~/.cache/skydive/agy_frames/` (`0700`, ephemeral screenshots deleted immediately after each `agy` turn)

---

## Architecture & Project Layout

```text
Skydive_Ubuntu/
├── scripts/
│   ├── install.sh              # Zero-sudo .venv setup + ~/.local/bin/skydive + desktop entry
│   └── launch-gui.sh           # Environment & CUDA-aware GUI launcher (logs to ~/.local/share/skydive/gui.log)
├── src/skydive/
│   ├── cli.py                  # `skydive` CLI entrypoint
│   ├── config.py               # XDG paths, TOML config defaults, starter presets, env overrides
│   ├── types.py                # Mode, CompanionState, Frame, UIElement, ElementTable, OverlayShape, TaskItem
│   ├── commands.py             # Streaming LineParser, norm1000 scaling, #N elements, open/run/upload/Guide verbs
│   ├── instant.py              # Sub-5ms instant Ubuntu commands & direct site searches (no LLM, no screenshot)
│   ├── memory.py               # Persistent recent-request & fact memory (~/.local/share/skydive/memory.json)
│   ├── workflows.py            # Persistent reusable multi-step Saved Workflows (~/.local/share/skydive/workflows.json)
│   ├── chat_store.py           # Persistent multi-thread chat history
│   ├── secrets.py / consent.py / notes.py / telemetry.py
│   ├── providers/              # agy (pre-warmed CLI), openai, anthropic, gemini, openai_compat (OpenRouter/Ollama/…), fake
│   ├── decide/                 # local (deterministic floor) & structured (JSON LLM decider)
│   ├── safety/                 # SafetyGate (hard denies + confirm rules) & KillSwitch (Esc ×2, key press), UserMouse (wait while you use the mouse)
│   ├── brain/                  # Prompt builder & streaming BrainAgent loop (Instant + Fast Tree + Vision + Chat)
│   ├── audio/                  # PipeWire parecord recorder, GPU/CPU offline & cloud STT, Silero VAD handsfree, spoken formatter, Kokoro ONNX + spd-say TTS
│   ├── ubuntu/                 # env, apps, keys, mss/Wayland capture + ChangeGate, AT-SPI2, agent_desktop, XTest/xdotool executor, XRecord hotkeys, shell (`run`), github (`upload`)
│   ├── gui/                    # PyQt5/6 MainWindow, ModelBrowser, CommandPopover, CompanionOverlay, SettingsDialog, OnboardingWizard, Tray
│   ├── server/                 # HMAC-SHA256 WebSocket Brain server
│   └── mcp/                    # Multimodal FastMCP stdio server
└── tests/                      # Pytest unit & integration suites + ruff linting
```

---

## X11 vs Wayland on Ubuntu

- **Ubuntu on Xorg (X11)** *(recommended, full feature set)*: fast `mss` screen capture, Private single-window masking, XTest + `xdotool` Drive input, XRecord global `Ctrl+Space` Push-to-Talk & `Esc ×2` KillSwitch, Drive Takeover Pause, AT-SPI2 + `agent-desktop` Background mode, click-through overlay.
- **Ubuntu on Wayland**: AT-SPI2 Background mode, `agent-desktop` Fast Tree mode, Chat, Guide overlay, hands-free voice, `run`, and `upload` work natively. For Drive mode and full-screen capture, install `grim` / `gnome-screenshot` and `wtype` / `ydotool`, or switch to *Ubuntu on Xorg* at the login screen for full global hotkey & XTest support.

---

## Development & Testing

```bash
make setup           # Create .venv and install .[gui,dev]
make setup-qt5       # Alternative using system Qt5 site-packages
make test            # Run pytest test suite
make lint            # Run ruff lint checks
make doctor          # Inspect Ubuntu desktop capabilities
make demo            # Run offline zero-key demo
make gui             # Launch desktop GUI
make install-desktop # Install Ubuntu Activities launcher
make clean           # Remove build and cache directories
```

---

## License

MIT
