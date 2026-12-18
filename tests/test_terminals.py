"""Tests for switching to, opening and protecting terminal windows."""

from __future__ import annotations

import pytest

import skydive.ubuntu.apps as apps
import skydive.ubuntu.executor as executor
import skydive.ubuntu.windows as windows
from skydive.commands import parse_line
from skydive.safety.gate import SafetyGate
from skydive.types import Frame, Mode

TERM = apps.RunningWindow(1, 10, "◐ Fix login bug", "gnome-terminal-server Gnome-terminal", "Gnome-terminal")
TERM2 = apps.RunningWindow(2, 10, "user@pc: ~", "gnome-terminal-server Gnome-terminal", "Gnome-terminal")
FIREFOX = apps.RunningWindow(3, 11, "YouTube", "Navigator firefox", "firefox")


@pytest.fixture
def desktop(monkeypatch):
    """Fake windows; records focused windows and launched programs."""
    log = {"windows": [FIREFOX, TERM2, TERM], "focused": [], "launched": []}

    def focus(xid):
        log["focused"].append(xid)
        return True

    for mod in (apps, executor):
        monkeypatch.setattr(mod, "list_running_windows", lambda: list(log["windows"]))
    for mod in (apps, executor):
        monkeypatch.setattr(mod, "focus_window_x11", focus)
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **_kw: log["launched"].append(argv))
    monkeypatch.setattr(apps.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("DISPLAY", ":0")
    return log


@pytest.mark.parametrize(("target", "xid"), [("Terminal", 2), ("Fix login bug", 1), ("✳ Fix login", 1)])
def test_open_terminal_switches_to_an_open_one(desktop, target, xid):
    ok, msg = apps.open_target(target)
    assert ok and msg.startswith("switched to")
    assert desktop["focused"] == [xid] and not desktop["launched"]


def test_new_terminal_is_launched_only_on_request(desktop, monkeypatch, tmp_path):
    app = apps.DesktopApp("Terminal", "", "gnome-terminal", "org.gnome.Terminal", tmp_path)
    monkeypatch.setattr(apps, "resolve_desktop_app", lambda q, **_kw: app if q == "terminal" else None)
    assert apps.open_target("a new terminal") == (True, "launched 'Terminal'")
    assert desktop["launched"] == [["gnome-terminal"]]


def test_terminal_in_a_loosely_named_folder(desktop, monkeypatch, tmp_path):
    proj = tmp_path / "Projects" / "Skydive_Ubuntu"
    proj.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    cmd = parse_line('open "Terminal" in "skydive ubuntu"', width=100, height=100)
    ok, msg = apps.open_target(cmd.args["text"], browser=cmd.args["browser"])
    assert ok and msg == f"launched a terminal in {proj}"
    assert desktop["launched"] == [["gnome-terminal", "--window", f"--working-directory={proj}"]]
    assert not apps.open_target("Terminal", browser="no such folder")[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("appears", [True, False])
async def test_new_window_is_raised_instead_of_staying_behind(desktop, monkeypatch, appears):
    ex = executor.UbuntuExecutor(capturer=None, atspi=None)
    real = ex._bring_new_window_forward
    monkeypatch.setattr(ex, "_bring_new_window_forward", lambda known, place, **_kw: real(known, place, timeout_s=0.3))

    def launch(*_a, **_kw):
        if appears:
            desktop["windows"].append(apps.RunningWindow(9, 10, "Terminal", "gnome-terminal", "Gnome-terminal"))
        return True, "launched 'Terminal'"

    monkeypatch.setattr(executor, "open_target", launch)
    cmd = parse_line('open "new terminal"', width=100, height=100)
    res = await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=100, height=100))
    assert res.ok is appears
    assert desktop["focused"] == ([9] if appears else [])


def test_model_can_tell_terminals_apart(desktop):
    front, shell, claude = windows.list_for_model()
    assert front.endswith("firefox (front)")  # its title is not needed, so it is not sent
    assert shell.endswith('Gnome-terminal "~"')
    assert claude.endswith('Gnome-terminal "◐ Fix login bug" (probably Claude Code)')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "decision"),
    [("pkill -f gnome-terminal", "confirm"), ("killall gnome-terminal-server", "confirm"), ("pkill -f my_script.py", "allow")],
)
async def test_always_asks_before_killing_every_terminal(command, decision):
    cmd = parse_line(f'run "{command}"', width=100, height=100)
    assert (await SafetyGate(confirmations=False).evaluate(cmd, mode=Mode.DRIVE)).decision == decision
