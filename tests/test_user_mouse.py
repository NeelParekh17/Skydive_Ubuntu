"""Sharing the mouse with the user, and commands that open apps."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

import skydive.ubuntu.apps as apps
import skydive.ubuntu.executor as executor
from skydive.commands import parse_line
from skydive.safety.killswitch import KillSwitch
from skydive.safety.user_mouse import UserMouse
from skydive.types import Frame, Mode
from skydive.ubuntu.github import UploadError, find_folder
from skydive.ubuntu.hotkeys import GlobalInputMonitor
from skydive.ubuntu.shell import run_shell

FRAME = Frame(jpeg=b"", width=100, height=100)


@pytest.fixture
def ex(monkeypatch):
    """Drive-mode executor that records key presses instead of sending them."""
    monkeypatch.setattr(UserMouse, "IDLE_S", 0.3)
    e = executor.UbuntuExecutor(capturer=None, atspi=None)
    e.sent = []
    monkeypatch.setattr(e, "focus_work_window", lambda: True)
    monkeypatch.setattr(e, "_press_combo_drive", lambda keys: (e.sent.append(time.monotonic()) or True, "pressed"))
    return e


def press(e):
    return e.execute(parse_line("press return"), mode=Mode.DRIVE, frame=FRAME)


@pytest.mark.asyncio
async def test_waits_until_the_mouse_is_still_then_continues(ex):
    states = []
    ex.on_wait_for_mouse = states.append

    def wiggle():
        for _ in range(5):
            ex.user_mouse.used()
            time.sleep(0.1)

    ex.user_mouse.used()
    threading.Thread(target=wiggle).start()
    t0 = time.monotonic()
    res = await press(ex)
    assert res.ok and len(ex.sent) == 1
    assert ex.sent[0] - t0 >= 0.6  # last movement at 0.4 s + 0.3 s still
    assert states == [True, False] and ex.waited_for_mouse_s > 0.5
    t0 = time.monotonic()
    assert (await press(ex)).ok and time.monotonic() - t0 < 0.1


@pytest.mark.asyncio
async def test_looks_again_after_the_user_clicked(ex):
    ex.user_mouse.used(clicked=True)
    ex.user_mouse.used()
    res = await press(ex)
    assert not res.ok and "look at it again" in res.error and not ex.sent
    assert (await press(ex)).ok  # reported once, then the retry goes through


@pytest.mark.asyncio
async def test_stop_works_while_waiting(ex):
    stop = threading.Event()
    ex.should_stop = stop.is_set
    ex.user_mouse.used()
    task = asyncio.create_task(press(ex))
    await asyncio.sleep(0.05)
    stop.set()
    res = await task
    assert not res.ok and res.error == "stopped" and not ex.sent


def test_monitor_ignores_bumps_and_our_own_mouse_moves(monkeypatch):
    clock, own, seen = [100.0], [0.0], []
    monkeypatch.setattr("skydive.ubuntu.hotkeys.time.monotonic", lambda: clock[0])
    m = GlobalInputMonitor(
        killswitch=KillSwitch(), on_user_mouse=seen.append, synthetic_pointer_ts_getter=lambda: own[0]
    )
    m.watch_takeover = True

    def at(t, x, clicked=False):
        clock[0] = t
        m._mouse_event((x, 50), clicked=clicked)

    at(100, 500)
    at(100.1, 503)
    assert seen == []  # bump
    for i in range(1, 9):
        at(100.1 + i / 10, 503 + 3 * i)  # slow but real movement
    assert seen and set(seen) == {False}
    before = len(seen)
    at(101, 505)  # back to the start is movement too
    assert len(seen) == before + 1
    at(101.1, 528)
    seen.clear()
    at(105, 528)  # tiny bump after a rest, far from where the earlier movement began
    assert seen == []
    own[0] = 110.0
    at(110.05, 900)  # Skydive moved it
    at(110.1, 900, clicked=True)
    assert seen == []
    at(111, 900, clicked=True)
    assert seen == [True]
    m.watch_takeover = False
    at(115, 100)
    assert seen == [True]


@pytest.mark.asyncio
async def test_run_does_not_wait_for_an_app_to_be_closed(tmp_path):
    pid_file = tmp_path / "pid"
    t0 = time.monotonic()
    ok, msg = await run_shell(
        f"echo $$ > {pid_file}; exec sleep 5", opened_window=lambda _pid: 'W1 App "x"' if pid_file.exists() else ""
    )
    assert ok and msg.startswith('opened W1 App "x"') and time.monotonic() - t0 < 2
    import os
    import signal

    pid = int(pid_file.read_text())
    os.kill(pid, 0)  # still running
    os.kill(pid, signal.SIGKILL)


def test_open_app_on_a_folder(monkeypatch, tmp_path):
    proj = tmp_path / "Projects" / "Skydive_Ubuntu"
    proj.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    app = apps.DesktopApp("Antigravity", "", "env X=0 /opt/antigravity", "antigravity", tmp_path)
    monkeypatch.setattr(apps, "scan_desktop_apps", lambda: [app])
    launched = []
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **_kw: launched.append(argv))
    cmd = parse_line('open "Antigravity" in "Skydive folder"')
    ok, msg = apps.open_target(cmd.args["text"], browser=cmd.args["browser"])
    assert ok and msg == f"launched 'Antigravity' in {proj}"
    assert launched == [["env", "X=0", "/opt/antigravity", str(proj)]]
    assert not apps.open_target("Antigravity", browser="nowhere")[0]
    assert not apps.open_target("Photoshop", browser=str(proj))[0]


def test_first_word_of_a_folder_is_enough_only_when_asked_and_unique(monkeypatch, tmp_path):
    (tmp_path / "Skydive_Ubuntu").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    assert find_folder("skydive", prefix=True).name == "Skydive_Ubuntu"
    with pytest.raises(UploadError):
        find_folder("skydive")  # uploads need the full name
    (tmp_path / "Skydive Notes").mkdir()
    with pytest.raises(UploadError, match="several"):
        find_folder("skydive", prefix=True)
