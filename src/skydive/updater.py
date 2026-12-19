"""Finds out whether there is a new version of Skydive, and installs it.

Once a day the app asks GitHub for the number of the latest release. The request holds nothing about the user or the
computer, not even the installed version (GitHub sees the IP address, as with any web page); `check_updates = false`
turns it off. Nothing is downloaded or installed until the user says so.

How it is installed depends on how Skydive got here:
- the .deb: download, compare with SHA256SUMS, and let apt install it after Ubuntu's own password window
- a git checkout (also made by get-skydive.sh): move it to the new release, unless the user has changed the code
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from importlib import metadata
from pathlib import Path
from typing import Callable

import httpx

from . import __version__
from .config import data_dir

REPO = "NeelParekh17/Skydive_Ubuntu"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download"
DEB_HOME = Path("/opt/skydive-ubuntu")
EVERY_S = 24 * 3600.0
MAX_BYTES = 300_000_000
HEADERS = {"User-Agent": "skydive-ubuntu"}

# Runs as root. The file is copied first and checked after that, so that nothing can swap it in between.
_INSTALL_DEB = """
set -eu
dir="$(mktemp -d)"
trap 'rm -rf "$dir"' EXIT
chmod 755 "$dir"
cp -- "$1" "$dir/skydive-ubuntu.deb"
chmod 644 "$dir/skydive-ubuntu.deb"
echo "$2  $dir/skydive-ubuntu.deb" | sha256sum --check --quiet
export DEBIAN_FRONTEND=noninteractive
apt-get install -y --no-remove -o DPkg::Lock::Timeout=300 "$dir/skydive-ubuntu.deb"
"""


class UpdateError(Exception):
    """In words for the user."""


def parse_version(text: str) -> tuple[int, ...] | None:
    """(0, 2, 1) for "0.2.1" or "v0.2.1"; None for anything else, also pre-releases."""
    m = re.fullmatch(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", text.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def is_newer(version: str, than: str = __version__) -> bool:
    new, old = parse_version(version), parse_version(than)
    return new is not None and old is not None and new > old


def release_page(version: str) -> str:
    return f"https://github.com/{REPO}/releases/tag/v{version}"


# ---- Checking ----
def _state_file() -> Path:
    return data_dir() / "update.json"


def _state() -> dict[str, object]:
    try:
        data = json.loads(_state_file().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(**changes: object) -> None:
    try:
        path = _state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**_state(), **changes}))
    except OSError:
        pass


def latest_version() -> str:
    """Asks GitHub for the latest release."""
    try:
        res = httpx.get(LATEST_URL, headers=HEADERS, timeout=10.0, follow_redirects=True)
        res.raise_for_status()
        tag = str(res.json().get("tag_name") or "")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise UpdateError("Could not reach GitHub to look for a new version. Try again later.") from exc
    if parse_version(tag) is None:
        raise UpdateError(f"GitHub gave an unexpected version: {tag[:40]!r}")
    _remember(checked_at=time.time(), latest=tag.removeprefix("v"))
    return tag.removeprefix("v")


def daily_check() -> str:
    """The new version to tell the user about, or "". Goes online at most once a day and never raises."""
    state = _state()
    last = state.get("checked_at")
    latest = str(state.get("latest") or "")
    if not isinstance(last, (int, float)) or not 0 <= time.time() - last < EVERY_S:
        _remember(checked_at=time.time())  # also when it fails: without internet it must not try all the time
        try:
            latest = latest_version()
        except UpdateError:
            pass
    return latest if is_newer(latest) else ""


def is_postponed(version: str) -> bool:
    return _state().get("postponed") == version


def postpone(version: str) -> None:
    """The user said "Later": no banner for this version any more. The tray menu keeps offering it."""
    _remember(postponed=version)


# ---- Installing ----
def install_kind() -> str:
    """deb | git | other"""
    code = Path(__file__).resolve()
    if code.is_relative_to(DEB_HOME):
        return "deb"
    root = code.parents[2]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return "git"
    return "other"


def install(version: str, progress: Callable[[str], None] = lambda _text: None) -> None:
    """Install release `version`. Raises UpdateError; the old version keeps working then."""
    if parse_version(version) is None:
        raise UpdateError("That is not a version number.")
    kind = install_kind()
    if kind == "deb":
        _install_deb(version, progress)
    elif kind == "git":
        _install_git(version, progress, Path(__file__).resolve().parents[2])
    else:
        raise UpdateError(f"This copy cannot update itself. Download the new version from {release_page(version)}")


def _download(url: str, target: Path, progress: Callable[[int], None] = lambda _pct: None) -> str:
    """Save `url` and return its SHA-256."""
    digest, size = hashlib.sha256(), 0
    try:
        with httpx.stream("GET", url, headers=HEADERS, timeout=30.0, follow_redirects=True) as res:
            res.raise_for_status()
            total = int(res.headers.get("content-length") or 0)
            with target.open("wb") as f:
                for chunk in res.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise UpdateError("The download is far larger than it should be, so it was stopped.")
                    f.write(chunk)
                    digest.update(chunk)
                    if total:
                        progress(min(100, size * 100 // total))
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise UpdateError("The download failed. Check the internet connection and try again.") from exc
    return digest.hexdigest()


def _expected_sum(sums: str, name: str) -> str:
    for line in sums.splitlines():
        digest, _, file = line.partition(" ")
        if file.strip().lstrip("*") == name and re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    raise UpdateError("The release has no checksum for this package, so it was not installed.")


def _install_deb(version: str, progress: Callable[[str], None]) -> None:
    arch = subprocess.run(["dpkg", "--print-architecture"], capture_output=True, text=True).stdout.strip() or "amd64"
    name = f"skydive-ubuntu_{version}_{arch}.deb"
    with tempfile.TemporaryDirectory(prefix="skydive-update-") as tmp:
        progress(f"Downloading version {version}…")
        _download(f"{DOWNLOADS}/v{version}/SHA256SUMS", Path(tmp) / "SHA256SUMS")
        want = _expected_sum((Path(tmp) / "SHA256SUMS").read_text(errors="replace"), name)
        deb = Path(tmp) / name
        if _download(f"{DOWNLOADS}/v{version}/{name}", deb) != want:
            raise UpdateError("The download does not match its checksum, so it was not installed. Try again later.")
        progress("Enter your password to install it. This can take a few minutes…")
        root = ["pkexec"] if shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) else ["sudo"]
        with open(Path(tmp) / "log", "w+", errors="replace") as log:  # no pipe: closing Skydive must not break apt
            res = subprocess.run(
                [*root, "/bin/sh", "-c", _INSTALL_DEB, "skydive-update", str(deb), want],
                stdout=log,
                stderr=log if root == ["pkexec"] else None,
            )
            log.seek(0)
            output = log.read()
    if root == ["pkexec"] and res.returncode in (126, 127):
        raise UpdateError("Nothing was installed, because the password was not given.")
    if res.returncode != 0:
        tail = " ".join(output.split()[-40:])
        raise UpdateError(f"Ubuntu could not install the update: {tail[-300:] or 'no reason given'}")


def _run(cmd: list[str], cwd: Path, error: str) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        res = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
    except OSError as exc:
        raise UpdateError(f"{error} ({exc})") from exc
    if res.returncode != 0:
        raise UpdateError(f"{error} {' '.join((res.stderr or res.stdout).split())[-300:]}".strip())
    return res.stdout.strip()


def has_gpu_voice() -> bool:
    try:
        metadata.version("onnxruntime-gpu")
        return True
    except metadata.PackageNotFoundError:
        return False


def _install_git(version: str, progress: Callable[[str], None], root: Path) -> None:
    def git(*args: str, error: str = "Git could not get the new version.") -> str:
        return _run(["git", *args], root, error)

    if git("status", "--porcelain", "--untracked-files=no"):
        raise UpdateError(f"You have changed the code in {root}, so it was left alone. Update it with git yourself.")
    progress(f"Downloading version {version}…")
    tag, old = f"v{version}", git("rev-parse", "HEAD")
    deeper = ["--unshallow"] if git("rev-parse", "--is-shallow-repository") == "true" else []
    git("fetch", "--quiet", *deeper, f"https://github.com/{REPO}.git", f"refs/tags/{tag}:refs/tags/{tag}")
    on_branch = git("rev-parse", "--abbrev-ref", "HEAD") != "HEAD"
    if on_branch:
        git("merge", "--quiet", "--ff-only", tag, error=f"Your copy in {root} has its own commits, so it was left alone.")
    else:
        git("checkout", "--quiet", tag)
    progress("Installing. This can take a few minutes…")
    gpu = has_gpu_voice()
    pip = [sys.executable, "-m", "pip", "install", "--quiet"]
    if subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True).returncode != 0:
        pip = ["uv", "pip", "install", "--quiet", "--python", sys.executable]
    try:
        _run([*pip, "-e", ".[gui]"], root, "The new version could not be installed.")
    except UpdateError:
        git("reset", "--quiet", "--keep", old) if on_branch else git("checkout", "--quiet", old)
        raise
    if gpu:  # the line above brings back the processor-only package next to it
        progress("Setting up the graphics card for voice…")
        try:
            _run([sys.executable, "-m", "skydive.cli", "setup", "gpu"], root, "")
        except UpdateError:
            pass  # voice still works on the processor


def restart(*args: str) -> None:
    """Start the app again as soon as this process has ended."""
    wait = 'n=0; while kill -0 "$1" 2>/dev/null && [ $n -lt 150 ]; do sleep 0.2; n=$((n+1)); done; shift; exec "$@"'
    subprocess.Popen(
        ["/bin/sh", "-c", wait, "skydive-restart", str(os.getpid()), sys.executable, "-m", "skydive.cli", "gui", *args],
        cwd=Path.home(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
