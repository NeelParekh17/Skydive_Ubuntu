# GNOME Wayland Support

Skydive Ubuntu runs natively on **both X11 (Ubuntu on Xorg) and GNOME Wayland** (Ubuntu 24.04 default) without requiring root privileges, `/dev/uinput`, or `ydotool`.

## How Wayland Works in Skydive

1. **Screen capture and input (`src/skydive/ubuntu/portal_helper.py`, `portal.py`)**:
   - Opens one shared XDG Desktop Portal session (`ScreenCast` v5 + `RemoteDesktop` v2) over PipeWire and GStreamer (`pipewiresrc`).
   - GNOME shows its standard system permission dialog once. When both pointer and keyboard access are approved, Skydive stores a single-use `restore_token` in `~/.config/skydive/` (file mode `0600`) so subsequent launches reconnect silently (~0.2 s). GNOME keeps the permission per app; the helper therefore runs in a systemd scope of its own (`app-skydive…scope`), or each program that starts Skydive would be asked separately.
   - Non-ASCII Unicode text (accented characters, currency symbols, Devanagari, etc.) is pasted cleanly through the GNOME extension, which puts the text on the clipboard for a moment and then restores it (`Ctrl+V`, or `Ctrl+Shift+V` in terminals).
2. **Window tracking & global shortcuts (`src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu/`)**:
   - Ubuntu 24.04's portal (1.18.4 / GNOME 46) does not expose the `GlobalShortcuts` portal or compositor window geometry.
   - Skydive bundles a small GNOME Shell extension (compatible with GNOME 45–50) exposing `org.skydive.Shell` on your session D-Bus for:
     - Listing windows with exact buffer coordinates (handling invisible GTK shadows cleanly)
     - Focusing and closing windows by ID (`open W2`, `close W2`)
     - Querying pointer position and mouse takeover detection
     - Registering global shortcuts (`Ctrl+Space` push-to-talk and **`Ctrl+Shift+Esc`** emergency stop)
     - Temporary clipboard lending for Unicode typing
3. **Qt overlay, click-through & fractional HiDPI scaling**:
   - When launching `skydive gui` under GNOME Wayland with a reachable XWayland display (`DISPLAY` set and responsive, `QT_QPA_PLATFORM` unset), Skydive uses `QT_QPA_PLATFORM=xcb`; when running on native Wayland (`QT_QPA_PLATFORM=wayland` or when XWayland is unavailable), `CompanionOverlay` sets a 1×1 `QWindow` input mask so the full-screen Guide overlay stays click-through without clipping painted shapes. On native Wayland an app cannot keep its window on top, so other windows may cover the drawings there; with XWayland they stay on top.
   - Under Mutter fractional scaling (`scale-monitor-framebuffer`, e.g., `125%` / `150%`), `PortalInput` automatically maps logical desktop coordinates to the PipeWire stream buffer coordinates expected by `RemoteDesktop.NotifyPointerMotionAbsolute` (verified live at `1.0×`, `1.25×`, and `1.509×`).

## Setup on GNOME Wayland

```bash
skydive setup wayland
```

This copies and enables the `skydive@skydive-ubuntu` extension under `~/.local/share/gnome-shell/extensions/` and verifies that `xdg-desktop-portal` and GStreamer PipeWire bindings (`python3-gi`, `gir1.2-gstreamer-1.0`, `gstreamer1.0-pipewire`) are installed.

Log out and back in once after first installing the extension so GNOME Shell loads it, then check:

```bash
skydive doctor
```

## X11 vs GNOME Wayland Differences

| Capability | Ubuntu on Xorg (X11) | GNOME Wayland |
|---|---|---|
| Screen capture | `mss` (~55 ms) | XDG `ScreenCast` portal + PipeWire (`restore_token`) |
| Drive input (mouse & keys) | X11 XTest + `xdotool` | XDG `RemoteDesktop` portal + temporary clipboard for Unicode |
| AT-SPI2 / Fast Tree | Native | Native (window coordinates adjusted via extension buffer origin) |
| Emergency Stop shortcut | `Esc` twice within 1 s | `Ctrl+Shift+Esc` |
| Push-to-Talk shortcut | `Ctrl+Space` (XRecord) | `Ctrl+Space` (GNOME extension; release detected by modifier polling) |
| Drive Takeover Pause | Any key aborts; mouse movement pauses | Mouse movement pauses; arbitrary non-shortcut keypresses are not intercepted by GNOME Wayland |
| Private Mode & Privacy Shield | X11 window bounds | GNOME extension window bounds (scaled for HiDPI) |

## Headless Wayland End-to-End Verification

To run the isolated headless GNOME Shell 46 Wayland verification harnesses (`tests/wayland/run.sh`):

```bash
# Core portal, restore_token, GNOME extension, GTK3/GTK4 input & hotkeys (28 checks)
SKYDIVE_EXT="$PWD/src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu" \
  tests/wayland/run.sh .venv/bin/python tests/wayland/check.py

# Native Qt overlay hidden from screenshots, click-through, Confirmation Pill, PrivacyShield,
# last check before a click & 1.25x/1.509x fractional HiDPI scaling (25 checks)
SKYDIVE_EXT="$PWD/src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu" \
  tests/wayland/run.sh env QT_QPA_PLATFORM=wayland .venv/bin/python tests/wayland/check_qt_hidpi.py
```

`tests/wayland/check_features.py` (typing, undo, steering, stop, numbered targets, browser bridge, MCP) and
`tests/wayland/check_long_tasks.py <vendor:model>` (six long tasks, judged by the files, form data and app state they leave)
run the same way.

Each command launches a throwaway nested headless GNOME Shell 1280×720 session with its own D-Bus and temporary `HOME`, leaving your active desktop untouched.
