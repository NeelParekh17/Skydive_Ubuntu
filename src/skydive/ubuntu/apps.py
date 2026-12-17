"""Ubuntu app discovery (XDG .desktop files), running window inspection, and `open` launcher."""

from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

DESKTOP_DIRS = [
    Path.home() / ".local/share/applications",
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path("/var/lib/snapd/desktop/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
    Path.home() / ".local/share/flatpak/exports/share/applications",
]

USER_FOLDERS: dict[str, Path] = {
    "home": Path.home(),
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "desktop": Path.home() / "Desktop",
    "pictures": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
}

_FIELD_CODES = re.compile(r"%[fFuUdDnNickvm]")


@dataclass
class DesktopApp:
    name: str
    generic_name: str
    exec_cmd: str
    desktop_id: str
    path: Path
    terminal: bool = False


@dataclass
class RunningWindow:
    xid: int
    pid: int
    title: str
    wm_class: str
    app_name: str
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    active: bool = False


def scan_desktop_apps() -> list[DesktopApp]:
    """Parse installed Ubuntu .desktop files (native apt, Snap, Flatpak, local)."""
    apps: list[DesktopApp] = []
    seen_ids: set[str] = set()
    for base in DESKTOP_DIRS:
        if not base.is_dir():
            continue
        for file in sorted(base.glob("*.desktop")):
            did = file.stem
            if did in seen_ids:
                continue
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(file, encoding="utf-8")
            except Exception:
                continue
            if "Desktop Entry" not in parser:
                continue
            sec = parser["Desktop Entry"]
            if sec.get("Type", "").strip() != "Application":
                continue
            if sec.get("NoDisplay", "").strip().lower() == "true":
                continue
            if sec.get("Hidden", "").strip().lower() == "true":
                continue
            name = sec.get("Name", "").strip()
            exec_raw = sec.get("Exec", "").strip()
            if not name or not exec_raw:
                continue
            seen_ids.add(did)
            apps.append(
                DesktopApp(
                    name=name,
                    generic_name=sec.get("GenericName", "").strip(),
                    exec_cmd=_FIELD_CODES.sub("", exec_raw).strip(),
                    desktop_id=did,
                    path=file,
                    terminal=sec.get("Terminal", "").strip().lower() == "true",
                )
            )
    return apps


def resolve_desktop_app(query: str) -> DesktopApp | None:
    """Resolve an app name like 'Firefox', 'Files', 'Terminal', or 'VS Code'."""
    q = query.strip().lower()
    if not q:
        return None
    apps = scan_desktop_apps()

    # Common Ubuntu friendly aliases
    aliases = {
        "files": "nautilus",
        "file manager": "nautilus",
        "terminal": "gnome-terminal",
        "settings": "gnome-control-center",
        "browser": "firefox",
        "chrome": "google-chrome",
        "vs code": "code",
        "vscode": "code",
        "text editor": "gnome-text-editor",
        "calculator": "gnome-calculator",
    }
    alias_target = aliases.get(q, "")

    # 1. Exact Name or desktop_id match
    for app in apps:
        if app.name.lower() == q or app.desktop_id.lower() == q:
            return app
    # 2. Alias match
    if alias_target:
        for app in apps:
            if alias_target in app.desktop_id.lower() or alias_target in app.exec_cmd.lower():
                return app
    # 3. Prefix / substring match
    for app in apps:
        if app.name.lower().startswith(q) or app.desktop_id.lower().startswith(q):
            return app
    for app in apps:
        if q in app.name.lower() or (app.generic_name and q in app.generic_name.lower()):
            return app
    return None


def list_running_windows() -> list[RunningWindow]:
    """List visible EWMH desktop windows on X11, topmost first, with PID, WM_CLASS, title, and geometry."""
    if not os.environ.get("DISPLAY"):
        return []
    try:
        from Xlib import X, display as xdisplay

        d = xdisplay.Display()
        root = d.screen().root
        net_client_list = d.intern_atom("_NET_CLIENT_LIST")
        net_active = d.intern_atom("_NET_ACTIVE_WINDOW")
        net_wm_name = d.intern_atom("_NET_WM_NAME")
        net_wm_pid = d.intern_atom("_NET_WM_PID")

        active_prop = root.get_full_property(net_active, X.AnyPropertyType)
        active_xid = int(active_prop.value[0]) if active_prop and active_prop.value else 0

        # Prefer the stacking list (bottom to top) so we can return the topmost window first
        prop = root.get_full_property(
            d.intern_atom("_NET_CLIENT_LIST_STACKING"), X.AnyPropertyType
        ) or root.get_full_property(net_client_list, X.AnyPropertyType)
        if not prop:
            d.close()
            return []

        windows: list[RunningWindow] = []
        for xid in reversed(prop.value):
            try:
                win = d.create_resource_object("window", int(xid))
                attrs = win.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue
                geom = win.get_geometry()
                coords = win.translate_coords(root, 0, 0)
                # translate_coords returns window origin relative to root (negated offset)
                wx, wy = int(-coords.x), int(-coords.y)
                # Sanity check via root.translate_coords
                rcoords = root.translate_coords(win, 0, 0)
                if rcoords.x >= 0 or rcoords.y >= 0:
                    wx, wy = int(geom.x), int(geom.y)
                    # Walk up parents for absolute coordinates
                    cur = win
                    ax, ay = 0, 0
                    while True:
                        g = cur.get_geometry()
                        ax += int(g.x)
                        ay += int(g.y)
                        tree = cur.query_tree()
                        if tree.parent.id == root.id or tree.parent.id == 0:
                            break
                        cur = tree.parent
                    wx, wy = ax, ay

                name_prop = win.get_full_property(net_wm_name, X.AnyPropertyType)
                if name_prop and name_prop.value:
                    val = name_prop.value
                    title = val.decode("utf-8", errors="replace") if isinstance(val, bytes) else str(val)
                else:
                    title = win.get_wm_name() or ""

                cls = win.get_wm_class()
                wm_class = " ".join(cls) if cls else ""
                app_name = cls[1] if cls and len(cls) > 1 else (cls[0] if cls else title)

                pid_prop = win.get_full_property(net_wm_pid, X.AnyPropertyType)
                pid = int(pid_prop.value[0]) if pid_prop and pid_prop.value else 0

                windows.append(
                    RunningWindow(
                        xid=int(xid),
                        pid=pid,
                        title=title,
                        wm_class=wm_class,
                        app_name=app_name or title or "Unknown",
                        x=wx,
                        y=wy,
                        width=int(geom.width),
                        height=int(geom.height),
                        active=(int(xid) == active_xid),
                    )
                )
            except Exception:
                continue
        d.close()
        return windows
    except Exception:
        return []


def active_app_name() -> str:
    """Return the frontmost focused Ubuntu application name, or '' if unknown."""
    for w in list_running_windows():
        if w.active:
            return w.app_name
    return ""


def is_skydive_window(win: RunningWindow) -> bool:
    return win.pid == os.getpid() or "skydive" in win.wm_class.lower()


def work_window(app: str = "") -> RunningWindow | None:
    """The topmost window that isn't Skydive itself (optionally only of `app`)."""
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())  # "Google Chrome" == "google-chrome"

    want = norm(app)
    for win in list_running_windows():
        if is_skydive_window(win) or win.wm_class.lower().startswith("gjs"):
            continue
        if not want or want in norm(win.app_name) or want in norm(win.wm_class):
            return win
    return None


def focus_window_x11(xid: int) -> bool:
    if shutil.which("xdotool"):
        try:
            res = subprocess.run(
                ["xdotool", "windowactivate", "--sync", str(xid)],
                capture_output=True,
                timeout=3,
            )
        except subprocess.TimeoutExpired:
            return False
        return res.returncode == 0
    return False


def open_target(
    target: str,
    *,
    browser: str = "",
    dry_run: bool = False,
    focus_existing: bool = True,
) -> tuple[bool, str]:
    """Open an Ubuntu app, user folder, https:// URL (optionally in a named browser), or mailto: draft."""
    raw = target.strip()
    if not raw:
        return False, "empty open target"
    low = raw.lower()

    # 1. URLs & mailto drafts
    if low.startswith(("https://", "http://", "mailto:")):
        if browser.strip() and low.startswith(("https://", "http://")):
            b_app = resolve_desktop_app(browser.strip())
            if b_app is not None:
                if dry_run:
                    return True, f"dry-run: would open {raw} in {b_app.name}"
                argv = shlex.split(b_app.exec_cmd) + [raw]
                subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True, f"opened {raw} in {b_app.name}"
            if b_bin := shutil.which(browser.strip().lower()):
                if dry_run:
                    return True, f"dry-run: would open {raw} in {browser}"
                subprocess.Popen([b_bin, raw], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True, f"opened {raw} in {browser}"
        if dry_run:
            return True, f"dry-run: would open link {raw}"
        if not shutil.which("xdg-open"):
            return False, "xdg-open not installed"
        subprocess.Popen(["xdg-open", raw], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True, f"opened link {raw}"

    # 2. User folders or existing paths
    folder = USER_FOLDERS.get(low)
    if folder is None and (raw.startswith(("/", "~")) and Path(raw).expanduser().exists()):
        folder = Path(raw).expanduser()
    if folder is not None and folder.exists():
        if dry_run:
            return True, f"dry-run: would open folder {folder}"
        subprocess.Popen(
            ["xdg-open", str(folder)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"opened folder {folder}"

    # 3. Already running window (bring forward in Drive mode)
    if focus_existing:
        for win in list_running_windows():
            if low == win.app_name.lower() or low in win.app_name.lower() or low in win.wm_class.lower():
                if dry_run:
                    return True, f"dry-run: would switch to running app '{win.app_name}'"
                if focus_window_x11(win.xid):
                    return True, f"switched to '{win.app_name}'"

    # 4. Installed .desktop application
    app = resolve_desktop_app(raw)
    if app is not None:
        if dry_run:
            return True, f"dry-run: would launch app '{app.name}' ({app.desktop_id})"
        try:
            argv = shlex.split(app.exec_cmd)
            if app.terminal:
                term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal")
                if term:
                    argv = [term, "--"] + argv
            subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True, f"launched '{app.name}'"
        except Exception as exc:
            return False, f"failed to launch '{app.name}': {exc}"

    # 5. Direct executable on PATH
    if bin_path := shutil.which(low):
        if dry_run:
            return True, f"dry-run: would launch '{bin_path}'"
        subprocess.Popen([bin_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True, f"launched '{raw}'"

    return False, f"could not find Ubuntu app or folder matching '{raw}'"
