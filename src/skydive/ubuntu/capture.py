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
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable, Iterator

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ..types import Frame
from .env import detect_session_type


if TYPE_CHECKING:
    from ..safety.shield import PrivacyShield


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


def small_picture(img: Image.Image) -> Image.Image:
    return img.convert("L").resize((64, 36), Image.Resampling.BILINEAR)


def _shape_differs(a: Image.Image, b: Image.Image) -> bool:
    """True if two small grey pictures show different things. Highlighting (brighter, darker, inverted) does not count."""
    pa, pb = a.tobytes(), b.tobytes()
    ma, mb = sum(pa) / len(pa), sum(pb) / len(pb)
    da, db = [v - ma for v in pa], [v - mb for v in pb]
    sa, sb = (sum(v * v for v in da) / len(da)) ** 0.5, (sum(v * v for v in db) / len(db)) ** 0.5
    if min(sa, sb) < 4:  # one of them is empty
        return max(sa, sb) > 16
    return abs(sum(x * y for x, y in zip(da, db)) / len(da) / (sa * sb)) < 0.5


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

# The desktop shows a window's new content on its next picture, and the screen recording gets it after that
OVERLAY_GONE_S = 0.12  # at most
OVERLAY_BACK_S = 0.25  # the overlay stays away this long after a picture, because the next one often follows at once
LATE_PIXELS = 200  # a late caret, tick or focus ring is not worth asking the model again; a few words are more
STILL_S = 0.25  # the picture has come to rest
RESULT_RATIO = 0.012  # part of the screen that differs when a page, menu or dialog has appeared; a button is smaller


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
        self._last_raw: Image.Image | None = None  # what the last frame was made from
        self._frame_seq = 0
        self._lock = threading.Lock()
        self._ring: deque[Frame] = deque(maxlen=8)
        self._stop_event = threading.Event()
        self._bg_thread: threading.Thread | None = None
        self.shield: PrivacyShield | None = None
        self.last_hidden: list[str] = []
        # Set by the GUI, whose overlay is on screen. Returns True if something was drawn there
        self.hide_own_windows: Callable[[bool], bool] | None = None
        self._clean_depth = 0
        self._clean_lock = threading.Lock()
        self._overlay_gone = False  # something was drawn there, and it is hidden now
        self._bring_back: threading.Timer | None = None

    @contextmanager
    def clean(self) -> Iterator[None]:
        """While this is open, TuxDive's own overlay is not in the picture: the model must not mistake the
        companion for part of an app, and its movement must not look like the app reacting."""
        with self._clean_lock:
            self._clean_depth += 1
            if self._clean_depth == 1 and self.hide_own_windows:
                if self._bring_back is not None:
                    self._bring_back.cancel()
                    self._bring_back = None
                if not self._overlay_gone:
                    self._hide_overlay(self.hide_own_windows)
        try:
            yield
        finally:
            with self._clean_lock:
                self._clean_depth -= 1
                if self._clean_depth == 0 and self.hide_own_windows:
                    timer = threading.Timer(OVERLAY_BACK_S, self._show_overlay)
                    timer.daemon = True
                    self._bring_back = timer
                    timer.start()

    def _hide_overlay(self, hide: Callable[[bool], bool]) -> None:
        """Hide the overlay, and wait until it has left the picture."""
        try:
            shown = self.grab()
        except Exception:
            shown = None
        t1 = time.monotonic()
        self._overlay_gone = hide(True)
        if not self._overlay_gone:
            return
        time.sleep(0.03)
        while shown is not None and time.monotonic() - t1 < OVERLAY_GONE_S:
            # It takes about 50 ms; what has changed sooner is something else
            if not self.still(shown, self.grab()) and time.monotonic() - t1 > 0.045:
                return
            time.sleep(0.005)
        time.sleep(max(0.0, OVERLAY_GONE_S - (time.monotonic() - t1)))

    def _show_overlay(self) -> None:
        with self._clean_lock:
            if self._clean_depth or self._bring_back is None or threading.current_thread() is not self._bring_back:
                return  # another picture is being taken
            self._bring_back, self._overlay_gone = None, False
            if self.hide_own_windows:
                self.hide_own_windows(False)

    def set_private_app(self, app_name: str | None) -> None:
        with self._lock:
            self.private_app = app_name.strip() if app_name and app_name.strip() else None
            self._last_thumb = None

    def _capture_raw(self) -> tuple[Image.Image, int, int, int, int]:
        if self.fake:
            img = Image.new("RGB", (1280, 720), color=(24, 28, 38))
            draw = ImageDraw.Draw(img)
            draw.rectangle([40, 40, 1240, 100], fill=(38, 45, 62))
            draw.text((64, 62), "TuxDive — Simulated Desktop (1280x720)", fill=(235, 240, 250))
            draw.rectangle([460, 290, 820, 420], outline=(255, 122, 47), width=3)
            draw.text((530, 345), "Demo Target Window", fill=(255, 255, 255))
            return img, 0, 0, 1280, 720

        session = detect_session_type()
        problem = ""
        if session == "wayland":
            from .portal import PortalUnavailable, shared_session

            # The X11 grabber would return a black picture here, because DISPLAY only reaches XWayland
            try:
                return shared_session().grab()
            except PortalUnavailable as exc:
                problem = str(exc)
        elif os.environ.get("DISPLAY"):
            try:
                import mss

                with getattr(mss, "MSS", mss.mss)() as sct:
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
                raise RuntimeError(problem or "no way to take a screenshot was found; run `tuxdive doctor`")
            img = Image.open(tmp_path).convert("RGB")
            return img, 0, 0, img.width, img.height
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def capture(self, *, force: bool = True, min_diff: float = 0.008, clean: bool = True) -> Frame | None:
        """Capture one frame. When `force=False`, returns None if screen did not change enough."""
        if clean:
            with self.clean():
                img, sx, sy, sw, sh = self._capture_raw()
        else:
            img, sx, sy, sw, sh = self._capture_raw()

        raw = img  # only compared with later pictures, never sent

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
            fx, fy = img.width / max(1, sw), img.height / max(1, sh)  # a scaled Wayland display has more pixels
            rects = [
                (sx + round((rx - sx) * fx), sy + round((ry - sy) * fy), round(rw * fx), round(rh * fy))
                for rx, ry, rw, rh in rects
            ]
            for rx, ry, rw, rh in rects:
                lx = max(0, rx - sx)
                ly = max(0, ry - sy)
                rx2 = min(img.width, lx + rw)
                ry2 = min(img.height, ly + rh)
                if rx2 > lx and ry2 > ly:
                    crop = img.crop((lx, ly, rx2, ry2))
                    masked.paste(crop, (lx, ly))
            img = masked

        if self.shield is not None and self.shield.enabled and not self.fake:
            from .apps import list_running_windows

            img, hidden = self.shield.black_out(img, (sx, sy, sw, sh), list_running_windows())
            self.last_hidden = hidden
        else:
            self.last_hidden = []

        thumb = small_picture(img)
        with self._lock:
            self._last_raw = raw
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

    def display_scale(self) -> float:
        """Picture pixels per desktop pixel: 1.25 on a Wayland display set to 125%, always 1 on X11."""
        if self.fake or detect_session_type() != "wayland":
            return 1.0
        from .portal import shared_session

        session = shared_session()
        return session.stream_size[0] / session.size[0] if session.size[0] and session.stream_size[0] else 1.0

    def grab(self) -> Image.Image:
        return self._capture_raw()[0]

    @staticmethod
    def text_appeared(
        idle_a: Image.Image, idle_b: Image.Image, after: Image.Image, *, since: Image.Image | None = None
    ) -> bool:
        """Did anything change since `idle_b` (or `since`), ignoring areas already animating between the idle shots?"""

        def diff(a: Image.Image, b: Image.Image) -> Image.Image:
            return ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)

        changed = diff(since or idle_b, after)
        moving = diff(idle_a, idle_b)
        # A blinking caret sits right where the text will appear, so its surroundings must count
        if moving.histogram()[255] > 60 and (busy := moving.getbbox()):
            box = (busy[0] - 40, busy[1] - 40, busy[2] + 40, busy[3] + 40)
            if (box[2] - box[0]) * (box[3] - box[1]) > 0.5 * after.width * after.height:
                return True  # too much movement (e.g. a video) to judge
            changed.paste(0, box)
        return changed.histogram()[255] > 60  # more than a blinking caret

    @staticmethod
    def still(a: Image.Image, b: Image.Image, pixels: int = 60) -> bool:
        """No more movement between two shots than a blinking caret."""
        diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)
        return diff.histogram()[255] <= pixels

    def thumbnail(self) -> Image.Image:
        with self.clean():
            return small_picture(self._capture_raw()[0])

    @staticmethod
    def changed(before: Image.Image, after: Image.Image) -> bool:
        """True if anything clearly visible differs between two thumbnails."""
        return _diff_ratio(before, after) > 0.0005

    def wait_until_settled(
        self, *, min_s: float, max_s: float, should_stop: Callable[[], bool] = lambda: False
    ) -> None:
        """Block until the screen stops changing, so the next screenshot isn't a half-loaded page."""
        t0 = time.monotonic()
        time.sleep(min_s)
        prev = small_picture(self._capture_raw()[0])
        while time.monotonic() - t0 < max_s and not should_stop():
            time.sleep(0.15)
            cur = small_picture(self._capture_raw()[0])
            if _diff_ratio(prev, cur) < 0.004:
                return
            prev = cur

    def wait_for_reaction(self, before: Image.Image | None, max_s: float) -> None:
        """Wait `max_s`, or less if a dialog, menu or new content has appeared since `before` and stands still."""
        until = time.monotonic() + max_s
        try:
            prev = None
            while time.monotonic() < until - 0.05:
                time.sleep(0.05)
                cur = self.grab()
                if (
                    before is not None
                    and prev is not None
                    and self.still(prev, cur)
                    and _diff_ratio(before, small_picture(cur)) >= RESULT_RATIO
                    and (self.hide_own_windows is None or _diff_ratio(before, self.thumbnail()) >= RESULT_RATIO)
                ):
                    return
                prev = cur
        except Exception:
            pass
        time.sleep(max(0.0, until - time.monotonic()))

    def _strip(self, area: tuple[int, int, int, int] | None) -> tuple[Image.Image, Image.Image | None]:
        """The screen, and the part of it at `area` (desktop coordinates)."""
        img, sx, sy, sw, sh = self._capture_raw()
        if area is None or not sw or not sh:
            return img, None
        fx, fy = img.width / sw, img.height / sh
        x, y, w, h = area
        box = (
            max(0, round((x - sx) * fx)),
            max(0, round((y - sy) * fy)),
            min(img.width, round((x - sx + w) * fx)),
            min(img.height, round((y - sy + h) * fy)),
        )
        return img, img.crop(box).convert("L") if box[2] > box[0] and box[3] > box[1] else None

    def wait_for_result(
        self,
        before: Image.Image | None,
        *,
        give_up_s: float,
        max_s: float,
        tabs: tuple[int, int, int, int] | None = None,
        new_title: Callable[[], bool] = lambda: False,
        should_stop: Callable[[], bool] = lambda: False,
        since: float | None = None,
        peek_s: float | None = None,
    ) -> str:
        """Block until the last action has shown its result, and no longer. Says why it ended.

        `before` is the screen just before the action. A pressed button or a focus ring is not a result yet: with
        no more than that, this waits until `give_up_s`. `tabs` is where a browser shows its tabs: a tab that is
        loading has a turning circle, so nothing is ready while something moves there (at most until `max_s`).

        With `peek_s`, a screen that stands perfectly still after that time is reported as "peek": the caller may
        start on it, but has to `watch` it, because the result may still come.
        """
        t0 = since if since is not None else time.monotonic()
        prev_img, prev_tabs = self._strip(tabs)
        prev = small_picture(prev_img)
        loaded = False
        still_since = time.monotonic()
        result_at: float | None = None
        while not should_stop():
            time.sleep(0.05)
            img, cur_tabs = self._strip(tabs)
            cur, now = small_picture(img), time.monotonic()
            loading = False
            if prev_tabs is not None and cur_tabs is not None and prev_tabs.size == cur_tabs.size:
                moved = ImageChops.difference(prev_tabs, cur_tabs).point(lambda v: 255 if v > 24 else 0)
                loading = moved.histogram()[255] > 6
            loaded = loaded or loading
            motionless = self.still(prev_img, img)
            prev_img = img
            if loading or _diff_ratio(prev, cur) >= 0.004:
                still_since = now
            prev, prev_tabs = cur, cur_tabs
            if now - t0 >= max_s:
                return "time"
            if peek_s is not None and motionless and not loading:
                if before is not None and _diff_ratio(before, cur) >= RESULT_RATIO:
                    if self.hide_own_windows is None or _diff_ratio(before, self.thumbnail()) >= RESULT_RATIO:
                        return "peek at the result"
                elif now - t0 >= peek_s and (not loaded or now - still_since >= 0.1):
                    return "peek"  # also after loading: the new page may look much like the old one
            if now - still_since < STILL_S:
                # A page full of adverts never comes to rest
                if result_at is not None and now - result_at > 1.2:
                    return "result, still moving"
                continue
            if result_at is None and before is not None and _diff_ratio(before, cur) >= RESULT_RATIO:
                # The companion may have moved there, so look again without it
                if self.hide_own_windows is None or _diff_ratio(before, self.thumbnail()) >= RESULT_RATIO:
                    result_at = now
            if result_at is not None or new_title():
                return "result"
            if now - t0 >= give_up_s:
                return "no result"
        return "stopped"

    def watch(
        self,
        until: float,
        *,
        tabs: tuple[int, int, int, int] | None = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> bool:
        """Has the screen moved on from the last captured frame, at any time up to `until` (monotonic)?"""
        seen = self._last_raw
        if seen is None:
            return False
        small, prev_tabs = small_picture(seen), None
        while not should_stop():
            time.sleep(0.1)
            img, cur_tabs = self._strip(tabs)
            if prev_tabs is not None and cur_tabs is not None and prev_tabs.size == cur_tabs.size:
                moved = ImageChops.difference(prev_tabs, cur_tabs).point(lambda v: 255 if v > 24 else 0)
                if moved.histogram()[255] > 6:
                    return True  # the tab has begun to load something
            prev_tabs = cur_tabs
            over = time.monotonic() >= until
            # Something small is looked for once, at the end: then the overlay has to be hidden for it
            if _diff_ratio(small, small_picture(img)) >= 0.004 or (over and not self.still(seen, img, LATE_PIXELS)):
                if self.hide_own_windows is None:
                    return True
                with self.clean():
                    if not self.still(seen, self.grab(), LATE_PIXELS):
                        return True
            if over:
                return False
        return False

    def wait_for_change(
        self,
        max_s: float,
        *,
        since_frame: bool = False,
        arrived: Callable[[], bool] = lambda: False,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> str:
        """Wait up to `max_s`, but only until something new has appeared and stands still, or `arrived`.
        What already moves at the start (a spinner, a video) does not count. Returns what ended it, or "".
        With `since_frame`, new is what the last captured frame did not show yet, even if it came before this."""
        t0 = time.monotonic()

        def left() -> float:
            return max_s - (time.monotonic() - t0)

        def pause(s: float) -> None:
            time.sleep(max(0.0, min(s, left())))

        with self.clean():
            idle_a = self.grab()
        pause(0.4)
        with self.clean():
            idle_b = self.grab()
        if not self.still(idle_a, idle_b):
            pause(0.4)
            with self.clean():
                idle_c = self.grab()
            if self.still(idle_b, idle_c):
                idle_a = idle_b  # it changed once, so that was no spinner
        seen = self._last_raw if since_frame else None
        prev, still_since, checked = idle_b, time.monotonic(), 0.0
        while left() > 0 and not should_stop():
            pause(0.2)
            if arrived():
                return "a download finished"
            cur, now = self.grab(), time.monotonic()
            if self.text_appeared(idle_a, idle_b, cur, since=prev):
                still_since = now
            prev = cur
            if now - still_since < 0.6 or now - t0 < 1.0 or now - checked < 0.8:
                continue
            if self.text_appeared(idle_a, idle_b, cur, since=seen):
                checked = now
                with self.clean():  # it may have been the companion that moved
                    cur = self.grab()
                if self.text_appeared(idle_a, idle_b, cur, since=seen):
                    return "the screen changed"
        return ""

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

    @staticmethod
    def covered(before: Image.Image, img: Image.Image, sx: int, sy: int, area: tuple[int, int, int, int]) -> bool:
        """Has something opened over this place since `before`, even something as pale as the page itself?

        Neither picture is compressed, so a small difference in colour is enough. It has to be a solid area: browsers redraw the edges of letters a little differently when something near them changes."""
        cx, cy, cw, ch = area
        if before.size != img.size or cw <= 0 or ch <= 0:
            return False
        rx, ry = img.width / cw, img.height / ch
        box = tuple(round(v) for v in ((sx - 16 - cx) * rx, (sy - 16 - cy) * ry, (sx + 16 - cx) * rx, (sy + 16 - cy) * ry))
        diff = ImageChops.difference(before.crop(box).convert("RGB"), img.crop(box).convert("RGB")).convert("L")
        solid = diff.point(lambda v: 255 if v > 4 else 0).filter(ImageFilter.MinFilter(5))
        return solid.histogram()[255] > 0.08 * diff.width * diff.height

    @staticmethod
    def patch_changed(
        frame: Frame,
        sx: int,
        sy: int,
        current_img: Image.Image,
        current_area: tuple[int, int, int, int],
        *,
        radius: int = 36,
        threshold: float = 0.22,
        shape: bool = True,
    ) -> bool:
        """True when the local patch around screen point `(sx, sy)` changed visibly since `frame`.

        Guards against stale clicks when a popup, toast, or layout shift appears right before a click.
        """
        if not frame.jpeg:
            return False
        try:
            old_img = Image.open(io.BytesIO(frame.jpeg)).convert("L")
        except Exception:
            return False
        fx, fy = frame.from_screen_coords(sx, sy)
        ox1, oy1 = max(0, fx - radius), max(0, fy - radius)
        ox2, oy2 = min(old_img.width, fx + radius), min(old_img.height, fy + radius)
        if ox2 - ox1 < 8 or oy2 - oy1 < 8:
            return False

        cx, cy, cw, ch = current_area
        if cw <= 0 or ch <= 0:
            return False
        sx1, sy1 = frame.to_screen_coords(ox1, oy1)
        sx2, sy2 = frame.to_screen_coords(ox2, oy2)
        rx = current_img.width / max(1, cw)
        ry = current_img.height / max(1, ch)
        nx1 = max(0, min(current_img.width - 1, round((sx1 - cx) * rx)))
        ny1 = max(0, min(current_img.height - 1, round((sy1 - cy) * ry)))
        nx2 = max(nx1 + 1, min(current_img.width, round((sx2 - cx) * rx)))
        ny2 = max(ny1 + 1, min(current_img.height, round((sy2 - cy) * ry)))

        old_patch = old_img.crop((ox1, oy1, ox2, oy2)).resize((48, 48), Image.Resampling.BILINEAR)
        new_patch = current_img.crop((nx1, ny1, nx2, ny2)).convert("L").resize((48, 48), Image.Resampling.BILINEAR)
        diff = ImageChops.difference(old_patch, new_patch)
        raw = diff.tobytes()
        if not raw:
            return False
        changed = sum(1 for b in raw if b > 24)
        if (changed / len(raw)) > threshold:
            return True
        if not shape:
            return False
        # In a dark theme another button in the same place is hardly brighter or darker, but it has another shape
        mid, r = 24, max(6, round(24 * 16 / radius))
        box = (mid - r, mid - r, mid + r, mid + r)
        return _shape_differs(old_patch.crop(box), new_patch.crop(box))

    @staticmethod
    def preview_crop(
        frame: Frame,
        x: int,
        y: int,
        w: int = 0,
        h: int = 0,
        *,
        pad: int = 44,
    ) -> bytes:
        """Render a compact JPEG crop around a target point/box in `frame` coords for confirmation previews."""
        if not frame.jpeg:
            return b""
        try:
            img = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")
        except Exception:
            return b""
        if w > 0 and h > 0:
            x1, y1 = max(0, x - pad), max(0, y - pad)
            x2, y2 = min(img.width, x + w + pad), min(img.height, y + h + pad)
            crop = img.crop((x1, y1, max(x1 + 1, x2), max(y1 + 1, y2)))
            draw = ImageDraw.Draw(crop)
            draw.rectangle([x - x1, y - y1, x - x1 + w, y - y1 + h], outline=(255, 114, 42), width=3)
        else:
            x1, y1 = max(0, x - pad * 2), max(0, y - pad)
            x2, y2 = min(img.width, x + pad * 2), min(img.height, y + pad)
            crop = img.crop((x1, y1, max(x1 + 1, x2), max(y1 + 1, y2)))
            draw = ImageDraw.Draw(crop)
            cx, cy = x - x1, y - y1
            r = 12
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 114, 42), width=3)
            draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=(255, 114, 42))
        if crop.width > 260:
            ratio = 260 / crop.width
            crop = crop.resize((260, max(1, round(crop.height * ratio))), Image.Resampling.LANCZOS)
        return _encode_jpeg(crop, quality=82)

    def start_background(self, fps: float = 2.0) -> None:
        if self._bg_thread and self._bg_thread.is_alive():
            return
        self._stop_event.clear()
        interval = max(0.2, 1.0 / max(0.5, fps))

        def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    if not self.fake and detect_session_type() == "wayland":
                        from .portal import shared_session

                        # Never pop up an unsolicited Wayland Screen Sharing dialog from background polling;
                        # wait until an explicit user task opens the portal session first.
                        if not shared_session().is_connected():
                            self._stop_event.wait(interval)
                            continue
                    self.capture(force=not bool(self._ring), min_diff=0.015, clean=False)
                except Exception:
                    pass
                self._stop_event.wait(interval)

        self._bg_thread = threading.Thread(target=_loop, name="skydive-capture", daemon=True)
        self._bg_thread.start()

    def stop_background(self) -> None:
        self._stop_event.set()
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=1.5)
