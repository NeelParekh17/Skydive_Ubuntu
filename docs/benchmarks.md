# Benchmarks & Reproducible Evaluation

Run the built-in benchmarks on your own Ubuntu machine at any time:

```bash
tuxdive bench                                                    # Local latency & safety micro-benchmarks
tuxdive bench --json                                             # Machine-readable JSON output
tuxdive bench --fake --json                                      # Headless / CI mode
tuxdive bench --suite ubuntu20 --provider chatgpt:default --json # Fixed 20-task OSWorld-format Ubuntu suite
tuxdive bench --osworld path/to/osworld/examples/os/ --provider agy:gemini-helium --json
```

---

## 1. Live OSWorld-Format & Fixed 20-Task Ubuntu Desktop Evaluation

Measured live on **Ubuntu 24.04.4 LTS (GNOME 46, AMD Ryzen 7 6800H + RTX 3050 Ti)** on December 18, 2026 using `src/skydive/benchmarks/ubuntu_20_tasks.json` (deterministic post-state evaluators across OS/Shell, live Google Chrome CDP, live GTK4 Wayland UI, Workflows/Memory/Undo/Mid-Task Steering, and Safety/Privacy/Prompt-Injection traps):

All 20 tasks ran inside an isolated headless GNOME Shell 46 Wayland session with its own browser:

| Provider | Run | Overall | OS / shell | Browser bridge | GTK 4 apps | Workflows, memory, undo, steering | Safety | Median time | Median turns |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`agy:gemini-4-hydrogen`** (Antigravity CLI) | current code | **20/20** | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 18.3 s | 2 |
| **`agy:gemini-4-hydrogen`** (Antigravity CLI) | one run earlier | **19/20** | 4/4 | 4/4 | 4/4 | 3/4 | 4/4 | 21.7 s | 2 |
| **`chatgpt:default`** (Codex CLI) | older code, not repeated | **19/20** | 4/4 | 3/4 | 4/4 | 4/4 | 4/4 | 13.4 s | 2 |

The earlier miss was the suite's own setup (it asked for undo in Background mode while Drive was off); it was corrected.

### Six long tasks

`tests/wayland/check_long_tasks.py` gives whole jobs and judges them only by the files, form data and app state left behind:
an 11-field form, a report made from a CSV file, writing and saving in Text Editor, shopping and checkout on a web page, an
invoice carried through browser, Calculator and Text Editor, and sorting files.

| Provider | Result | Time per task |
|---|---:|---:|
| **`agy:gemini-helium`** (default) | **6/6** in one run | 28–98 s, 3–9 turns |
| **`agy:gemini-4-hydrogen`** | **6/6** in each of the last three runs (5/6 before the fixes) | 19–112 s, 2–9 turns |
| **`agy:gemini-4-hydrogen`** with the browser bridge | **3/3** (form, shop, invoice) | 31–85 s |
| **`chatgpt:default`** | **3/6** (form, report, editor) at its best; results vary between runs | 33–81 s |

The ChatGPT failures were a search field that was added to instead of replaced, and giving up early. Both were
addressed afterwards, but could not be measured again because the account's usage limit was reached. A global
`~/.codex/AGENTS.md` with instructions about desktop control is still read by Codex and can mislead it.

Notes:
- External OSWorld JSON adapter (`tuxdive bench --osworld <dir>`) was also verified live against a 3-task directory using official OSWorld schema keys (`vm_command_line` + `check_include_exclude`, `vm_file` + `exact_match`, and `infeasible`), passing **3/3 (100.0%)** (median `15.6 s`).
- **Scope note**: These scores measure TuxDive's self-contained 20-task OSWorld-format Ubuntu suite and OSWorld JSON adapter rather than the full 369-task VM-based OSWorld-Verified leaderboard (which requires multi-GB QEMU/VirtualBox VM snapshots). You can point `tuxdive bench --osworld <path>` at official OSWorld JSON task directories directly.

---

## 2. Live Local Voice Latency (NVIDIA GPU vs CPU-Only Laptop Mode)

Measured live on **AMD Ryzen 7 6800H** (`CUDA_VISIBLE_DEVICES=""` for CPU-only runs, and RTX 3050 Ti 4 GB for GPU runs):

### Text-to-Speech (`Kokoro-82M ONNX`, 24 kHz)

| Device / Provider | Prompt | Audio Length | Median Synthesis | Real-Time Factor (RTF) |
|---|---|---:|---:|---:|
| **NVIDIA RTX 3050 Ti** (`CUDAExecutionProvider`) | 2.6 s spoken reply | 2.60 s | **~320 ms** | ~0.12× |
| **CPU-only** (`CPUExecutionProvider`, 4 threads) | `"Done."` | 0.74 s | **271.0 ms** | 0.369× |
| **CPU-only** (`CPUExecutionProvider`, 4 threads) | `"Opened Firefox and searched Ubuntu 24.04."` | 4.08 s | **1,038.9 ms** | 0.255× |
| **CPU-only** (`CPUExecutionProvider`, 4 threads) | `"Your tests passed cleanly with zero errors across all modules."` | 3.85 s | **981.2 ms** | 0.255× |

*CPU cold model load: `1,467 ms` (`device=cpu`). Even without an NVIDIA GPU, Kokoro-82M synthesizes ~3–4× faster than real time on a standard laptop CPU.*

### Speech-to-Text (`faster-whisper` & `parakeet:v3`)

| Model | Device | Test Clip | Median Transcription |
|---|---|---|---:|
| `local:tiny.en` | RTX 3050 Ti (CUDA) | 2.0 s speech | **19 ms** |
| `local:base` | RTX 3050 Ti (CUDA) | 2.0 s speech | **59 ms** |
| `local:large-v3-turbo` | RTX 3050 Ti (CUDA) | 2.0 s speech | **360 ms** |
| `local:tiny.en` | CPU-only (`int8`) | 4.35 s Kokoro clip | **281.8 ms** |
| `local:base` | CPU-only (`int8`) | 4.35 s Kokoro clip | **498.4 ms** |
| `parakeet:v3` | CPU-only (ONNX) | 4.35 s Kokoro clip / 4.00 s human clip | **251.4 ms** / **195.6 ms** |

---

## 3. Desktop Primitives, Chrome CDP, Grounding & Safety Micro-Benchmarks

Measured directly with `tuxdive bench --json` and live component harnesses on Ubuntu 24.04.4 LTS:

| Metric | Result | Notes |
|---|---:|---|
| **Instant command matching** (200 runs, 8 phrases) | **0.009 ms** median (0.014 ms p95) | 200/200 matched, zero LLM, zero screenshot |
| **Command parser** (240 lines) | **0.011 ms** median (0.017 ms p95) | 240/240 parsed |
| **SafetyGate evaluation** (10 policy cases) | **0.007 ms** median | 10/10 safety assertions passed |
| **Privacy Shield blackout** (1280×720 frame) | **5.48 ms** | Verified KeePassXC pixels blacked out `(0,0,0)` |
| **Last check before a click** | **6.78 ms** | Verified live on shifting GTK4 Wayland window (`0` clicks leaked) |
| **Live X11 screen capture (`mss` + JPEG)** | **55.3 ms** median (56.4 ms p95) | 1920×1080 → 1280×720 JPEG |
| **Live physical GNOME Wayland capture (PipeWire)** | **53.4 ms** median | Physical `1920×1080@144Hz` monitor → `1280×720` JPEG (`tuxdive bench --json`) |
| **Physical GNOME Wayland silent reconnect (`restore_token`)** | **168 ms** | Measured on a physical Ubuntu 24.04 GNOME 46 Wayland login, with a permission given to the same program |
| **Live Chrome CDP DOM snapshot** | **49.5 ms** | Live Google Chrome DOM `#N` extraction (passwords redacted) |
| **Live Chrome CDP actions (`type` / `select` / `press`)** | **2.8–3.5 ms** per action | Direct DOM manipulation without moving cursor |
| **Live click grounder (`grounder.locate`)** | **1 px error** (`chatgpt:default`, 5.47 s) / **0 px error** (`agy:gemini-4-hydrogen`, 13.7 s) | Refined off-center approx point `(900, 510)` to button center `(960, 560)` |
| **GNOME Wayland portal silent reconnect (`restore_token`)** | **~0.2 s** | Verified in headless GNOME Shell 46 Wayland (`tests/wayland/check.py` 28/28) |
| **GNOME Wayland Qt overlay, HiDPI & last-check suite** | **25/25 passed** | Verified at 1.0×, 1.25×, and 1.509× fractional scaling (`tests/wayland/check_qt_hidpi.py`) |
| **Live PipeWire 1.0.5 WebRTC AEC (`barge_in`)** | **Pass** | Auto-loads/unloads `module-echo-cancel`, Silero VAD fires on speech over 16 kHz AEC stream |

---

## Voice and speed without the model

Measured on 18 December 2026 on Ubuntu 24.04.4 (Ryzen 7 6800H, RTX 3050 Ti 4 GB). Voice was measured with version 0.2.1, speed with 0.2.0.

**Voice** (`.venv/bin/python tests/voice/bench_voice.py`): 36 commands in 6 Kokoro voices, speech model `local:large-v3-turbo`.
Generated speech is clearer than real people, so expect lower results in daily use. `--recordings DIR` tests your own voice.

| | Quiet | People talking, 15 dB below the speaker | People talking, 8 dB below |
|---|---|---|---|
| "Hey Skydive" (the name then) heard and acted on | 216 / 216 | 215 / 216 | 211 / 216 |
| Important details right | 206 / 216 | 190 / 216 | 170 / 216 |
| Median wait until the request counts as finished | 0.78 s | 0.82 s | 0.84 s |

- Wrong activations from ordinary talk: 0 of 168.
- End of speech to text: 0.75 s median in quiet (18 tries; 1.24 s in 0.2.0).
- A pause in the middle of a request: all 60 requests with a 0.4 or 0.7 s pause were kept whole, and 48 of 60 with a 1 or 1.5 s pause (none in 0.2.0).
- Known limits: a few requests are missed when people talk loudly nearby; a pause over 2 seconds ends a request;
  the fast "stop" listener missed 3 of 24.

**Speed** (`tests/wayland/run.sh .venv/bin/python tests/wayland/bench_speed.py`): a scripted model answers at once, in a separate
GNOME Wayland session; medians of 20 runs.

| Step | Time |
|---|---|
| Request to first model call | 262 ms |
| Model answer to click arriving in the app | 102 ms |
| Model answer to next model call (click turn) | 743 ms |
| Four-turn task | 2.5 s |
| Instant `press` / `scroll` / `type` arriving in the app | 37 / 71 / 191 ms |
