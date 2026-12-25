"""Tests for memory, honest results, same-tab navigation and instant searches."""

from __future__ import annotations

import pytest

from skydive.brain.loop import _OPEN_THEN, BrainAgent, can_skip_screen, tree_is_useful
from skydive.brain.prompt import build_turn_context
from skydive.commands import NORM1000, Command, parse_all, parse_line
from skydive.config import Config
from skydive.instant import intent_to_command_line, match_instant
from skydive.memory import MemoryStore
from skydive.providers.fake import FakeProvider
from skydive.safety.gate import SafetyGate
from skydive.types import ElementTable, ExecResult, Frame, Mode, UIElement

YT = "https://www.youtube.com/results?search_query="


@pytest.mark.parametrize(
    ("text", "url", "browser", "same_tab"),
    [
        ("Open YouTube and search cricket videos.", YT + "cricket+videos", "", False),
        ("Search some Game of Thrones video on YouTube.", YT + "Game+of+Thrones+video", "", False),
        ("search youtube for lo-fi music in firefox", YT + "lo-fi+music", "firefox", False),
        ("Search cricket videos on YouTube in the same tab.", YT + "cricket+videos", "", True),
        ("search on google for c++ & rust", "https://www.google.com/search?q=c%2B%2B+%26+rust", "", False),
        ("open github.com in firefox in the same tab", "https://github.com", "firefox", True),
    ],
)
def test_instant_search_and_same_tab(text, url, browser, same_tab):
    i = match_instant(text)
    assert i is not None
    assert (i.text, i.browser, i.same_tab) == (url, browser, same_tab)
    cmd = parse_line(intent_to_command_line(i, pointer=(0, 0), frame_size=(1280, 720)), width=1280, height=720)
    assert isinstance(cmd, Command)
    assert cmd.args["text"] == url and bool(cmd.args.get("same_tab")) == same_tab


@pytest.mark.parametrize(
    "text",
    [
        "Open LinkedIn, then open YouTube, then search some funny video in YouTube.",
        "on YouTube search how to make a tennis ball and how to make a cricket bat and like open some cricket videos",
        "search cricket on youtube and play the first one",
        "open Firefox in the same tab",
        "Go to github.com in the same tab in chrome, then set the description to hello",
        "open youtube in chrome and play the first video",
        "Go to http://example.com/new in the same tab, then set the description to hello",
    ],
)
def test_multi_step_searches_reach_planner(text):
    assert match_instant(text) is None


def test_screen_is_skipped_only_for_open_only_tasks():
    assert can_skip_screen("Open LinkedIn, then open YouTube, then search some funny video in YouTube.")
    assert can_skip_screen("search sandpaper incident in the same tab")
    assert not can_skip_screen("open youtube and play the first video")
    assert not can_skip_screen("summarize this window")


def test_memory_persists_and_forgets(tmp_path):
    path = tmp_path / "memory.json"
    m = MemoryStore(path)
    assert "remember" in m.handle_request("Remember that my favourite browser is Firefox.")
    m.record("open youtube", "opened", ok=True, opened=['open "https://www.youtube.com"'])
    assert path.stat().st_mode & 0o777 == 0o600

    text = "\n".join(MemoryStore(path).context_lines())
    assert "favourite browser is Firefox" in text and "https://www.youtube.com" in text
    assert "favourite browser" in MemoryStore(path).handle_request("what do you remember?")

    assert "don't store" in m.handle_request("remember my password is hunter2")
    assert "hunter2" not in path.read_text()
    assert m.handle_request("forget it") is None
    assert m.handle_request("forget my favourite browser").startswith("Forgot 1")
    m.handle_request("forget everything")
    assert MemoryStore(path).context_lines() == []
    assert m.handle_request("open youtube") is None


def _agent(script: list[str]) -> BrainAgent:
    return BrainAgent(Config(provider="fake:demo", decider="local"), provider=FakeProvider(script=script), fake=True)


@pytest.mark.asyncio
async def test_done_is_not_believed_after_a_failed_action():
    agent = _agent(['type "x"\ndone "Searched!"\n'] + ['done "FAILED: no address bar"\n'] * 2)

    async def broken(cmd, **_kw):
        return ExecResult(False, error="boom")

    agent.executor.execute = broken
    res = await agent.run("write x somewhere", mode=Mode.DRIVE)
    assert not res.ok and res.turns == 3 and res.summary == "no address bar"
    assert "FAILED: no address bar" in "\n".join(agent.memory.context_lines())


@pytest.mark.asyncio
async def test_previous_request_reaches_next_one():
    agent = _agent(['done "ok"\n'])
    await agent.run("open github.com", mode=Mode.DRIVE)
    ctx = build_turn_context(
        task="t", turn=1, frame=Frame(b"", 10, 10), mode=Mode.DRIVE, memory=agent.memory.context_lines()
    )
    assert "open github.com" in ctx and "https://github.com" in ctx


def test_known_site_tasks_start_without_reading_screen():
    assert can_skip_screen("On GitHub create a new repository skydive Ubuntu")
    assert not can_skip_screen("star this repo on GitHub")
    assert can_skip_screen("create a new folder on my desktop")
    assert not can_skip_screen("delete the selected file")
    assert not can_skip_screen("Read the invoice that is open in the browser and save the total to a file")


def test_click_label_and_scroll_notches_survive_grid_scaling():
    click, scroll, pixels = parse_all(
        'click 500 500 "Create repository"\nscroll 500 500 0 8\nscroll 500 500 0 360\n',
        width=1280,
        height=720,
        space=NORM1000,
    )
    assert click.raw == 'click 640 360 left "Create repository"'
    assert scroll.args["dy"] == 8 * 45 and pixels.args["dy"] == 360


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "decision"),
    [
        ('click 5 5 "Create repository"', "confirm"),
        ('click 5 5 "Send"', "confirm"),
        ('click 5 5 "Delete this repository"', "confirm"),
        ("click 5 5", "confirm"),
        ('click 5 5 "Repository name"', "allow"),
        ('click 5 5 "Cancel"', "allow"),
        ('open "https://www.youtube.com/results?search_query=how+to+pay+a+bank"', "allow"),
        ('open "https://shop.example.com/checkout"', "confirm"),
    ],
)
async def test_web_clicks_are_judged_by_name(line, decision):
    cmd = parse_line(line, width=100, height=100)
    assert (await SafetyGate().evaluate(cmd, mode=Mode.DRIVE, needs_label=True)).decision == decision


def test_electron_tree_without_names_is_not_trusted():
    def table(*items):
        return ElementTable(elements={i: UIElement(id=i, role=r, title=t) for i, (r, t) in enumerate(items, 1)})

    antigravity = [("button", "Minimise"), ("button", "Restore"), ("button", "Close"), ("webarea", "IDE")]
    assert not tree_is_useful(table(*antigravity, *[("group", "")] * 12))
    assert tree_is_useful(table(("button", "Open"), ("button", "Save"), ("textfield", "Name"), ("button", "Help")))


def test_open_then_do_something_needs_the_screen():
    task = "open Antigravity and give a prompt to create a website"
    assert _OPEN_THEN.match(task).group(1) == "Antigravity"
    assert not can_skip_screen(task)


@pytest.mark.asyncio
async def test_done_needs_proof_after_typing_or_invisible_clicks():
    agent = _agent([])
    still, moved = object(), object()
    agent.capturer.thumbnail = lambda: still
    agent.capturer.changed = lambda a, b: a is not b
    assert await agent._unverified(["click", "type", "press"], moved)
    assert await agent._unverified(["click"], still)
    assert not await agent._unverified(["click"], moved)
    assert not await agent._unverified(["open"], still)


def test_silence_is_never_transcribed():
    from skydive.audio.stt import LocalFasterWhisperSTT

    stt = LocalFasterWhisperSTT("base")
    stt._get_model = lambda: pytest.fail("model must not run on silence")
    assert stt._transcribe_sync(b"\x00\x00" * 16000, 16000) == ""


def test_text_appeared_ignores_caret_and_animation():
    from PIL import Image, ImageDraw

    from skydive.ubuntu.capture import ScreenCapturer

    def screen(text="", caret=False, orb=0):
        img = Image.new("RGB", (800, 600), "black")
        d = ImageDraw.Draw(img)
        d.text((300, 500), text, fill="white")
        if caret:
            d.rectangle((300, 500, 301, 518), fill="white")
        if orb:
            d.ellipse((50, 50, 50 + orb, 50 + orb), fill="red")
        return img

    appeared = ScreenCapturer.text_appeared
    assert appeared(screen(), screen(), screen("Create an in"))
    assert not appeared(screen(), screen(), screen(caret=True))
    assert not appeared(screen(orb=40), screen(orb=50), screen(orb=60))
    assert appeared(screen(orb=40), screen(orb=50), screen("Create an in", orb=60))


@pytest.mark.asyncio
async def test_rest_of_turn_is_skipped_after_failure():
    agent = _agent(['type "hello"\npress return\ndone "sent"\n', 'done "FAILED: no field"\n'])
    ran = []

    async def execute(cmd, **_kw):
        ran.append(cmd.verb)
        return ExecResult(False, error="text did not appear")

    agent.executor.execute = execute
    res = await agent.run("write hello", mode=Mode.DRIVE)
    assert ran == ["type"] and not res.ok


def test_that_pdf_is_opened_without_the_model(tmp_path):
    import asyncio
    import time

    from skydive.brain.loop import BrainAgent
    from skydive.config import Config
    from skydive.memory import files_of
    from skydive.types import Mode

    pdf, other, old = tmp_path / "docs" / "Events Dec 23.pdf", tmp_path / "docs" / "b.pdf", tmp_path / "docs" / "c.png"
    pdf.parent.mkdir()
    for f in (pdf, other, old):
        f.write_text("x")
    steps = [f'run "make" -> {pdf} written', f'view "{other}" page 1 -> ok']
    assert files_of(steps, "Saved Events Dec 23.pdf in docs.", 0) == [str(pdf)]
    assert files_of(steps[1:], "Looked at it.", time.time() + 60) == [str(other)]
    assert files_of(["run \"ls\" -> /no/such/file.pdf"], "", 0) == []

    agent = BrainAgent(Config(provider="fake:demo", confirmations=False), fake=True)

    def ask(text):
        res = asyncio.run(agent.run(text, mode=Mode.DRIVE))
        return res.instant and res.steps_executed

    agent.memory.record("make a pdf", "ok", ok=True, files=[str(pdf)])
    agent.memory.record("play music", "ok", ok=True)
    assert f"file: {pdf}" in "\n".join(agent.memory.context_lines())
    got = ask("Now open that particular PDF in fullscreen")
    assert got and got[0].startswith(f'open "{pdf}"') and got[1].startswith("press f11 -> OK")
    assert agent.memory.last_file("file", "it") == str(pdf)  # opened just now
    agent.memory.record("make another", "ok", ok=True, files=[str(other)])
    assert agent.memory.last_file("pdf", "the") == "" and agent.memory.last_file("pdf", "that") == str(other)
    agent.memory.record("two at once", "ok", ok=True, files=[str(pdf), str(other)])
    assert agent.memory.last_file("pdf", "that") == ""  # which one?
    assert agent.memory.last_file("image", "that") == ""
