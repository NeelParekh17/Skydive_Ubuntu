# Complete Setup Guide (Fresh Ubuntu Machine, GPU & CPU)

This guide covers installing **Skydive Ubuntu** from scratch on Ubuntu 22.04 / 24.04+ (X11 or GNOME Wayland), optional NVIDIA CUDA 12 acceleration, offline voice models, and planner models.

## 1. Ubuntu System Packages

```bash
sudo apt update
sudo apt install -y \
  git curl \
  xdotool xclip xdg-utils \
  pulseaudio-utils alsa-utils \
  zenity \
  python3-venv python3-gi gir1.2-atspi-2.0 at-spi2-core \
  gir1.2-gstreamer-1.0 gstreamer1.0-pipewire \
  xdg-desktop-portal xdg-desktop-portal-gnome \
  gnome-keyring libsecret-1-0 \
  speech-dispatcher espeak-ng \
  gnome-shell-extension-appindicator
```

Enable desktop accessibility (recommended for Qt and GTK apps such as OBS Studio, VLC, and Files):

```bash
gsettings set org.gnome.desktop.interface toolkit-accessibility true
```

*(Or let the installer handle system packages with `./scripts/install.sh --install-sys-deps`.)*

## 2. Install Skydive Ubuntu

### Option A — From source (recommended for development)

```bash
git clone https://github.com/NeelParekh17/Skydive_Ubuntu.git
cd Skydive_Ubuntu
./scripts/install.sh
```

Useful installer flags:
- `./scripts/install.sh --install-sys-deps` — installs the Ubuntu `apt` packages above
- `./scripts/install.sh --with-gpu` — installs CUDA 12 wheels + `onnxruntime-gpu==1.26.0`
- `./scripts/install.sh --wayland` — installs the GNOME Wayland extension and checks portal packages
- `./scripts/install.sh --verify-sha256 <file> <hex>` — verifies an archive checksum

### Option B — `.deb` package

Download it from the [latest release](https://github.com/NeelParekh17/Skydive_Ubuntu/releases/latest), or build it with `./scripts/build-deb.sh` (it is then in `dist/`). In the folder that holds it:

```bash
sudo apt install ./skydive-ubuntu_*_amd64.deb   # also upgrades an older version
sudo apt remove skydive-ubuntu                  # removes the app; your settings in ~/.config/skydive stay
```

The package keeps its Python environment in `/opt/skydive-ubuntu`, which only an administrator can change. GPU setup is therefore `sudo skydive setup gpu`. Updates from 0.2.2 on set it up again by themselves.

## 3. Optional NVIDIA GPU Setup (CUDA 12)

Offline speech recognition (`faster-whisper` / `parakeet`) and natural speech output (`Kokoro-82M ONNX`) **both work on CPU out of the box** on laptops without an NVIDIA GPU.

If you have an NVIDIA GPU (`nvidia-smi` working, driver ≥ 525), run one command to enable CUDA 12 acceleration inside `.venv`:

```bash
skydive setup gpu
```

*(Preview without modifying packages using `skydive setup gpu --dry-run`.)*

What `skydive setup gpu` does:
1. Installs the self-contained NVIDIA CUDA 12 / cuDNN 9 wheels (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`, `nvidia-cuda-runtime-cu12`, `nvidia-cufft-cu12`, `nvidia-curand-cu12`, `nvidia-cuda-nvrtc-cu12`, `nvidia-nvjitlink-cu12`).
2. Removes CPU `onnxruntime` (which would otherwise shadow GPU execution) and installs `onnxruntime-gpu==1.26.0`.
3. Verifies CUDA device visibility in both `ctranslate2` and `onnxruntime`.

## 4. Model Inventory & Storage

| Role | Spec | Cache Location | Disk Size | Notes |
|---|---|---|---|---|
| **Wake-Word VAD** | Silero VAD | Bundled in `faster-whisper` | Bundled | CPU, 32 ms frames |
| **STT (Fast Default)** | `local:base` | `~/.cache/huggingface/hub/` | ~142 MB | Auto-uses CUDA if available, else CPU int8 |
| **STT (Ultra-Fast EN)** | `local:tiny.en` | `~/.cache/huggingface/hub/` | ~75 MB | ~19 ms on RTX 3050 Ti |
| **STT (Highest Accuracy)** | `local:large-v3-turbo` | `~/.cache/huggingface/hub/` | ~1.6 GB | Best for accents & app names; set `stt_language = "en"` |
| **STT (Multilingual ONNX)** | `parakeet:v3` | `~/.cache/huggingface/hub/` | ~636 MB | 25 languages, fast on CPU |
| **TTS (Neural Voice)** | Kokoro-82M ONNX | `~/.local/share/skydive/kokoro/` | ~338 MB (FP32) / ~92 MB (int8 CPU) | Uses CUDA when available, falls back to multi-threaded CPU |
| **Planner (CLI, No Key)** | `agy:gemini-helium` or `chatgpt:default` | Local signed-in `agy` / `codex` CLI | 0 MB | Zero API key required |
| **Planner (Cloud API)** | `openrouter:…`, `gemini:…`, `anthropic:…`, `openai:…`, `deepseek:…` | Keys in GNOME Keyring (`skydive key set <vendor>`) | 0 MB | Explicit one-time consent disclosure |
| **Planner (100% Local)** | `ollama:qwen3.5:9b` / `ollama:qwen2.5vl:7b` | Ollama local store | ~5–7 GB | Nothing leaves your computer |

## 5. Configuration Reference (`~/.config/skydive/config.toml`)

```toml
# Planner, button finder, decider & voice
provider = "fake:demo"               # First run auto-picks agy -> codex/chatgpt -> API keys -> fake:demo
grounder = ""                        # Optional second vendor:model to double-check named click targets
decider = "local"                    # local | structured:vendor:model
stt = "local:base"                   # local:base | local:tiny.en | local:large-v3-turbo | parakeet:v3 | whisper-local | groq:... | openai:... | gemini:...
stt_language = ""                    # Optional ISO 639-1 hint (e.g. "en", "hi")
speak_replies = false                # Speak one short summary aloud after voice or long tasks
tts_backend = "kokoro"               # kokoro (GPU or CPU) | local (spd-say / espeak-ng) | off
tts_voice = "af_heart"               # Kokoro voice or weighted blend (e.g. "af_heart:0.75+hf_alpha:0.25")
tts_speed = 1.00
talk_shortcut = "ctrl+space"
hands_free = false                   # Always listen locally for "Hey Skydive ..." (requires local STT)
check_updates = true                 # Ask GitHub once a day for the number of the latest release
barge_in = true                      # Skydive goes quiet and listens when you talk; false: only "stop" interrupts it
follow_up_seconds = 60

# Mode, safety & privacy
default_mode = "background"          # background | dry-run | drive | guide
allow_drive_mode = false
confirmations = true                 # Ask before risky actions (dangerous shell & delegate always ask)
tree_first = true                    # Accessibility tree first via agent-desktop, Ubuntu 24.04+ (auto-escalates to vision)
browser_bridge = false               # Use DOM #N controls from `skydive browser` (local CDP on 127.0.0.1)
private_mode = false                 # Fail-closed restriction to one app
private_app = ""
privacy_shield = true                # Automatically black out password managers & polkit/sudo prompts
shield_apps = ""                     # Extra comma-separated app names or titles to mask
record_frames = false                # Save local turn screenshots for GUI Session Replay
app_notes_enabled = true

# Vision & server
max_width = 1280
jpeg_quality = 75
max_turns = 100
max_seconds = 900.0
max_tokens = 700
coordinate_space = "auto"            # auto | pixels | norm1000
brain_host = "127.0.0.1"
brain_port = 8765
onboarding_complete = false
```

## 6. Verification & Desktop Launcher

```bash
skydive doctor            # Human-readable readiness report
skydive doctor --json     # Structured JSON readiness report
skydive doctor --ping     # Verify configured model responds
skydive bench             # Run local latency & safety benchmarks
skydive sandbox           # Try the zero-key Offline Practice Sandbox
skydive install-desktop --desktop --autostart
```

## Troubleshooting

- **Missing `skydive` command**: ensure `~/.local/bin` is on your `PATH` (`export PATH="$HOME/.local/bin:$PATH"`).
- **AT-SPI2 shows 0 apps**: run `gsettings set org.gnome.desktop.interface toolkit-accessibility true` and restart the target app.
- **No GNOME top-bar tray icon**: install `gnome-shell-extension-appindicator`, run `gnome-extensions enable ubuntu-appindicators@ubuntu.com`, and log out/in.
- **CUDA 13 library error (`libcublasLt.so.13`)**: re-run `skydive setup gpu` to pin `onnxruntime-gpu==1.26.0` with CUDA 12 wheels.
- **Browser DOM control (`browser_bridge = true`)**: launch the isolated browser with `skydive browser` (uses `~/.local/share/skydive/browser-profile` on `127.0.0.1:9222` and never touches your regular browser profile).
