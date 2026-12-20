"""Ubuntu app discovery (XDG .desktop files), running window inspection, and `open` launcher."""

from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import shell_ext
from .env import is_wayland
from .shell import is_terminal, launch_env

# Chromium-based browsers fill their accessibility tree with page content only when told on the command line
_CHROMIUM_BINS = re.compile(
    r"(?:^|/)(?:google-chrome(?:-stable|-beta)?|chrome|chromium(?:-browser)?|brave(?:-browser)?|"
    r"microsoft-edge(?:-stable)?|vivaldi(?:-stable)?|opera)$"
)
A11Y_FLAG = "--force-renderer-accessibility"


def with_a11y_flags(argv: list[str]) -> list[str]:
    """`argv` with the accessibility switch its app needs on the command line, if any."""
    if argv and _CHROMIUM_BINS.search(argv[0]) and A11Y_FLAG not in argv:
        return [argv[0], A11Y_FLAG, *argv[1:]]
    return argv


def launch(argv: list[str], *, cwd: str | Path | None = None) -> None:
    """Start an app detached from TuxDive, with its accessibility tree switched on."""
    subprocess.Popen(
        with_a11y_flags(argv),
        cwd=cwd,
        env=launch_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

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

# What people call an app -> its program or desktop id
ALIASES: dict[str, str] = {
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

_NEW_WINDOW = re.compile(r"^(?:an?\s+)?(?:new|another)\s+", re.I)
_FOLDER_SUFFIX = re.compile(r"^(?:the\s+|my\s+)?(.+?)\s+(?:folder|directory)$", re.I)
_TERMINAL_SUFFIX = re.compile(r"^(?:the\s+|my\s+)?(.+?)\s+terminal(?:\s+window)?$", re.I)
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


def resolve_desktop_app(query: str, *, fuzzy: bool = True) -> DesktopApp | None:
    """Resolve an app name like 'Firefox', 'Files', 'Terminal', or 'VS Code'.

    Without `fuzzy`, only a full name, an alias or the first whole words of a name count.
    """
    q = query.strip().lower()
    if not q:
        return None
    apps = scan_desktop_apps()

    alias_target = ALIASES.get(q, "")

    # 1. Exact Name or desktop_id match
    for app in apps:
        if app.name.lower() == q or app.desktop_id.lower() == q:
            return app
    # 2. Alias match
    if alias_target:
        for app in apps:
            if alias_target in app.desktop_id.lower() or alias_target in app.exec_cmd.lower():
                return app
    # 3. Whole first words ("antigravity" -> "Antigravity IDE")
    for app in apps:
        if app.name.lower().startswith(q + " "):
            return app
    if not fuzzy:
        return None
    # 4. The start of a name, then of any word in it ("it" must not find "AriaBC Websites")
    if len(q) < 3 or q in {"one", "the", "this", "that", "them", "these", "those", "its"}:
        return None
    for app in apps:
        if app.name.lower().startswith(q) or app.desktop_id.lower().startswith(q):
            return app
    word = re.compile(rf"\b{re.escape(q)}")
    for app in apps:
        if word.search(app.name.lower()) or (app.generic_name and word.search(app.generic_name.lower())):
            return app
    return None


def _windows_wayland() -> list[RunningWindow]:
    """Windows reported by TuxDive's GNOME extension (empty without it)."""
    if not shell_ext.available():
        return []
    return [
        RunningWindow(
            xid=w["id"],
            pid=w["pid"],
            title=w["title"],
            wm_class=w["wm_class"],
            app_name=w["app"] or w["wm_class"] or w["title"] or "Unknown",
            x=w["x"],
            y=w["y"],
            width=w["width"],
            height=w["height"],
            active=w["active"],
        )
        for w in shell_ext.list_windows()
    ]


def list_running_windows() -> list[RunningWindow]:
    """List visible desktop windows, topmost first, with PID, window class, title, and geometry."""
    if is_wayland():
        return _windows_wayland()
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


def is_own_name(name: str) -> bool:
    """The name of our own app: TuxDive, or Skydive as it was called before and still is inside the system."""
    return any(own in name.lower() for own in ("tuxdive", "skydive"))


def is_skydive_window(win: RunningWindow) -> bool:
    return win.pid == os.getpid() or is_own_name(win.wm_class)


def work_window(app: str = "") -> RunningWindow | None:
    """The topmost window that isn't TuxDive itself (optionally only of `app`)."""
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())  # "Google Chrome" == "google-chrome"

    want = norm(app)
    for win in list_running_windows():
        if is_skydive_window(win) or win.wm_class.lower().startswith("gjs"):
            continue
        if not want or want in norm(win.app_name) or want in norm(win.wm_class):
            return win
    return None


def _active_xid_x11() -> int:
    if is_wayland():
        return next((w.xid for w in _windows_wayland() if w.active), 0)
    if not os.environ.get("DISPLAY"):
        return 0
    try:
        from Xlib import X, display as xdisplay

        d = xdisplay.Display()
        try:
            prop = d.screen().root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            return int(prop.value[0]) if prop and prop.value else 0
        finally:
            d.close()
    except Exception:
        return 0


def list_override_popups() -> list[tuple[int, int, int, int, int]]:
    """Return viewable X11 override-redirect popup windows (e.g. Qt QMenu, dropdowns, context menus).

    Returns `(xid, x, y, width, height)` tuples, excluding TuxDive's own overlay/pill windows and
    tiny helper or full-screen compositor windows.
    """
    if is_wayland():
        return []
    if not os.environ.get("DISPLAY"):
        return []
    try:
        from Xlib import X, display as xdisplay

        d = xdisplay.Display()
        try:
            scr = d.screen()
            root = scr.root
            sw, sh = int(scr.width_in_pixels), int(scr.height_in_pixels)
            net_wm_pid = d.intern_atom("_NET_WM_PID")
            own_pid = os.getpid()
            popups: list[tuple[int, int, int, int, int]] = []
            for win in root.query_tree().children:
                try:
                    attrs = win.get_attributes()
                    if attrs.map_state != X.IsViewable or not attrs.override_redirect:
                        continue
                    geom = win.get_geometry()
                    w, h = int(geom.width), int(geom.height)
                    if w < 30 or h < 20 or (w >= sw - 2 and h >= sh - 2):
                        continue
                    pid_prop = win.get_full_property(net_wm_pid, X.AnyPropertyType)
                    if pid_prop and pid_prop.value and int(pid_prop.value[0]) == own_pid:
                        continue
                    popups.append((int(win.id), int(geom.x), int(geom.y), w, h))
                except Exception:
                    continue
            return popups
        finally:
            d.close()
    except Exception:
        return []


def focus_window_x11(xid: int) -> bool:
    """Bring a window to the front (on Wayland through the GNOME extension)."""
    if is_wayland():
        if not shell_ext.activate(xid):
            return False
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            if _active_xid_x11() == xid:
                return True
            time.sleep(0.05)
        return False
    if shutil.which("xdotool"):
        try:
            res = subprocess.run(
                ["xdotool", "windowactivate", str(xid)],
                capture_output=True,
                timeout=2,
            )
        except subprocess.TimeoutExpired:
            return False
        if res.returncode != 0:
            return False
        if not os.environ.get("DISPLAY"):
            return True
        # Poll briefly instead of `xdotool --sync`, which blocks for the full timeout when
        # a modal child dialog prevents the window manager from activating its parent.
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            act = _active_xid_x11()
            if act == xid or act == 0:
                return True
            time.sleep(0.05)
        return _active_xid_x11() in (xid, 0)
    return False


def open_terminal_in(folder: str, *, dry_run: bool = False) -> tuple[bool, str]:
    """Open a new terminal window whose working directory is `folder` (a path or a loosely dictated name)."""
    from .github import UploadError, find_folder

    folder = m[1] if (m := _FOLDER_SUFFIX.match(folder.strip())) else folder
    try:
        path = USER_FOLDERS.get(folder.strip().lower()) or find_folder(folder, prefix=True)
    except (UploadError, OSError) as exc:
        return False, str(exc)
    if dry_run:
        return True, f"dry-run: would open a terminal in {path}"
    if shutil.which("gnome-terminal"):
        argv = ["gnome-terminal", "--window", f"--working-directory={path}"]
    elif term := shutil.which("x-terminal-emulator"):
        argv = [term]
    else:
        return False, "no terminal app found"
    launch(argv, cwd=path)
    return True, f"launched a terminal in {path}"


def _open_folder(folder: Path, *, dry_run: bool) -> tuple[bool, str]:
    if dry_run:
        return True, f"dry-run: would open folder {folder}"
    launch(["xdg-open", str(folder)])
    return True, f"opened folder {folder}"


def _open_in_app(app_name: str, place: str, *, dry_run: bool) -> tuple[bool, str]:
    """Start an app on a folder or file, e.g. Antigravity on a project folder."""
    from .github import UploadError, find_folder

    app = resolve_desktop_app(app_name)
    if app is None:
        return False, f"no installed app matches '{app_name}'"
    path = Path(place.strip()).expanduser()
    if not (path.is_absolute() and path.is_file()):
        name = m[1] if (m := _FOLDER_SUFFIX.match(place.strip())) else place
        try:
            path = USER_FOLDERS.get(name.strip().lower()) or find_folder(name, prefix=True)
        except (UploadError, OSError) as exc:
            return False, str(exc)
    if dry_run:
        return True, f"dry-run: would open {path} in {app.name}"
    argv = [*shlex.split(app.exec_cmd), str(path)]
    launch(argv)
    return True, f"launched '{app.name}' in {path}"


def _switch_to(win: RunningWindow, *, dry_run: bool) -> tuple[bool, str]:
    from .windows import describe_window

    if dry_run:
        return True, f"dry-run: would switch to {describe_window(win)}"
    if focus_window_x11(win.xid):
        return True, f"switched to {describe_window(win)}"
    active = next((w for w in list_running_windows() if w.active), None)
    if active is not None and win.pid and active.pid == win.pid and active.xid != win.xid:
        return False, (
            f"could not bring {describe_window(win)} to the front because its open dialog "
            f"{describe_window(active)} is blocking it; handle or close that dialog first"
        )
    return False, f"could not bring {describe_window(win)} to the front"


def open_target(
    target: str,
    *,
    browser: str = "",
    dry_run: bool = False,
    focus_existing: bool = True,
) -> tuple[bool, str]:
    """Open or switch to whatever `target` names: a link, window id, folder, open window or installed app.

    Clear meanings are tried before loose ones, across all kinds: a folder called exactly "Personal
    Projects" wins over a window whose title merely contains those words.
    """
    from .github import UploadError, find_folder
    from .windows import APP, KIND_NAMED, ambiguous, find_windows, is_window_id, list_for_model

    raw = target.strip()
    if not raw:
        return False, "empty open target"
    if browser.strip() and is_terminal(raw):
        return open_terminal_in(browser, dry_run=dry_run)
    if browser.strip() and not re.match(r"(?:https?://|mailto:)", raw, re.I):
        return _open_in_app(raw, browser, dry_run=dry_run)
    if m_new := _NEW_WINDOW.match(raw):
        rest = raw[m_new.end() :]
        if is_terminal(rest):
            raw, focus_existing = rest, False
    low = raw.lower()

    # 1. URLs & mailto drafts
    if low.startswith(("https://", "http://", "mailto:")):
        if browser.strip() and low.startswith(("https://", "http://")):
            b_app = resolve_desktop_app(browser.strip())
            if b_app is not None:
                if dry_run:
                    return True, f"dry-run: would open {raw} in {b_app.name}"
                argv = shlex.split(b_app.exec_cmd) + [raw]
                launch(argv)
                return True, f"opened {raw} in {b_app.name}"
            if b_bin := shutil.which(browser.strip().lower()):
                if dry_run:
                    return True, f"dry-run: would open {raw} in {browser}"
                launch([b_bin, raw])
                return True, f"opened {raw} in {browser}"
        if dry_run:
            return True, f"dry-run: would open link {raw}"
        if not shutil.which("xdg-open"):
            return False, "xdg-open not installed"
        launch(["xdg-open", raw])
        return True, f"opened link {raw}"

    # 2. Window id from the list shown to the model
    if is_window_id(raw):
        if not focus_existing:
            return False, "switching windows needs Drive mode"
        wins, _ = find_windows(raw)
        if not wins:
            return False, f"no open window {raw}. Open windows: {'; '.join(list_for_model()[:12]) or 'none'}"
        return _switch_to(wins[0], dry_run=dry_run)

    # 3. Standard folders, paths, and anything the user called a folder
    if (folder := USER_FOLDERS.get(low)) is not None and folder.exists():
        return _open_folder(folder, dry_run=dry_run)
    m_folder = _FOLDER_SUFFIX.match(raw)
    if m_folder or raw.startswith(("/", "~")):
        name = m_folder[1] if m_folder else raw
        try:
            return _open_folder(USER_FOLDERS.get(name.lower()) or find_folder(name, prefix=True), dry_run=dry_run)
        except (UploadError, OSError) as exc:
            if not Path(raw).expanduser().is_file():
                return False, str(exc)
            return _open_folder(Path(raw).expanduser(), dry_run=dry_run)

    # 4. A window that is clearly meant: its app, its full title, or "REA terminal"
    wins, strength = find_windows(raw) if focus_existing else ([], 0)
    if strength >= KIND_NAMED:
        if len(wins) > 1 and strength < APP:
            return False, ambiguous(raw, wins)
        return _switch_to(wins[0], dry_run=dry_run)

    # 5. An installed app by name; then "REA terminal" that is not open yet; then a folder by name
    app = resolve_desktop_app(raw, fuzzy=False)
    problem = ""
    if app is None:
        if (m_term := _TERMINAL_SUFFIX.match(raw)) and (res := open_terminal_in(m_term[1], dry_run=dry_run))[0]:
            return res
        try:
            return _open_folder(find_folder(raw), dry_run=dry_run)
        except (UploadError, OSError) as exc:
            problem = str(exc) if "several" in str(exc) else ""

    # 6. Loose matches: part of a window title, part of an app name
    if app is None and wins:
        if len(wins) > 1:
            return False, ambiguous(raw, wins)
        return _switch_to(wins[0], dry_run=dry_run)
    app = app or resolve_desktop_app(raw)
    if app is not None:
        if dry_run:
            return True, f"dry-run: would launch app '{app.name}' ({app.desktop_id})"
        try:
            argv = shlex.split(app.exec_cmd)
            if app.terminal:
                term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal")
                if term:
                    argv = [term, "--"] + argv
            launch(argv)
            return True, f"launched '{app.name}'"
        except Exception as exc:
            return False, f"failed to launch '{app.name}': {exc}"

    # 7. Direct executable on PATH
    if bin_path := shutil.which(low):
        if dry_run:
            return True, f"dry-run: would launch '{bin_path}'"
        launch([bin_path])
        return True, f"launched '{raw}'"

    return False, problem or f"could not find an app, folder or open window matching '{raw}'"
