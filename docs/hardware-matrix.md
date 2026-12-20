# Hardware & OS Test Matrix

This matrix records **honestly** what has been directly verified live versus what is supported by design and not yet verified on physical hardware.

## Verified Environments & Live Subsystems

| Environment | Session | Hardware | Live Verification |
|---|---|---|---|
| **Ubuntu 24.04.4 LTS** (GNOME 46) | **Physical GNOME Wayland login** (`wayland-0`, XWayland `:1`, `1920×1080@144Hz`) | AMD Ryzen 7 6800H, NVIDIA RTX 3050 Ti (4 GB VRAM) | **`tuxdive doctor --json` `ready: true` (0 problems)**, `skydive@skydive-ubuntu` GNOME Shell extension **ACTIVE** (`ListWindows`, `Pointer`, `Activate`, `Close`, `GrabKey`, `LendClipboard`), `ScreenCast` + `RemoteDesktop` portal capture (`53.4 ms` median via PipeWire, `0o600` `restore_token` silent reconnect in **`168 ms`**), live GTK4 Drive click + clipboard Unicode typing (`"héllo Wörld ₹5"`), offline `"show numbers"` / `"click N"` / `"hide numbers"`, live Undo, PrivacyShield blackout `(0,0,0)` & click refusal on `KeePassXC`, live last check before a click on a shifting GTK4 window (`0` clicks leaked), **both XWayland (`xcb`, GUI default) and native Qt (`wayland`)** overlay rendering + click-through + hidden from screenshots + confirmation next to the target + GNOME tray (`170 ms` launch / `268 ms` clean quit), global `Ctrl+Space` & `Ctrl+Shift+Esc` grabs, PipeWire USB mic + WebRTC AEC `barge_in` + Kokoro CUDA TTS + Faster-Whisper CUDA STT, live MCP stdio PipeWire screenshots from stripped env, live `agy:gemini-4-hydrogen` GTK4 Drive + Guide tasks (`2/2`). *These desktop results were recorded before the latest round of fixes; after it, only the headless session below was repeated*. |
| **Ubuntu 24.04.4 LTS** (GNOME 46) | Wayland (headless nested GNOME Shell 46, `1280×720`) | Same host | Automated end-to-end harnesses: `tests/wayland/check.py` (**28/28**), `tests/wayland/check_qt_hidpi.py` (**25/25**, including **fractional HiDPI scaling at `1.25×` and `1.509×`**), and the live 20-task evaluation (`agy:gemini-4-hydrogen`: **20/20**) and six long tasks (**6/6**), see [benchmarks](benchmarks.md). |
| **Ubuntu 24.04.4 LTS** (GNOME 46) | Physical X11 (Xorg) | Same host | Live GUI, tray, overlay, `mss` capture (`55.3 ms` median), XTest/xdotool Drive, XRecord hotkeys, GPU `faster-whisper` & Kokoro-82M CUDA TTS, hands-free `"Hey Skydive"` (the name then), live Chrome CDP, `agy:` & `chatgpt:` CLI providers + click `grounder`, all 9 MCP stdio tools, `delegate`, 14/14 live `agy:gemini-4-hydrogen` OSWorld-format tasks, `.deb` / wheel / CycloneDX SBOM packaging. |
| **Ubuntu 24.04.4 LTS** (CPU-only mode, `CUDA_VISIBLE_DEVICES=""`) | CPU-only (`CPUExecutionProvider` / `int8`) | AMD Ryzen 7 6800H (4 ONNX threads) | Live Kokoro-82M ONNX CPU synthesis (`271 ms` short / `~1.0 s` 4 s reply, `~0.26×` RTF), CPU `faster-whisper` (`tiny.en` `282 ms`, `base` `498 ms`), CPU `parakeet:v3` (`196–251 ms`). |

## Supported by Design (Not Yet Verified on Physical Hardware)

| Environment | Notes |
|---|---|
| **Physical multi-monitor Wayland & physical fractional HiDPI displays** | Single physical `1920×1080` GNOME Wayland monitor verified live at `1.0×`; fractional HiDPI (`1.25×` and `1.509×`) verified live inside nested GNOME Shell 46 Wayland (`scale-monitor-framebuffer`). Multi-monitor physical setups with mixed DPI scales have not yet been tested on hardware. |
| **Intel / AMD iGPU-only laptops** | CPU-only ONNX Kokoro + `faster-whisper` + `parakeet` latency was measured live with CUDA disabled on Ryzen 7 6800H; lower-power ultrabook CPUs will scale proportionally with AVX2 throughput. |
| **Ubuntu 22.04 LTS** | Python 3.11+ venv required; GNOME 42 is older than the GNOME 45–50 extension metadata (X11 mode works without the extension). |
| **KDE Plasma / Sway / Hyprland / COSMIC** | X11 mode works on Plasma X11; Wayland portal capture works where `xdg-desktop-portal` + PipeWire are active, while the bundled shell extension is GNOME-specific. |
| **ARM64 (`aarch64`) Linux** | Pure-Python core and `build-deb.sh` detect host architecture automatically; not yet tested on ARM64 hardware. |
