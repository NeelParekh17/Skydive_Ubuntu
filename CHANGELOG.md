# Changelog

All notable changes to **TuxDive** (called Skydive Ubuntu up to 0.2.3) are documented in this file.

## [Unreleased]

## [0.2.5] - 2026-12-25

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.5_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.5_amd64.deb`. It downloads Python packages, so this takes a few minutes. If TuxDive already runs, click "Update now" in the app instead. If you installed TuxDive after 2026-12-22 and it does not start, installing this version repairs it.

### Added
- **TuxDive can look at a picture file or a PDF page directly** (`view "~/scan.pdf" page 2`), without opening a window for it. Like reading a file with `run`, this asks first if confirmations are on, and is off in Guide and Private mode. PDF pages need `pdftoppm` (package `poppler-utils`).

### Changed
- **Long tasks no longer forget what they have read.** The model used to see only its last 12 steps and 6 notes, so it read the same files again and again. Now recent results stay whole, older steps are listed in short, and far more notes are kept. The model also writes down facts that later steps need.
- **A long or detailed task, or one done mostly through commands and files, is checked before it ends.** The model is told to do so along the way, in the turn that makes the result. Only if it did not look is it asked once more at the end (about 10 s).
- **"Open that PDF in full screen" needs no model**, if it is clear which file of an earlier request is meant. The model is also told the full paths of those files, so it no longer searches for them.
- The model is asked to do more in each step, and a second wait in a row also ends as soon as something appears.
- **Less time between steps**: no wait for the screen after a command that runs in the background, windows are read faster, and the next request to Gemini is prepared while the last reply still comes in.
- "Put it in full screen" and "exit full screen" work at once, without the model, in the document and image viewer, terminal and text editor; in a browser say "put the window in full screen".
- If the same screen keeps coming back, the model is told so.
- Up to 16,000 characters of a command's output reach the model (before: 2,500), and scripts may have 20,000 characters (before: 4,000).

### Fixed
- **New installations crashed at the start.** PyQt5 5.15.12, released on 2026-12-22, crashes as soon as any app starts. TuxDive no longer installs that version.
- **Reading a web page with a command no longer asks each time.** `curl ... | python3 -c '...'` was taken for running a downloaded script. It still asks if the written-out program could run the download, open files or start other programs.
- **Spoken questions no longer read shell commands aloud** (they are on the screen), and while one is open only a yes, a no, a correction or "Hey TuxDive" counts. The echo of the command used to be queued as the next request.
- **"Stop" while an answer is read aloud only silences it.** It also ended the conversation, so the next request needed "Hey TuxDive" again. To end the conversation, say "stop" once more, "that's all" or "goodbye".
- **Spoken answers no longer break off again and again when there are quiet voices or sounds in the room.** TuxDive fell silent at every sound like speech and only then checked whether it was loud enough to be you. Now a sound far quieter than your voice does not pause it. "Stop" and "Hey TuxDive" still work at any volume.
- **TuxDive no longer answers its own voice.** The filter that removes its voice from the microphone needed about 8 s of speech to learn the room, longer than most replies. It now learns within a second or two and also hears you better while it talks. Noise of the room between two of its words no longer counts as you. An echo in which a word was misheard ("food indigo" for "Mood Indigo") is recognized too.
- **Positions of buttons were given to the model in another scale than the one it answers in**, which led to clicks beside the target or outside the screen.
- `open "file:///..."` was refused; it now opens the file.
- When the Antigravity account has no credits left, TuxDive says so at once. It used to ask the model again and then report that "the model stopped without finishing".
- **Text typed right after pressing a button such as "New tab" could land in the document that was open before.** TuxDive now waits until the app has moved the keyboard, for at most 0.4 s.
- **A task no longer stands still when nobody types the administrator password.** The window closes after 2 minutes and the task goes on without administrator rights. Before, it could wait for 30 minutes.

## [0.2.4] - 2026-12-22

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.4_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.4_amd64.deb`. It downloads Python packages, so this takes a few minutes. If you have 0.2.2 or 0.2.3, click "Update now" in the app instead. This is the first version with the new name.

### Fixed
- **Speech recognition no longer stays slow after the graphics card was full.** If another program held its memory when TuxDive started, Whisper ran on the processor until the next restart (about 7 s for each sentence instead of 0.4 s). TuxDive now says so, moves back by itself within seconds of the memory becoming free, and lets speech recognition have the graphics card before its own voice. `voice.log` notes the device.
- **Spoken answers are read to the end.** Only about the first 90 characters of an answer were said, so a summary of your mails stopped after its first line. Now the whole answer to a spoken question is read (up to about three minutes; the rest is on the screen). Say "stop" to end it. A cough or a stray word no longer ends it halfway.
- **Typed text could be lost or land in the wrong field without anyone noticing.** This happened when another window took the keyboard for a moment, or when the browser's list of suggestions covered the next field and got the click. TuxDive now reads the field back after typing and types a lost end again. Where a field cannot be read, as in a Chrome started without `--force-renderer-accessibility`, it reports the problem to the model, which looks again. The text of password fields is never read.

### Changed
- **Skydive Ubuntu is now called TuxDive.** There is a new `tuxdive` command and a new wake phrase, "Hey TuxDive". `skydive` and "Hey Skydive" still work. The package (`skydive-ubuntu`), the settings folder, saved keys, `SKYDIVE_*` variables and the `skydive_*` MCP tools keep their names, so updates work as before and nothing is lost. With a source checkout, run `./scripts/install.sh` once to get the `tuxdive` command.
- **Everything around the model is faster.** Programs that use TuxDive as a library now keep `agy` running too, which saves about 3 seconds in every step. TuxDive's own pointer no longer looks like a page that is still loading, and hiding it for a picture, typing, and switching to an open window take less time.
- **Less waiting between steps**: after a click in a browser, TuxDive goes on as soon as the new page is there and stands still, instead of always waiting about two seconds. While the tab still shows that it is loading, it now waits up to three seconds.
- **`wait` ends early** when something new has appeared and stands still, or when a download has finished. It lasts the full time if you asked for a wait, or if the model waits twice in a row.
- The model is asked to plan all steps that one screenshot allows, and to start slow work and wait for it in the same turn.
- `tuxdive run` keeps the Antigravity CLI ready between turns, as the desktop app does. Before, it started anew for every turn (2 to 3 s each time).
- A task about something that is already open looks at the screen from the first turn.
- **The Antigravity CLI answers faster**: one running `agy` now serves all requests, each in its own new conversation, and it runs with a settings folder of its own (`~/.cache/skydive/agy_home`). Your Antigravity plugins, skills and MCP servers are no longer loaded into every request. If that folder does not work, for example because of an older `agy`, TuxDive uses your normal one.
- **The model starts while the page is still being checked**: TuxDive sends the screenshot as soon as the page stands still and keeps watching it. If the page changes after all, the reply is thrown away and TuxDive looks again. No step runs before that check is over.
- If `agy` has not begun to answer after 4.5 seconds, the request is sent a second time and the first answer is used. Such a request can count twice towards your usage limit.

## [0.2.3] - 2026-12-20

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.3_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.3_amd64.deb`. It downloads Python packages, so this takes a few minutes. If you have 0.2.2, click "Update now" in Skydive instead.

### Security
- **The Antigravity CLI can no longer use its own tools while it plans for Skydive.** If your Antigravity setting was "always proceed", it could run shell commands, write files and call MCP servers without Skydive's confirmation, so text on a web page might have tricked it into that. Versions up to 0.2.2 are affected.
- The Antigravity CLI kept a copy of each Skydive request, with the screenshot, in `~/.gemini/antigravity-cli/conversations`. Skydive now deletes its own copies after each request. Copies made by older versions are still there.

### Changed
- **Faster with Gemini through the Antigravity CLI**: the screenshot now goes inside the request. Before, the model had to open it as a file first.
- **Fewer questions**: in a spoken conversation, Skydive no longer asks "Should I do that?" before sending, replying or uploading. It still asks before deleting, paying, publishing, passwords and turning the computer off.
- **Longer tasks**: a task may now take 100 steps and 15 minutes by default, instead of 40 steps and 5 minutes.
- **Downloads are found at once**: the model is told the full path of every file downloaded during the task, also when Firefox saves it in its own snap folder.

### Fixed
- **Words said over a spoken reply were lost** with headphones or quiet speakers.
- **A noise could cut off a spoken reply for good**: Skydive now goes on with the rest if nobody said anything.
- A task that was finished by its very last step was reported as failed.
- "So stop" was taken for a new request, and dates were read out as if they were file paths.

## [0.2.2] - 2026-12-19

**Install on Ubuntu 24.04:** download `skydive-ubuntu_0.2.2_amd64.deb` below, then run `sudo apt install ./skydive-ubuntu_0.2.2_amd64.deb`. It downloads Python packages, so this takes a few minutes.

### Added
- **Updates in one click**: Skydive looks for a new version once a day and shows "Version … is available". "Update now" downloads it, compares it with its checksum, asks for your password, installs it and starts again. Also as `skydive update` and in the tray menu. The check sends nothing about you and can be turned off in Settings.
- Updating the `.deb` keeps voice on the graphics card; `sudo skydive setup gpu` is no longer needed after it.

### Fixed
- **A used-up Gemini limit looked like a freeze**: with the Antigravity CLI, Skydive retried without end and showed "reading desktop…". It now stops at once and says "Usage limit reached", on screen and aloud. Other errors are retried once.
- **"Stop" during a long task was not heard**: after about a minute of silence the voice detector no longer noticed a short word, so neither "stop" nor a quick correction reached the running task. It now stays alert however long the silence is.
- **A window opened by a click stayed hidden**: after choosing a Chrome profile, for example, GNOME left the new window behind the others and only said it "is ready". Skydive now brings it to the front, and waits for it if the clicked window closes first.
- **Background noise turned into requests** ("go to the next video", "see you in the next one") and even started tasks. Whisper no longer guesses when it is unsure; what it is not sure of is dropped.
- **Someone else talking in the room could start a task**: after a spoken request, follow-ups need no "Hey Skydive", and a faint voice in the background counted as one. Skydive now knows how loud you are and ignores much quieter speech, also as a "yes". "Stop" and "Hey Skydive" count at any volume.
- **Half a text was left in a field** when the app was busy and showed the first letters more than a second late: Skydive took the typing for failed. It now waits longer, and otherwise says how far it got.
- Noise between "Should I do that?" and your "yes" threw the request away.
- A quick "yes" to "Should I do that?" could be heard as "that. Yes." and became a request of its own, so that the model went back to the task you had just stopped instead of doing the new one.
- After "stop", the conversation stays open: what you say next is a request again, without "Hey Skydive".
- **Buttons that stay pressed, such as "Stop Recording" in OBS**, only changed their look and the app did nothing, while Skydive reported success. They now get a real click in Drive mode.
- On Wayland, positions in Qt apps (OBS, VLC) were one title bar too high.
- In dark themes, a click could land on something else when a notification closed at that moment.
- Saying a request again while it is running no longer queues it a second time.
- "Open the chat of Anna" was first looked up as an app, which cost a few seconds.
- A list that ended in a question mark made Skydive read out its last line instead of the first.
- Skydive no longer says "Done" while you pause in the middle of a sentence, or takes the echo of it for you.
- **API keys got lost**: a key typed in Settings was dropped unless its own small Save button was pressed, and a key saved as `claude` or `google` was never found. `skydive key set` now refuses misspelled names.
- **The first-run setup** could show one model and use another, and went on without a needed API key.
- **Replies of newer Claude and GPT models could be cut off**, because their thinking used up the reply limit. They now think briefly and have room to answer.
- The preset for the Anthropic API had a wrong model name.
- "Test" in the model browser said "Connected" when the model sent nothing back.
- The privacy notice now also names a command line model used for the optional safety checks.

### Changed
- The model list is shorter. Every other model still works: type it or pick it under "Browse…".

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
