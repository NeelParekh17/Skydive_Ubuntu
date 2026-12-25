"""Run a shell command in the background and return its output (no terminal window involved)."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from ..config import data_dir
from ..secrets import SUDO_KEY, keyring_get, redact

# Apps TuxDive starts publish their accessibility tree, so the agent can read and press their controls
# by name instead of guessing from pixels. GTK apps do this by themselves; these toolkits must be asked
# when the process starts (an app that is already running keeps its choice until it is restarted).
A11Y_ENV: dict[str, str] = {
    "QT_ACCESSIBILITY": "1",  # Qt (OBS, VLC, KDE apps)
    "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",  # Qt 5.15+/6: also when the desktop says no screen reader runs
    "ACCESSIBILITY_ENABLED": "1",  # Chromium-based browsers join the accessibility bus
}


def launch_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for an app or command TuxDive starts: the current one, with accessibility on."""
    env = {k: v for k, v in os.environ.items() if k != "NO_AT_BRIDGE"}  # NO_AT_BRIDGE=1 hides GTK apps
    env.update(A11Y_ENV)
    if extra:
        env.update(extra)
    return env

RUN_TIMEOUT_S = 120.0
ADMIN_TIMEOUT_S = 1800.0  # installs are slow, and apt must not be cut off halfway
MAX_OUTPUT_CHARS = 16_000  # with less, a model reads the same file again and again to see the part that was cut
HEAD_CHARS = 10_000
MAX_READ_BYTES = 1_000_000

# Commands that only look at names and status. Anything that prints file contents is not here,
# because output goes to the AI model.
_READ_ONLY = {"ls", "pwd", "date", "whoami", "df", "du", "which", "uname", "cd", "stat"}
_GIT_READ_ONLY = {"status", "log", "remote", "branch", "rev-parse", "ls-files"}
_SHELL_META = re.compile(r"[;|<>`$(){}\n\\*?!#]|(?<!&)&(?!&)")
_ADMIN = re.compile(r"\b(?:sudo|pkexec|doas)\b")
# sudo runs this to get the password, because the command has no terminal. It gives the saved password once to each
# sudo process; if there is none, or that sudo asks again because it was wrong, the user is asked in a window.
# With nobody at the computer the window closes again, so that a long task goes on without administrator rights.
ASKPASS_TITLE = "TuxDive: administrator password"
ASKPASS_WAIT_S = 120
_ASKPASS = f"""#!/bin/sh
saved="$SKYDIVE_SUDO_DIR/password"
if [ -n "$SKYDIVE_SUDO_DIR" ] && [ -f "$saved" ] && [ ! -e "$saved.$PPID" ]; then
    : > "$saved.$PPID"
    exec cat "$saved"
fi
unanswered="$SKYDIVE_SUDO_DIR/unanswered"
[ -n "$SKYDIVE_SUDO_DIR" ] && [ -e "$unanswered" ] && exit 1
zenity --password --title="{ASKPASS_TITLE}" --timeout={ASKPASS_WAIT_S} 2>/dev/null
code=$?
[ "$code" = 5 ] && [ -n "$SKYDIVE_SUDO_DIR" ] && : > "$unanswered"
exit "$code"
"""
_TERMINALS = re.compile(r"terminal|konsole|kitty|alacritty|tilix|xterm|wezterm|terminator|ptyxis|ghostty", re.I)


def is_terminal(app_name: str) -> bool:
    return bool(_TERMINALS.search(app_name or ""))


def needs_admin(command: str) -> bool:
    return bool(_ADMIN.search(command))


def _askpass_env() -> dict[str, str]:
    if not shutil.which("zenity"):
        return {}
    script = data_dir() / "askpass.sh"
    if not script.exists() or script.read_text() != _ASKPASS:
        script.write_text(_ASKPASS)
    script.chmod(0o700)
    return {"SUDO_ASKPASS": str(script)}


def sudo_password_works(password: str) -> bool:
    """Check a password by running `true` as administrator, ignoring any password sudo remembers."""
    try:
        res = subprocess.run(
            ["sudo", "-k", "-S", "-p", "", "true"],
            input=password + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            start_new_session=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def is_read_only(command: str) -> bool:
    """True only for plain look-but-don't-touch commands, which may run without asking."""
    if _SHELL_META.search(command):
        return False
    for part in command.split("&&"):
        try:
            argv = shlex.split(part)
        except ValueError:
            return False
        if not argv:
            return False
        if argv[0] == "git":
            if len(argv) < 2 or argv[1] not in _GIT_READ_ONLY:
                return False
            extra = argv[2:]
            if argv[1] in {"remote", "branch"} and any(a not in {"-v", "-a", "-vv", "--show-current"} for a in extra):
                return False
            if any(a.startswith(("--output", "-o", "-p", "--patch", "--ext-diff")) for a in extra):
                return False
        elif argv[0] not in _READ_ONLY:
            return False
    return True


def fix_command_case(text: str) -> str:
    """Dictation capitalizes the first word ("Claude", "Git status"), but Linux commands are case-sensitive."""
    first, sep, rest = text.partition(" ")
    path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local/bin"), str(Path.home() / "bin")])
    if first != first.lower() and not shutil.which(first, path=path) and shutil.which(first.lower(), path=path):
        return first.lower() + sep + rest
    return text


async def _kill_group(pgid: int) -> bool:
    """Kill a command and its children. False if a part that runs as root is still there: only root may kill it."""
    for _ in range(10):  # sudo gives up by itself shortly after its password window is killed
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        await asyncio.sleep(0.1)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return True


async def run_shell(
    command: str,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    timeout_s: float | None = None,
    opened_window: Callable[[int], str] = lambda _pid: "",
) -> tuple[bool, str]:
    """Run an already approved command (see _run). For sudo, the saved password is at hand only while it runs."""
    if not needs_admin(command):
        return await _run(command, {}, should_stop, timeout_s or RUN_TIMEOUT_S, opened_window)
    env = _askpass_env()
    password = await asyncio.to_thread(keyring_get, SUDO_KEY) if env else None
    # The runtime folder is in memory and only this user can open it
    with tempfile.TemporaryDirectory(prefix="skydive-", dir=os.environ.get("XDG_RUNTIME_DIR") or None) as folder:
        if env:
            env["SKYDIVE_SUDO_DIR"] = folder
        if password:
            file = Path(folder) / "password"
            file.touch(0o600)
            file.write_text(password + "\n")
        ok, msg = await _run(command, env, should_stop, timeout_s or ADMIN_TIMEOUT_S, opened_window)
        if (Path(folder) / "unanswered").exists():
            msg += (
                f"\n(nobody typed the administrator password within {ASKPASS_WAIT_S} s, so sudo did not run: "
                "do this without sudo, or say in done what still needs it)"
            )
    return ok, msg.replace(password, "[REDACTED]") if password else msg


async def _run(
    command: str,
    extra_env: dict[str, str],
    should_stop: Callable[[], bool],
    timeout_s: float,
    opened_window: Callable[[int], str],
) -> tuple[bool, str]:
    """Run `command` with bash in the home folder. Returns (success, output or error).

    A command that opens an app would not return until that app is closed. `opened_window(pid)` names the
    window it opened, if any; the app is then left running on its own.
    """
    with tempfile.TemporaryFile() as out_file:  # not a pipe: an app left running must be able to keep writing
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=out_file,
            stderr=asyncio.subprocess.STDOUT,
            cwd=Path.home(),
            env=launch_env(
                {
                    "GIT_TERMINAL_PROMPT": "0",
                    "PAGER": "cat",
                    "GIT_PAGER": "cat",
                    "GIT_EDITOR": "true",
                    **extra_env,
                }
            ),
            start_new_session=True,
        )
        waiter = asyncio.create_task(proc.wait())
        started = time.monotonic()
        while not waiter.done():
            await asyncio.wait({waiter}, timeout=0.2)
            if waiter.done():
                break
            if should_stop() or time.monotonic() - started > timeout_s:
                why = "stopped" if should_stop() else f"timed out after {timeout_s:.0f}s"
                if not await _kill_group(proc.pid):
                    waiter.cancel()
                    return False, f"{why}, but a part running as administrator could not be stopped and may still finish"
                await waiter
                return False, why
            if window := await asyncio.to_thread(opened_window, proc.pid):
                return True, f"opened {window}; it keeps running"
        size = out_file.seek(0, os.SEEK_END)
        out_file.seek(0)
        data = out_file.read(MAX_READ_BYTES)
        if size > 2 * MAX_READ_BYTES:
            out_file.seek(size - MAX_READ_BYTES)
            data += b"\n"
        data += out_file.read()
    out = redact(data.decode("utf-8", errors="replace")).strip()
    if len(out) > MAX_OUTPUT_CHARS:
        cut = len(out) - MAX_OUTPUT_CHARS
        out = (
            f"{out[:HEAD_CHARS]}\n... ({cut} characters cut here; to see them, print only that part) ...\n"
            f"{out[-(MAX_OUTPUT_CHARS - HEAD_CHARS) :]}"
        )
    if proc.returncode != 0:
        return False, f"exit code {proc.returncode}: {out or 'no output'}"
    return True, out or "(finished, no output)"
