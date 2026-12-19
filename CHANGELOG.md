# Changelog

All notable changes to **Skydive Ubuntu** are documented in this file.

## [Unreleased]

## [0.2.1] - 2026-12-19

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.1_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.1_amd64.deb`. It downloads the Python packages it needs, so it takes a few minutes and needs internet.

### Changed
- **Talk over Skydive**: when you start to speak, it stops speaking and listens (`barge_in`, now on by default). Before, everything said while it spoke was lost, also the first half of a sentence that its reply had cut into. Skydive subtracts what the speakers play from the microphone. Known limit: an echo can still make it cut its own reply short now and then; a headset avoids that.
- A spoken reply waits until you have finished talking. The spoken question before a risky step is now "Should I do that?", so that an echo of it can never count as a yes.
- **Faster voice**: speech is transcribed during the pause, so a request starts about 0.75 s after you stop talking (was 1.24 s). Short built-in commands such as "scroll down" no longer wait for the full pause.

### Fixed
- During a spoken task, everything said before its first action was ignored without "Hey Skydive". It is now the next request, or a correction if it sounds like one ("no, the other one").
- Complete requests such as "log in", "zoom in" or "open that" waited four seconds for more words.
- The spoken answer to a question was skipped when the next request was already waiting.
- "Not this, stop, stop" was taken as a new request instead of a stop.
- Other people talking nearby no longer hold a spoken request open (it could take about 20 seconds).
- Words said after a longer pause, up to 2 seconds, are added to the request instead of being dropped.
- A spoken reply could fail when two were prepared at the same moment.
- The next request was ignored while Skydive was still checking a task that already looked finished. After a spoken task has done something on screen, you can say the next request without "Hey Skydive": it is shown as "Next: …" and starts as soon as the check ends. The model is told that you are waiting, so it does not add extra steps.
- A correction given at the very end of a task could be lost, and a new request given during a task had to share that task's time limit.

## [0.2.0] - 2026-12-18

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.0_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.0_amd64.deb`. It downloads the Python packages it needs, so it takes a few minutes and needs internet.

**Known limits:** loud talk nearby can hold a spoken request open for about 20 seconds, and a pause of a second or more ends the request early.

### Changed
- **Gemini Helium is the default model** for new installs with a signed-in `agy` CLI (was Gemini 4 Hydrogen). Existing settings are kept.

### Added
- **Native GNOME Wayland support**: XDG Desktop Portal (`ScreenCast` + `RemoteDesktop`) over PipeWire with persisted `restore_token` (`0600`), bundled GNOME Shell extension (`skydive@skydive-ubuntu`) for window listing, focus/close, pointer tracking, temporary clipboard for Unicode pasting, and global shortcuts (`Ctrl+Space` talk, `Ctrl+Shift+Esc` emergency stop), plus `skydive setup wayland`.
- **Automatic Privacy Shield**: masks password managers (KeePassXC, Bitwarden, 1Password, Seahorse, etc.), separate `polkit`/sudo prompt windows, and user-configured window titles out of screenshots and blocks agent input while a protected window is active.
- **Last check before a click**: hides Skydive's overlay during screenshot capture and compares the screen around a click target immediately before clicking.
- **Confirmation next to the target**: appears near the action target with a zoomed crop preview and hover-to-pause countdown.
- **Kokoro CPU fallback**: Kokoro-82M ONNX automatically uses NVIDIA CUDA when available and falls back cleanly to multi-threaded CPU (`CPUExecutionProvider`) on laptops without an NVIDIA GPU.
- **Mid-task steering & optional voice barge-in**: steer a running task mid-flight by voice (`"Hey Skydive …"`) or text; opt-in `barge_in = true` uses echo-cancelled capture and stops speech when you speak.
- **Offline numbered targets & Undo**: `"show numbers"` / `"click 12"` / `"hide numbers"` offline overlay targeting, plus `"undo last step"` and tray Undo for reversible actions.
- **Opt-in Browser CDP bridge (`skydive browser`) & pluggable click grounder (`grounder = "vendor:model"`)**.
- **ChatGPT / Codex CLI provider (`chatgpt:default`)** using read-only ephemeral `codex exec --json`.
- **Voice-to-coding-agent delegation (`delegate`)**: delegate tasks in a project folder to `claude`, `codex`, or `agy` behind an always-ask SafetyGate confirmation.
- **Upgraded MCP server & Claude Code plugin**: `skydive_annotate`, `skydive_run_batch`, `screenshot_after` on `skydive_act`, `skydive mcp --print-config`, fixed error status reporting in `execute_lines`, and `.claude-plugin/` metadata.
- **GUI Session Replay Timeline & Offline Practice Sandbox**: `ReplayDialog` with optional local frame recording (`record_frames = true`) and scrubbed JSON export, plus `PracticeSandboxWindow` (`skydive sandbox`) for zero-key safe testing.
- **Setup, Benchmark, Packaging & Workflow tools**: `skydive setup gpu`, `skydive setup wayland`, `skydive doctor --json`, `skydive bench --json` (plus `--suite ubuntu20` and `--osworld <path>` OSWorld-format evaluator), `skydive workflows export/import`, starter workflow templates (`skydive workflows import <name>`), standalone `scripts/get-skydive.sh` bootstrapper, `scripts/build-deb.sh`, `scripts/build-release.sh` with CycloneDX 1.5 SBOM (`scripts/generate-sbom.py`), GitHub Actions CI + release build-provenance attestation, `LICENSE`, and `THIRD_PARTY_NOTICES.md`.

- **More automatic checks**: every change is tested in a real GNOME Wayland session, the installer and the `.deb` are tried on a clean Ubuntu, and the code is scanned for leaked keys, vulnerable packages and security problems.

### Fixed
- **`.deb` upgrade and removal**: installing a newer `.deb` now replaces the old code, and removing it also removes its Python environment.
- **LibreOffice crash on Ubuntu 22.04**: `agent-desktop` crashes LibreOffice 7.3 when it reads its window. Skydive now ignores `agent-desktop` on Ubuntu older than 24.04 (and systems based on it) and uses its own AT-SPI reader there.
- **GNOME Wayland fractional HiDPI & native Qt overlay click-through**: `PortalInput` now scales logical coordinates to PipeWire stream buffer coordinates (verified at `1.25×` and `1.509×`) and warms up fresh `RemoteDesktop` pointer seats; `CompanionOverlay` applies a 1×1 `QWindow` input mask on native Qt Wayland for true click-through.
- **GNOME Wayland physical login hardening**: Fixed `PortalSession.close()` exit deadlock when a portal dialog is pending; prevented `ScreenCapturer.start_background()` from popping up unsolicited Wayland Screen Sharing dialogs at GUI launch; fixed `_xwayland_reachable()` to probe with `sys.executable`; fixed `"show numbers"` fallback to AT-SPI2 when `agent-desktop` returns `0×0` bounds on GTK4 Wayland; fixed `browser_bridge` so idle Chrome tabs never hijack focused non-browser desktop apps; and disclosed CLI `grounder` providers in `Config.hosted_services()`.
- **MCP stripped-environment display discovery**: `ensure_ubuntu_session_env()` now queries `systemctl --user show-environment` and verifies Unix socket liveness instead of selecting stale `/tmp/.X11-unix` sockets.
- **PipeWire AEC `barge_in` auto-provisioning**: `HandsFreeListener` automatically loads and cleanly unloads PipeWire/PulseAudio `module-echo-cancel` (`aec_method=webrtc`) when `barge_in = true`.
- **Browser CDP selector escaping & background viewport capture**: Fixed CSS attribute selector quoting for `cdp:N` refs, added `CdpBridge.capture_frame()` / `navigate()` / `eval_js()`, and wired CDP cleanly into Background mode.
- **CLI provider DSL clarity & Undo in Background mode**: Clarified `CodexProvider` / `AgyProvider` preambles so models emit Skydive DSL lines cleanly while keeping CLI tools read-only; fixed `undo_last()` from default Background mode; widened `grounder.locate()` timeout for CLI providers; and elevated mid-task steering updates into the active turn prompt.

- **Long tasks**: a reply without a usable command, or "I can't…", no longer counts as success; the model is asked again, and once to try another way before it gives up. "Done" after several unseen actions is accepted only after a look at the result.
- **Commands**: `run "…"`, `type "…"` and `answer "…"` may span several lines; `wait 2` means seconds; `type #N` replaces what a one-line field held.
- **GTK 4 apps**: list rows, check boxes and number fields that `agent-desktop` refuses are found through AT-SPI and clicked; control positions are read for each window.
- **Typing check**: a blinking caret or a selection that is still appearing no longer causes "typed text did not appear".
- **Browser bridge**: boxes to tick show their label and whether they are ticked; clicks and typing are real input events; positions match the screen.
- **ChatGPT provider**: only the final set of commands of a turn runs; Codex's own tools, skills and sandbox notes are switched off.
- **Wayland permission**: the screen permission belongs to Skydive itself instead of to the program that started it, so it is not asked again for each launcher. One new approval is needed after this update.
- **Undo, numbered targets, steering and stop** act only on the window they were meant for, and stop interrupts `wait` and speech.
- **Safety**: `run` refuses tools that control the desktop themselves (`xdotool`, `ydotool`, `agent-desktop`, …), also inside quotes, `bash -c`, `eval` or `$(…)`.
- **"Stop" works at any moment**: Skydive also hears it while it is speaking or working, in the ways people say it ("please stop", "stop talking", "shut up"), typed or spoken. The task ends at once, even while the model is thinking, a command is running or a question is open, and nothing queued starts afterwards.
- **CAPTCHAs** are left to the user, who can also say the answer for Skydive to enter.
- **Screenshots without Skydive's own drawings**: Skydive now waits until the desktop has really removed the overlay; before, the model still saw it on GNOME Wayland.
- **MCP**: `skydive_observe` returns no controls of a window under the privacy shield, and also uses `agent-desktop` and the browser bridge.
- **Background mode with several tabs**: the picture, the numbers and the clicks belong to the same tab.
- **App**: the compact bar can send corrections with its button, tasks started elsewhere can be corrected in the main window, declining the privacy notice keeps the typed text, and stop hints name the keys that work on Wayland.
- **Packaging**: the 20-task suite and the starter workflows are part of the installed package; `skydive setup wayland` adds the launcher that the screen permission needs.
- **WebSocket server**: messages arrive in order, the result of a task last.

### Changed
- **Safer defaults**: `confirmations = true` is now the default for new configurations (existing user configs remain untouched).

## [0.1.0] - 2026-12-18

- Initial release of Skydive Ubuntu: PyQt5 desktop app, GNOME tray, Guide drawing overlay, AT-SPI2 / `agent-desktop` Fast Tree, X11 Drive mode, `faster-whisper` / Parakeet STT, Silero VAD hands-free `"Hey Skydive"`, Kokoro ONNX TTS, SafetyGate, persistent memory, Saved Workflows, background shell, GitHub uploads, WebSocket server, and MCP server.
