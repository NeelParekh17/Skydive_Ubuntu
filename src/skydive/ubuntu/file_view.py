"""Show the model a picture file or a page of a PDF, without opening a window for it."""

from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageOps

from ..types import Frame
from .capture import _encode_jpeg

MAX_SIDE = 1600
MAX_BYTES = 100_000_000


def view_file(name: str, page: int = 1) -> Frame:
    """The picture, or that page of a PDF. Raises ValueError with a reason that the model can act on."""
    path = Path(name).expanduser()
    if not path.is_absolute():
        path = Path.home() / path
    if not path.is_file():
        raise ValueError(f"no such file: {path}")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path.name} is too big to view")
    with path.open("rb") as f:
        is_pdf = f.read(1024).lstrip().startswith(b"%PDF")
    if not is_pdf:
        return _frame(path)
    with tempfile.TemporaryDirectory(prefix="skydive-view-") as folder:
        out = Path(folder) / "page"
        size = ["-scale-to", str(MAX_SIDE)]
        cmd = ["pdftoppm", "-jpeg", *size, "-f", str(page), "-l", str(page), "-singlefile", "--", str(path), str(out)]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise ValueError("pdftoppm (package poppler-utils) is not installed; open the file in a viewer instead") from None
        except subprocess.TimeoutExpired:
            raise ValueError(f"page {page} of {path.name} takes too long to draw") from None
        picture = out.with_suffix(".jpg")
        if not picture.is_file():
            why = (res.stderr.strip().splitlines() or ["no such page"])[-1][:200]
            raise ValueError(f"page {page} of {path.name} cannot be shown: {why}")
        return _frame(picture)


def _frame(path: Path) -> Frame:
    try:
        with Image.open(path) as src:
            img = ImageOps.exif_transpose(src)
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            if img.mode in {"RGBA", "LA", "P", "PA"}:  # what is transparent is drawn on white, not black
                img = img.convert("RGBA")
                img = Image.alpha_composite(Image.new("RGBA", img.size, "white"), img)
            jpeg, (w, h) = _encode_jpeg(img, quality=85), img.size
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError(f"{path.name} is not a picture or PDF; read it with run") from None
    return Frame(jpeg=jpeg, width=w, height=h, screen_width=w, screen_height=h, captured_at=time.time())
