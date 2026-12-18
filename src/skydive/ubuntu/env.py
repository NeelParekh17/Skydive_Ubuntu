"""Ubuntu environment detection: X11/Wayland, monitors, audio, AT-SPI2, keyring, tools."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class MonitorInfo:
    index: int
    left: int
    top: int
    width: int
    height: int
    primary: bool = False


@dataclass
class UbuntuDiagnostics:
    os_name: str = ""
    session_type: str = "unknown"  # x11 | wayland | headless
    desktop: str = ""
    display: str = ""
    wayland_display: str = ""
    monitors: list[MonitorInfo] = field(default_factory=list)
    tools: dict[str, bool] = field(default_factory=dict)
    xlib_ok: bool = False
    xtest_ok: bool = False
    xrecord_ok: bool = False
    atspi_ok: bool = False
    atspi_apps: int = 0
    keyring_ok: bool = False
    tray_extension_ok: bool = False
    kokoro_ok: bool = False
    mic_sources: list[str] = field(default_factory=list)
    qt_backend: str = ""


def ensure_ubuntu_session_env() -> None:
    """Restore standard Ubuntu X11/D-Bus env vars when launched from a stripped stdio environment (e.g. MCP)."""
    uid = os.getuid()
    runtime_dir = Path(f"/run/user/{uid}")
    if not os.environ.get("XDG_RUNTIME_DIR") and runtime_dir.is_dir():
        os.environ["XDG_RUNTIME_DIR"] = str(runtime_dir)

    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        bus = runtime_dir / "bus"
        if bus.exists():
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"

    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        x11_dir = Path("/tmp/.X11-unix")
        if x11_dir.is_dir():
            user_sockets: list[int] = []
            for sock in x11_dir.iterdir():
                if sock.name.startswith("X") and sock.name[1:].isdigit():
                    try:
                        if sock.stat().st_uid == uid:
                            user_sockets.append(int(sock.name[1:]))
                    except OSError:
                        continue
            if user_sockets:
                # Ubuntu GDM commonly uses :1 for the user session and :0 for gdm
                chosen = max(user_sockets)
                os.environ["DISPLAY"] = f":{chosen}"

    if not os.environ.get("XAUTHORITY"):
        for cand in (runtime_dir / "gdm/Xauthority", Path.home() / ".Xauthority"):
            if cand.is_file():
                os.environ["XAUTHORITY"] = str(cand)
                break


def detect_session_type() -> str:
    xdg = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if xdg in ("x11", "wayland"):
        return xdg
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


def read_os_pretty_name() -> str:
    p = Path("/etc/os-release")
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def detect_monitors() -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []
    if os.environ.get("DISPLAY"):
        try:
            import mss

            with mss.mss() as sct:
                for idx, m in enumerate(sct.monitors[1:], start=1):
                    monitors.append(
                        MonitorInfo(
                            index=idx,
                            left=int(m["left"]),
                            top=int(m["top"]),
                            width=int(m["width"]),
                            height=int(m["height"]),
                            primary=(idx == 1),
                        )
                    )
        except Exception:
            pass
    return monitors


def detect_mic_sources() -> list[str]:
    if not shutil.which("pactl"):
        return []
    try:
        out = subprocess.check_output(
            ["pactl", "list", "short", "sources"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        )
        sources = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and ".monitor" not in parts[1]:
                sources.append(parts[1])
        return sources
    except Exception:
        return []


def check_gnome_tray_extension() -> bool:
    if not shutil.which("gnome-extensions"):
        return False
    try:
        out = subprocess.check_output(
            ["gnome-extensions", "list", "--enabled"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        )
        return "appindicators" in out.lower()
    except Exception:
        return False


def check_x11_extensions() -> tuple[bool, bool, bool]:
    if not os.environ.get("DISPLAY"):
        return False, False, False
    try:
        from Xlib import display as xdisplay

        d = xdisplay.Display()
        xtest = bool(d.has_extension("XTEST"))
        xrec = bool(d.has_extension("RECORD"))
        d.close()
        return True, xtest, xrec
    except Exception:
        return False, False, False


def check_atspi() -> tuple[bool, int]:
    sys_py = "/usr/bin/python3"
    if not Path(sys_py).exists():
        return False, 0
    probe = (
        "import gi; gi.require_version('Atspi','2.0'); "
        "from gi.repository import Atspi; "
        "d = Atspi.get_desktop(0); print(d.get_child_count())"
    )
    try:
        res = subprocess.run(
            [sys_py, "-c", probe],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if res.returncode == 0:
            count = int((res.stdout or "0").strip().splitlines()[-1])
            return True, count
    except Exception:
        pass
    return False, 0


def detect_qt_backend() -> str:
    for name in ("PyQt5", "PyQt6"):
        try:
            __import__(name)
            return name
        except ImportError:
            continue
    return ""


def collect_diagnostics() -> UbuntuDiagnostics:
    from ..secrets import keyring_available

    diag = UbuntuDiagnostics(
        os_name=read_os_pretty_name(),
        session_type=detect_session_type(),
        desktop=os.environ.get("XDG_CURRENT_DESKTOP", ""),
        display=os.environ.get("DISPLAY", ""),
        wayland_display=os.environ.get("WAYLAND_DISPLAY", ""),
        monitors=detect_monitors(),
        qt_backend=detect_qt_backend(),
    )
    for cmd in (
        "xdotool",
        "xclip",
        "wl-copy",
        "grim",
        "ydotool",
        "wtype",
        "parecord",
        "arecord",
        "paplay",
        "aplay",
        "spd-say",
        "espeak-ng",
        "xdg-open",
        "whisper-server",
        "ollama",
    ):
        diag.tools[cmd] = shutil.which(cmd) is not None

    diag.xlib_ok, diag.xtest_ok, diag.xrecord_ok = check_x11_extensions()
    diag.atspi_ok, diag.atspi_apps = check_atspi()
    diag.keyring_ok = keyring_available()
    diag.tray_extension_ok = check_gnome_tray_extension()
    diag.mic_sources = detect_mic_sources()
    try:
        from ..audio.tts import kokoro_available

        diag.kokoro_ok = kokoro_available()
    except Exception:
        diag.kokoro_ok = False
    return diag
