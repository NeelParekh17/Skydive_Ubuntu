"""Waiting for the result of an action: not a moment too long, and never before it is there."""

from __future__ import annotations

import threading
import time

import pytest
from PIL import Image, ImageDraw

from skydive.brain.loop import _ASKS_TO_WAIT
from skydive.ubuntu.capture import ScreenCapturer, small_picture

PAGE = Image.new("RGB", (1280, 720), "white")
TABS = (0, 0, 1280, 44)


def drawn(*boxes: tuple[int, int, int, int], on: Image.Image = PAGE) -> Image.Image:
    img = on.copy()
    for box in boxes:
        ImageDraw.Draw(img).rectangle(box, fill="black")
    return img


BUTTON = drawn((100, 300, 200, 330))
NEXT_PAGE = drawn((100, 100, 700, 400))
LINE = drawn((100, 300, 400, 318))  # one new line of text


class Screen(ScreenCapturer):
    """Shows `scenes`: (from this second on, picture or function of the time)."""

    def __init__(self, *scenes):
        super().__init__()
        self.scenes, self.t0 = scenes, time.monotonic()

    def _capture_raw(self):
        t = time.monotonic() - self.t0
        img = [s for at, s in self.scenes if t >= at][-1]
        return (img(t) if callable(img) else img), 0, 0, 1280, 720


def result(screen: Screen, **kw) -> tuple[str, float]:
    t0 = time.monotonic()
    why = screen.wait_for_result(small_picture(PAGE), **{"give_up_s": 1.0, "max_s": 2.0, **kw})
    return why, time.monotonic() - t0


def test_leaves_soon_after_the_page_is_there():
    why, took = result(Screen((0, PAGE), (0.2, NEXT_PAGE)))
    assert why == "result" and 0.4 < took < 0.9


def test_a_pressed_button_is_not_the_result():
    why, took = result(Screen((0, BUTTON), (0.7, NEXT_PAGE)))
    assert why == "result" and took > 0.7


def test_gives_up_when_nothing_comes():
    why, took = result(Screen((0, BUTTON)))
    assert why == "no result" and 0.95 < took < 1.4


def spinning(page: Image.Image):
    return lambda t: drawn((10 + int(t * 20) % 5 * 8, 10, 18 + int(t * 20) % 5 * 8, 20), on=page)


def test_waits_while_the_tab_is_loading():
    why, took = result(Screen((0, spinning(BUTTON)), (1.4, NEXT_PAGE)), tabs=TABS)
    assert why == "result" and took > 1.4  # longer than give_up_s, as the circle still turned


def test_a_tab_that_never_finishes_ends_at_the_limit():
    why, took = result(Screen((0, spinning(BUTTON))), tabs=TABS)
    assert why == "time" and took < 2.4


def test_peeks_at_a_page_that_stands_still():
    why, took = result(Screen((0, BUTTON)), peek_s=0.3)
    assert why == "peek" and took < 0.6


def test_never_peeks_while_something_moves():
    assert result(Screen((0, spinning(BUTTON))), tabs=TABS, peek_s=0.3)[0] == "time"
    assert result(Screen((0, spinning(BUTTON))), peek_s=0.3)[0] != "peek"


@pytest.mark.parametrize("late", [NEXT_PAGE, LINE, spinning(PAGE)])
def test_watch_notices_what_comes_after_the_picture(late):
    screen = Screen((0, PAGE), (0.4, late))
    screen.capture()
    assert screen.watch(time.monotonic() + 0.9, tabs=TABS)


def test_watch_ends_quietly_if_nothing_comes():
    screen = Screen((0, PAGE))
    screen.capture()
    t0 = time.monotonic()
    assert not screen.watch(t0 + 0.5, tabs=TABS) and time.monotonic() - t0 < 0.9


def test_wait_ends_when_a_line_appears():
    t0 = time.monotonic()
    assert Screen((0, PAGE), (1.2, LINE)).wait_for_change(5.0) == "the screen changed"
    assert 1.7 < time.monotonic() - t0 < 3.0


def test_wait_sees_what_came_while_the_model_was_thinking():
    screen = Screen((0, PAGE), (0.2, LINE))
    screen.capture()
    time.sleep(0.3)
    assert screen.wait_for_change(3.0, since_frame=True) == "the screen changed"


def test_wait_sees_what_comes_in_its_first_moment():
    screen = Screen((0, PAGE), (0.2, LINE))
    screen.capture()
    assert screen.wait_for_change(3.0, since_frame=True) == "the screen changed"
    # After a click, that first change is only "Working", and the result is still to come
    screen = Screen((0, PAGE), (0.2, LINE), (2.0, NEXT_PAGE))
    t0 = time.monotonic()
    assert screen.wait_for_change(5.0) == "the screen changed" and time.monotonic() - t0 > 2.4


def test_peeks_at_the_result_at_once():
    why, took = result(Screen((0, spinning(BUTTON)), (0.6, NEXT_PAGE)), tabs=TABS, peek_s=0.3)
    assert why == "peek at the result" and took < 1.0


def test_wait_lasts_if_only_a_spinner_moves():
    t0 = time.monotonic()
    assert Screen((0, spinning(PAGE))).wait_for_change(2.0) == ""
    assert time.monotonic() - t0 >= 1.95


def test_wait_lasts_while_text_is_still_being_written():
    def growing(t: float) -> Image.Image:
        return drawn((100, 200, 100 + int(t * 200), 220))

    assert Screen((0, growing)).wait_for_change(2.0) == ""


def test_wait_ends_with_a_download_or_a_stop():
    assert Screen((0, PAGE)).wait_for_change(5.0, arrived=lambda: True) == "a download finished"
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    t0 = time.monotonic()
    Screen((0, PAGE)).wait_for_change(5.0, should_stop=stop.is_set)
    assert time.monotonic() - t0 < 1.5


@pytest.mark.parametrize(
    ("task", "exact"),
    [("open YouTube, wait 10 seconds and take a note", True), ("pause it after 2 minutes", True), ("export the design as PNG", False)],
)
def test_a_wait_the_user_asked_for_is_kept(task, exact):
    assert bool(_ASKS_TO_WAIT.search(task)) is exact


def test_a_second_wait_is_long_only_if_the_first_was_cut_short(monkeypatch):
    import asyncio

    from skydive.commands import parse_line
    from skydive.types import Frame, Mode
    from skydive.ubuntu.atspi import AtspiBridge
    from skydive.ubuntu.executor import UbuntuExecutor

    ex = UbuntuExecutor(capturer=ScreenCapturer(fake=True), atspi=AtspiBridge(fake=True), fake=True)
    ex.fake, ex.short_waits = False, True
    for why in ("the screen changed", ""):
        monkeypatch.setattr(ex, "_wait_for_change", lambda *_a, why=why, **_k: why, raising=False)
        asyncio.run(ex._execute(parse_line("wait 2000"), mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=10, height=10)))
        assert ex.wait_cut_short is bool(why)
