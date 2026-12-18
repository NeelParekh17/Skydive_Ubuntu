"""Finding, switching to and closing the right window or folder, based on real voice requests that went wrong."""

from __future__ import annotations

import pytest

import skydive.ubuntu.apps as apps
import skydive.ubuntu.executor as executor
import skydive.ubuntu.windows as windows
from skydive.brain.loop import BrainAgent
from skydive.brain.prompt import build_turn_context
from skydive.commands import Command, Rejected, parse_line
from skydive.config import Config
from skydive.instant import match_instant
from skydive.memory import MemoryStore
from skydive.safety.gate import SafetyGate
from skydive.types import ElementTable, Frame, Mode
from skydive.ubuntu.github import UploadError, find_folder
from skydive.ubuntu.shell import fix_command_case

TERM = "gnome-terminal-server Gnome-terminal"
HOST = "user@ubuntu-laptop: "
W = apps.RunningWindow
REA = W(11, 1, HOST + "~/Desktop/Personal_Projects/REA", TERM, "Gnome-terminal")
PROJECTS = W(12, 1, HOST + "~/Desktop/Personal_Projects", TERM, "Gnome-terminal")
CLAUDE = W(13, 1, "✳ Local GPU for short TTS messages", TERM, "Gnome-terminal")
IDE = W(14, 2, "Personal_Projects - Antigravity IDE", "antigravity-ide Antigravity IDE", "Antigravity IDE")
FIREFOX = W(15, 3, "Instagram — Mozilla Firefox", "Navigator firefox_firefox", "firefox_firefox")
FILES = W(16, 4, "Voice", "org.gnome.Nautilus org.gnome.Nautilus", "org.gnome.Nautilus")
ICONS = W(17, 5, "Desktop Icons 1", "gjs Gjs", "Gjs")


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    home = tmp_path / "home"
    for name in ("REA", "Skydive_Ubuntu"):
        (home / "Desktop/Personal_Projects" / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    log = {"windows": [REA, PROJECTS, CLAUDE, IDE, FIREFOX, FILES, ICONS], "focused": [], "launched": [], "home": home}
    log["stubborn"] = set()

    def focus(xid):
        log["focused"].append(xid)
        return True

    def ask_to_close(xid):
        if xid not in log["stubborn"]:
            log["windows"] = [w for w in log["windows"] if w.xid != xid]

    for mod in (apps, executor):
        monkeypatch.setattr(mod, "list_running_windows", lambda: list(log["windows"]))
        monkeypatch.setattr(mod, "focus_window_x11", focus)
    monkeypatch.setattr(windows, "_ask_to_close", ask_to_close)
    monkeypatch.setattr(apps, "scan_desktop_apps", lambda: [
        apps.DesktopApp("Antigravity IDE", "", "antigravity-ide", "antigravity-ide", tmp_path),
        apps.DesktopApp("Terminal", "", "gnome-terminal", "org.gnome.Terminal", tmp_path),
    ])
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **_kw: log["launched"].append(argv))
    monkeypatch.setattr(apps.shutil, "which", lambda n: f"/usr/bin/{n}" if n in {"gnome-terminal", "xdotool"} else None)
    return log


def test_long_computer_name_does_not_hide_the_folder(desktop):
    lines = windows.list_for_model()
    assert any(line.endswith('"~/Desktop/Personal_Projects/REA" (front)') for line in lines)
    assert any(line.endswith('"~/Desktop/Personal_Projects"') for line in lines)
    assert len({line.split()[0] for line in lines}) == len(lines) == 6  # unique ids, no desktop icons
    long = windows.short_title("a" * 10 + " " + "folder/" * 30 + "END")
    assert len(long) == windows.MAX_TITLE and long.endswith("END")
    assert "932e" not in windows.short_title("sk 932e883fb58760876aa1b2c3d4e5f60718293a4b5")


def test_ids_stay_the_same_when_windows_move(desktop):
    before = {w.xid: windows.window_id(w) for w in windows.user_windows()}
    desktop["windows"].reverse()
    assert {w.xid: windows.window_id(w) for w in windows.user_windows()} == before


@pytest.mark.parametrize(
    ("spoken", "win"),
    [
        ("Claude Terminal", CLAUDE),
        ("the claude code terminal", CLAUDE),
        ("desktop personal projects REA terminal", REA),
        ("REA terminal", REA),
        ("desktop personal projects terminal", PROJECTS),
        ("personal project terminal", PROJECTS),
        ("Antigravity", IDE),
        ("Firefox", FIREFOX),
        ("Files", FILES),
    ],
)
def test_open_switches_to_the_window_that_was_meant(desktop, spoken, win):
    ok, msg = apps.open_target(spoken)
    assert ok and msg.startswith("switched to") and desktop["focused"] == [win.xid]
    assert windows.find_one(spoken) == win


@pytest.mark.parametrize(
    ("spoken", "folder"),
    [
        ("personal projects", "Desktop/Personal_Projects"),  # not Antigravity, whose title contains it
        ("desktop slash personal project slash REA", "Desktop/Personal_Projects/REA"),
        ("desktop personal projects REA", "Desktop/Personal_Projects/REA"),
        ("the skydive ubuntu folder", "Desktop/Personal_Projects/Skydive_Ubuntu"),
        ("~/desktop/personal project", "Desktop/Personal_Projects"),
    ],
)
def test_open_finds_folders_however_they_are_said(desktop, spoken, folder):
    path = desktop["home"] / folder
    assert apps.open_target(spoken) == (True, f"opened folder {path}")
    assert desktop["launched"] == [["xdg-open", str(path)]] and not desktop["focused"]


def test_folder_search_never_guesses(desktop):
    (desktop["home"] / "Desktop/Other/REA").mkdir(parents=True)
    with pytest.raises(UploadError, match="several folders"):
        find_folder("REA")
    assert find_folder("personal projects REA").parent.name == "Personal_Projects"
    with pytest.raises(UploadError, match="no folder"):
        find_folder("downloads REA")


def test_terminal_that_is_not_open_yet_is_opened_in_its_folder(desktop):
    desktop["windows"] = [PROJECTS, CLAUDE]
    ok, msg = apps.open_target("desktop personal projects REA terminal")
    assert ok and msg.startswith("launched a terminal in") and msg.endswith("/REA")


def test_unknown_name_fails(desktop):
    ok, msg = apps.open_target("quarterly numbers")
    assert not ok and "could not find" in msg and not desktop["launched"]


async def run_close(line):
    ex = executor.UbuntuExecutor(capturer=None, atspi=None)
    cmd = parse_line(line, width=100, height=100)
    return ex, await ex.execute(cmd, mode=Mode.DRIVE, frame=Frame(jpeg=b"", width=100, height=100))


@pytest.mark.asyncio
async def test_close_hits_only_the_named_window(desktop):
    _, res = await run_close(f"close {windows.window_id(PROJECTS)}")
    assert res.ok and "closed" in res.summary
    assert PROJECTS not in desktop["windows"] and len(desktop["windows"]) == 6


@pytest.mark.asyncio
async def test_close_refuses_to_guess(desktop):
    _, res = await run_close('close "Terminal"')
    assert not res.ok and "several windows match" in res.error and len(desktop["windows"]) == 7
    _, res = await run_close('close "Photoshop"')
    assert not res.ok and "no open window" in res.error and len(desktop["windows"]) == 7


@pytest.mark.asyncio
async def test_window_that_stays_open_is_not_reported_as_closed(desktop, monkeypatch):
    desktop["stubborn"].add(IDE.xid)
    monkeypatch.setattr(executor, "close_window", lambda w: windows.close_window(w, timeout_s=0.2))
    _, res = await run_close('close "Antigravity"')
    assert not res.ok and "still open" in res.error and desktop["focused"] == [IDE.xid]


@pytest.mark.asyncio
async def test_alt_f4_is_checked_and_nothing_lands_in_the_next_window(desktop):
    front = W(21, 1, HOST + "~/x", TERM, "Gnome-terminal", active=True)
    desktop["windows"].insert(0, front)
    ex, res = await run_close("press alt+f4")
    assert res.ok and front not in desktop["windows"] and len(desktop["windows"]) == 7
    assert not ex.focus_work_window()  # the next key press of this plan is refused


def test_close_grammar():
    assert parse_line("close W3").args == {"text": "W3"}
    assert parse_line('close "REA terminal"').args == {"text": "REA terminal"}
    assert isinstance(parse_line("close it now"), Rejected) and isinstance(parse_line("close"), Rejected)
    assert parse_line("Close the window first.") is None


@pytest.mark.asyncio
async def test_close_asks_and_guide_mode_refuses():
    cmd = parse_line("close W1")
    assert (await SafetyGate(confirmations=True).evaluate(cmd, mode=Mode.DRIVE)).decision == "confirm"
    assert (await SafetyGate(confirmations=False).evaluate(cmd, mode=Mode.GUIDE)).decision == "deny"


class Model:
    """Replies with fixed lines and keeps what it was asked."""

    name = "test"
    coordinate_space = "pixels"

    def __init__(self, reply):
        from skydive.providers.fake import FakeProvider

        self.reply, self.asked, self.timing = reply, [], FakeProvider().timing

    async def stream(self, messages, **_kw):
        self.asked.append(messages[-1].content)
        yield self.reply


@pytest.mark.asyncio
async def test_failed_shortcut_goes_to_the_model(desktop):
    model = Model('done "Which numbers do you mean?"\n')
    agent = BrainAgent(Config(confirmations=False), provider=model, fake=True, memory=MemoryStore(None))
    res = await agent.run("open quarterly numbers", mode=Mode.DRIVE)
    assert res.ok and not res.instant and res.summary == "Which numbers do you mean?"
    assert "could not find" in model.asked[0]
    res = await agent.run("open Firefox", mode=Mode.DRIVE)  # one that works still needs no model
    assert res.ok and res.instant and len(model.asked) == 1


@pytest.mark.asyncio
async def test_question_about_closing_names_the_window(desktop):
    agent = BrainAgent(Config(confirmations=True), provider=Model(""), memory=MemoryStore(None))
    asked = []

    async def confirm(cmd, _verdict):
        asked.append(cmd.describe())
        return False

    from skydive.brain.loop import RunCallbacks
    from skydive.telemetry import Telemetry
    from skydive.types import TaskItem

    cmd = parse_line(f"close {windows.window_id(REA)}")
    ok, msg, _ = await agent._run_single_command(
        cmd, mode=Mode.DRIVE, task_text="close it", task_item=TaskItem(id=1, text="close it", mode=Mode.DRIVE),
        frame=Frame(jpeg=b"", width=100, height=100), elements=ElementTable(), cb=RunCallbacks(on_confirm=confirm),
        telemetry=Telemetry(), turn=1,
    )  # fmt: skip
    assert not ok and msg.startswith("CANCELLED") and REA in desktop["windows"]
    assert asked == ['close "~/Desktop/Personal_Projects/REA"']


def test_prompt_lists_windows(desktop):
    ctx = build_turn_context(
        task="x", turn=1, frame=Frame(jpeg=b"", width=10, height=10), mode=Mode.DRIVE, windows=windows.list_for_model()
    )
    assert f'{windows.window_id(PROJECTS)} Gnome-terminal "~/Desktop/Personal_Projects"\n' in ctx


def test_dictated_commands_get_linux_spelling(tmp_path, monkeypatch):
    for name in ("claude", "git", "Both", "both"):
        (tmp_path / name).touch(mode=0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert fix_command_case("Claude") == "claude"
    assert fix_command_case("Git status") == "git status"
    assert fix_command_case("Both") == "Both"
    assert fix_command_case("Hello there") == "Hello there"


def test_folder_word_survives_the_shortcut():
    intent = match_instant("open the skydive ubuntu folder")
    assert intent is not None and intent.text == "skydive ubuntu folder"
    assert isinstance(parse_line('open "skydive ubuntu folder"'), Command)
