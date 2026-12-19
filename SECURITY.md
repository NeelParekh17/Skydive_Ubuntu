# Security Policy

## Scope & Threat Model

Skydive Ubuntu runs with your local Ubuntu user privileges and can inspect screenshots, read desktop accessibility trees, and send input events when placed in Background or Drive mode. Because on-screen content (websites, emails, chat messages, terminal output) can contain prompt-injection attempts, security checks are enforced in Python outside the model:

- **Code-enforced SafetyGate (`src/skydive/safety/gate.py`)**:
  - `confirmations = true` by default for new installs.
  - Dangerous shell commands (`sudo`, `rm -rf`, `mkfs`, `dd if=`, pipe-to-shell, self-spawning with safety off) and coding-agent `delegate` commands **always** ask for explicit interactive confirmation, even when `confirmations = false`.
  - External interfaces (`skydive mcp` and `skydive serve`) force `confirmations = true` and cannot approve dangerous commands.
  - `run` refuses tools that press keys or buttons themselves (`xdotool`, `ydotool`, `dotool`, `wtype`, `agent-desktop`). This stops shortcuts, it is not a sandbox: a script written to a file first is not recognised, so keep confirmations on.
  - Guide mode refuses all mutating verbs in both `SafetyGate` and `UbuntuExecutor`.
- **Privacy Shield (`src/skydive/safety/shield.py`)**:
  - Enabled by default (`privacy_shield = true`): paints known password managers (`KeePassXC`, `Bitwarden`, `1Password`, `Seahorse`, separate `polkit` and `askpass` windows, etc.) and user-specified sensitive titles black before frames leave the machine, skips listing their controls, and blocks input while they are focused.
  - Not covered: GNOME Shell's own password dialog (it is part of the desktop, not a window; it shows dots only), and secrets visible in windows that are not on the list.
- **Secret Handling (`src/skydive/secrets.py`)**:
  - API keys and the optional `sudo` password are stored in Ubuntu GNOME Keyring (`libsecret`) and scrubbed from logs, errors, shell output, telemetry, replay exports, memory, and saved workflows.
  - Temporary frames written for the `codex` provider live in a `0700` cache directory with `0600` files and are deleted immediately after each turn. The `agy` provider sends screenshots inside the request.
  - `agy` is a coding agent with tools of its own. Skydive starts it with an agent profile without tools and a hook that denies every tool call (MCP servers included), and stops it as soon as it announces one. So text on the screen cannot make it run a command past the SafetyGate, whatever the user's own Antigravity permission setting is.
  - `agy` saves every conversation under `~/.gemini/antigravity-cli`. Skydive deletes its own ones after each request; other conversations are not touched.
  - Wayland portal `restore_token` files are saved with mode `0600`.
- **Emergency Stop**:
  - X11: press `Esc` twice within 1 second (or any key during Drive mode).
  - GNOME Wayland: press `Ctrl+Shift+Esc`.
  - Both immediately trigger `KillSwitch` and call `release_all()` so no modifier key or mouse button remains stuck.

## Reporting a Vulnerability

Please do not open a public GitHub issue for security vulnerabilities (such as SafetyGate bypasses, secret leaks, or privilege escalation). Instead, report privately via GitHub Security Advisories on the repository (`Security` → `Report a vulnerability`) with reproduction steps and affected versions.
