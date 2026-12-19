"""A window opened by a click must not stay behind the others (GNOME only says that it "is ready")."""

from __future__ import annotations

import threading
import time

import pytest

import skydive.ubuntu.executor as executor
from skydive.commands import parse_line
from skydive.types import ExecResult, Frame, Mode
from skydive.ubuntu.apps import RunningWindow

FILES = RunningWindow(1, 10, "Skydive_Ubuntu", "org.gnome.Nautilus", "Files")
PICKER = RunningWindow(2, 20, "Google Chrome", "google-chrome", "Google Chrome", active=True)
CHROME = RunningWindow(3, 20, "New Tab - Google Chrome", "google-chrome", "Google Chrome")


def front(win: RunningWindow) -> RunningWindow:
    return RunningWindow(win.xid, win.pid, win.title, win.wm_class, win.app_name, active=True)


@pytest.fixture
def desk(monkeypatch):
    log = {"windows": [PICKER, FILES], "focused": []}

    def focus(xid):
        log["focused"].append(xid)
        return True

    monkeypatch.setattr(executor, "list_running_windows", lambda: list(log["windows"]))
    monkeypatch.setattr(executor, "focus_window_x11", focus)
    monkeypatch.setattr(executor, "has_desktop", lambda: True)
    ex = executor.UbuntuExecutor(capturer=None, atspi=None)

    async def done(*_a, **_kw):
        return ExecResult(True)

    monkeypatch.setattr(ex, "_execute", done)
    log["ex"] = ex
    return log


async def click(ex, mode=Mode.DRIVE):
    await ex.execute(parse_line("click 5 5", width=100, height=100), mode=mode, frame=Frame(jpeg=b"", width=100, height=100))


@pytest.mark.asyncio
async def test_window_that_replaces_the_clicked_one_is_raised(desk):
    """Chrome's profile picker closes first; its browser window comes a moment later, behind Files."""
    await click(desk["ex"])
    desk["windows"] = [front(FILES)]
    threading.Timer(0.3, lambda: desk.update(windows=[front(FILES), CHROME])).start()
    assert desk["ex"].raise_opened_window()
    assert desk["focused"] == [3]


@pytest.mark.asyncio
async def test_late_window_is_raised_before_the_next_action(desk):
    await click(desk["ex"])
    assert not desk["ex"].raise_opened_window()
    desk["windows"] = [PICKER, CHROME, FILES]
    await click(desk["ex"])
    assert desk["focused"] == [3]


@pytest.mark.asyncio
async def test_nothing_is_raised_or_waited_for_without_need(desk):
    ex = desk["ex"]
    start = time.monotonic()
    await click(ex, Mode.BACKGROUND)
    desk["windows"] = [PICKER, CHROME, FILES]
    assert not ex.raise_opened_window()  # background mode never changes the focus
    desk["windows"] = [PICKER, FILES]
    await click(ex)
    desk["windows"] = [front(CHROME), FILES]
    assert not ex.raise_opened_window()  # already in front
    await click(ex)
    ex.forget_windows()
    desk["windows"] = [front(FILES), PICKER]
    assert not ex.raise_opened_window()  # a new request
    assert desk["focused"] == [] and time.monotonic() - start < 0.5


@pytest.mark.asyncio
async def test_waits_only_once_when_no_window_follows(desk):
    await click(desk["ex"])
    desk["windows"] = [front(FILES)]
    assert not desk["ex"].raise_opened_window(timeout_s=0.2)
    start = time.monotonic()
    assert not desk["ex"].raise_opened_window()
    assert time.monotonic() - start < 0.1 and desk["focused"] == []
