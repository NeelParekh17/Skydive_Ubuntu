"""Finds what was just downloaded, so that the model is told the path and does not have to search for it."""

from __future__ import annotations

import os
import re
from pathlib import Path

_PARTIAL = (".part", ".crdownload", ".tmp", ".download")


def download_folders(home: Path | None = None) -> list[Path]:
    """The user's download folder, and where Snap and Flatpak apps save when they cannot reach it (Firefox as a snap
    uses ~/snap/firefox/common if ~/Downloads is a link to another disk)."""
    home = home or Path.home()
    folders = [home / "Downloads"]
    try:
        dirs = (home / ".config/user-dirs.dirs").read_text()
        if m := re.search(r'^XDG_DOWNLOAD_DIR="(.+)"', dirs, re.M):
            folders.insert(0, Path(m[1].replace("$HOME", str(home))))
    except (OSError, UnicodeDecodeError):
        pass
    for pattern in ("snap/*/common", "snap/*/common/Downloads", "snap/*/current/Downloads", ".var/app/*/Downloads"):
        folders += sorted(home.glob(pattern))
    seen: dict[Path, Path] = {}
    for folder in folders:
        if folder != home and folder.is_dir():
            seen.setdefault(folder.resolve(), folder)
    return list(seen.values())


def new_downloads(since: float, *, home: Path | None = None, limit: int = 4) -> list[str]:
    """Files that arrived after `since` (seconds since the epoch), newest first."""
    found: list[tuple[float, str]] = []
    for folder in download_folders(home):
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.name.startswith(".") or e.name.endswith(_PARTIAL) or not e.is_file():
                        continue
                    st = e.stat()
                    if st.st_size and max(st.st_mtime, st.st_ctime) >= since:  # some servers set an old date
                        found.append((max(st.st_mtime, st.st_ctime), e.path))
        except OSError:
            continue
    return [path for _, path in sorted(found, reverse=True)[:limit]]
