"""High-speed change-gated Ubuntu screen capture (X11 mss + Wayland fallback + Private window mask)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque

from PIL import Image, ImageChops, ImageDraw

from ..types import Frame
from .env import detect_session_type


def _encode_jpeg(img: Image.Image, quality: int = 75) -> bytes:
    buf = io.BytesIO()
    if img.mode != "RGB":
        img = img.convert("RGB")
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _downscale(img: Image.Image, max_width: int) -> Image.Image:
    if max_width > 0 and img.width > max_width:
        ratio = max_width / img.width
        new_h = max(1, round(img.height * ratio))
        return img.resize((max_width, new_h), Image.Resampling.LANCZOS)
    return img


def _thumbnail_gray(img: Image.Image) -> Image.Image:
    return img.convert("L").resize((64, 36), Image.Resampling.BILINEAR)


def _diff_ratio(prev_thumb: Image.Image | None, cur_thumb: Image.Image) -> float:
    if prev_thumb is None:
        return 1.0
    diff = ImageChops.difference(prev_thumb, cur_thumb)
    raw = diff.tobytes()
    if not raw:
        return 1.0
    changed = sum(1 for b in raw if b > 14)
    return changed / len(raw)


def _private_window_rects_x11(app_name: str) -> list[tuple[int, int, int, int]]:
    """Find visible X11 window rects matching `app_name` (WM_CLASS / title / PID)."""
    from .apps import list_running_windows

    target = app_name.strip().lower()
    rects: list[tuple[int, int, int, int]] = []
    for win in list_running_windows():
        if (
            target == win.app_name.lower()
            or target in win.app_name.lower()
            or target in win.wm_class.lower()
            or target in win.title.lower()
        ):
            if win.width > 10 and win.height > 10:
                rects.append((win.x, win.y, win.width, win.height))
    return rects


class ScreenCapturer:
    """Captures Ubuntu screen frames with change gating, downscaling, and Private Mode masking."""

    def __init__(
        self,
        *,
        max_width: int = 1280,
        jpeg_quality: int = 75,
        monitor_index: int = 1,
        private_app: str | None = None,
        fake: bool = False,
    ):
        self.max_width = max_width
        self.jpeg_quality = jpeg_quality
        self.monitor_index = monitor_index
        self.private_app = private_app or None
        self.fake = fake
        self._last_thumb: Image.Image | None = None
        self._frame_seq = 0
        self._lock = threading.Lock()
        self._ring: deque[Frame] = deque(maxlen=8)
        self._stop_event = threading.Event()
        self._bg_thread: threading.Thread | None = None

    def set_private_app(self, app_name: str | None) -> None:
        with self._lock:
            self.private_app = app_name.strip() if app_name and app_name.strip() else None
            self._last_thumb = None

    def _capture_raw(self) -> tuple[Image.Image, int, int, int, int]:
        if self.fake:
            img = Image.new("RGB", (1280, 720), color=(24, 28, 38))
            draw = ImageDraw.Draw(img)
            draw.rectangle([40, 40, 1240, 100], fill=(38, 45, 62))
            draw.text((64, 62), "Skydive Ubuntu — Simulated Desktop (1280x720)", fill=(235, 240, 250))
            draw.rectangle([460, 290, 820, 420], outline=(255, 122, 47), width=3)
            draw.text((530, 345), "Demo Target Window", fill=(255, 255, 255))
            return img, 0, 0, 1280, 720

        session = detect_session_type()
        if os.environ.get("DISPLAY"):
            try:
                import mss

                with mss.mss() as sct:
                    idx = self.monitor_index if self.monitor_index < len(sct.monitors) else 0
                    mon = sct.monitors[idx]
                    raw = sct.grab(mon)
                    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                    return img, int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
            except Exception as exc:
                if session == "x11":
                    raise RuntimeError(f"X11 screen capture failed: {exc}") from exc

        # Wayland fallback via grim or gnome-screenshot
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        try:
            if shutil.which("grim"):
                subprocess.run(["grim", tmp_path], check=True, timeout=5, capture_output=True)
            elif shutil.which("gnome-screenshot"):
                subprocess.run(["gnome-screenshot", "-f", tmp_path], check=True, timeout=5, capture_output=True)
            else:
                raise RuntimeError(
                    "No Wayland screenshot backend found. On Wayland install `grim` (wlroots) "
                    "or `gnome-screenshot`, or switch to Ubuntu on Xorg."
                )
            img = Image.open(tmp_path).convert("RGB")
            return img, 0, 0, img.width, img.height
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def capture(self, *, force: bool = True, min_diff: float = 0.008) -> Frame | None:
        """Capture one frame. When `force=False`, returns None if screen did not change enough."""
        img, sx, sy, sw, sh = self._capture_raw()

        # Private Mode (fail-closed): black out everything except the chosen app's windows
        with self._lock:
            private_app = self.private_app
        if private_app and not self.fake:
            rects = _private_window_rects_x11(private_app)
            if not rects:
                raise RuntimeError(
                    f"Private mode: no visible window found for '{private_app}'. "
                    "Refusing to fall back to whole-screen capture."
                )
            masked = Image.new("RGB", img.size, color=(0, 0, 0))
            for rx, ry, rw, rh in rects:
                lx = max(0, rx - sx)
                ly = max(0, ry - sy)
                rx2 = min(img.width, lx + rw)
                ry2 = min(img.height, ly + rh)
                if rx2 > lx and ry2 > ly:
                    crop = img.crop((lx, ly, rx2, ry2))
                    masked.paste(crop, (lx, ly))
            img = masked

        thumb = _thumbnail_gray(img)
        with self._lock:
            ratio = _diff_ratio(self._last_thumb, thumb)
            if not force and ratio < min_diff:
                return None
            self._last_thumb = thumb
            self._frame_seq += 1
            seq = self._frame_seq

        scaled = _downscale(img, self.max_width)
        jpeg = _encode_jpeg(scaled, self.jpeg_quality)
        frame = Frame(
            jpeg=jpeg,
            width=scaled.width,
            height=scaled.height,
            screen_x=sx,
            screen_y=sy,
            screen_width=sw,
            screen_height=sh,
            captured_at=time.time(),
            diff_ratio=ratio,
            private_app=private_app,
            frame_id=seq,
        )
        with self._lock:
            self._ring.append(frame)
        return frame

    def grab(self) -> Image.Image:
        return self._capture_raw()[0]

    @staticmethod
    def text_appeared(idle_a: Image.Image, idle_b: Image.Image, after: Image.Image) -> bool:
        """Did typing change anything, ignoring areas that were already animating between the idle shots?"""

        def diff(a: Image.Image, b: Image.Image) -> Image.Image:
            return ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)

        changed = diff(idle_b, after)
        if busy := diff(idle_a, idle_b).getbbox():
            box = (busy[0] - 40, busy[1] - 40, busy[2] + 40, busy[3] + 40)
            if (box[2] - box[0]) * (box[3] - box[1]) > 0.5 * after.width * after.height:
                return True  # too much movement (e.g. a video) to judge
            changed.paste(0, box)
        return changed.histogram()[255] > 60  # more than a blinking caret

    def thumbnail(self) -> Image.Image:
        return _thumbnail_gray(self._capture_raw()[0])

    @staticmethod
    def changed(before: Image.Image, after: Image.Image) -> bool:
        """True if anything clearly visible differs between two thumbnails."""
        return _diff_ratio(before, after) > 0.0005

    def wait_until_settled(self, *, min_s: float, max_s: float) -> None:
        """Block until the screen stops changing, so the next screenshot isn't a half-loaded page."""
        t0 = time.monotonic()
        time.sleep(min_s)
        prev = _thumbnail_gray(self._capture_raw()[0])
        while time.monotonic() - t0 < max_s:
            time.sleep(0.15)
            cur = _thumbnail_gray(self._capture_raw()[0])
            if _diff_ratio(prev, cur) < 0.004:
                return
            prev = cur

    def latest(self, max_age_s: float = 1.5) -> Frame:
        """Return a fresh cached frame from the ring buffer, or capture immediately."""
        with self._lock:
            if self._ring and (time.time() - self._ring[-1].captured_at) <= max_age_s:
                return self._ring[-1]
        frame = self.capture(force=True)
        assert frame is not None
        return frame

    def crop_region(self, frame: Frame, x: int, y: int, w: int, h: int) -> Frame:
        """Crop a zoomed region from `frame` (used for `inspect` and `copy`)."""
        img = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
        x1 = max(0, min(img.width - 1, x))
        y1 = max(0, min(img.height - 1, y))
        x2 = max(x1 + 1, min(img.width, x1 + w))
        y2 = max(y1 + 1, min(img.height, y1 + h))
        cropped = img.crop((x1, y1, x2, y2))
        sx, sy = frame.to_screen_coords(x1, y1)
        sx2, sy2 = frame.to_screen_coords(x2, y2)
        return Frame(
            jpeg=_encode_jpeg(cropped, quality=88),
            width=cropped.width,
            height=cropped.height,
            screen_x=sx,
            screen_y=sy,
            screen_width=max(1, sx2 - sx),
            screen_height=max(1, sy2 - sy),
            captured_at=time.time(),
            private_app=frame.private_app,
        )

    def start_background(self, fps: float = 2.0) -> None:
        if self._bg_thread and self._bg_thread.is_alive():
            return
        self._stop_event.clear()
        interval = max(0.2, 1.0 / max(0.5, fps))

        def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    self.capture(force=not bool(self._ring), min_diff=0.015)
                except Exception:
                    pass
                self._stop_event.wait(interval)

        self._bg_thread = threading.Thread(target=_loop, name="skydive-capture", daemon=True)
        self._bg_thread.start()

    def stop_background(self) -> None:
        self._stop_event.set()
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=1.5)
