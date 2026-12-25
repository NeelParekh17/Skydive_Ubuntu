"""On a long task the model must not forget what it has read, and its result is checked once before it ends."""

from __future__ import annotations

import asyncio
import io
import shutil

import pytest
from test_self_tool_retry import ScriptedProvider

from skydive.brain.loop import DETAILED_TURNS, FILE_WORK, LONG_CHECK_TURNS, BrainAgent
from skydive.brain.prompt import build_system_prompt, build_turn_context
from skydive.brain.recall import OLD_CHARS, RECENT_CHARS, recall_notes, recall_steps
from skydive.commands import NORM1000, Command, parse_all
from skydive.config import Config
from skydive.safety.gate import SafetyGate
from skydive.types import UIElement, ElementTable, Frame, Mode
from skydive.ubuntu.shell import MAX_OUTPUT_CHARS, run_shell


def run_script(turns: list[str], max_turns: int = 40, task: str = "Fill in the report"):
    provider = ScriptedProvider([{"chunks": [t]} for t in turns])
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False, max_turns=max_turns), fake=True)
    agent.provider = provider
    return asyncio.run(agent.run(task, mode=Mode.DRIVE)), provider


def step(turn: int, command: str, output: str) -> str:
    return f'Turn {turn}: run "{command}" -> OK: {output}'


def test_recent_results_stay_whole_and_old_ones_are_shortened():
    history = [step(t, f"cat file{t}", f"content {t} " + "x" * 5000 + f" end{t}") for t in range(1, 21)]
    lines = recall_steps(history)
    text = "\n".join(lines)
    assert history[-1] in lines and history[-5] in lines
    assert "content 1 " in text and "end1\n" not in text  # still known, but short
    assert all(f"cat file{t}" in text for t in range(1, 21))
    assert len(text) < RECENT_CHARS + OLD_CHARS + 500


def test_the_latest_turn_is_whole_however_long_it_is():
    history = [step(1, "ls", "a"), *(step(2, f"cat {n}", str(n) * MAX_OUTPUT_CHARS) for n in range(4))]
    assert recall_steps(history)[-4:] == history[1:]


def test_a_result_that_was_read_twice_is_shown_once():
    out = "line " * 200
    text = "\n".join(recall_steps([step(1, "cat a", out), step(2, "ls", "a"), step(3, "cat a", out)]))
    assert text.count(out) == 1 and "same result came again later" in text


def test_very_long_histories_say_what_is_missing():
    lines = recall_steps([step(t, "c" * 100, "y" * 900) for t in range(1, 400)])
    assert "earlier steps are not listed" in lines[0]


def test_short_histories_are_unchanged():
    history = [step(1, "ls", "a"), "The user said: hurry", step(2, "pwd", "/home")]
    assert recall_steps(history) == history
    assert recall_steps([]) == []


def test_all_notes_are_kept():
    notes = [f"(turn {n}) price {n}" for n in range(30)]
    assert recall_notes(notes + notes[:1]) == notes


def test_run_output_is_cut_late_and_says_how_much():
    ok, out = asyncio.run(run_shell("seq 1 2000"))
    assert ok and "cut" not in out  # about 9,000 characters
    ok, out = asyncio.run(run_shell("seq 1 20000"))
    assert ok and out.startswith("1\n") and out.endswith("20000") and "characters cut here" in out


def test_long_scripts_are_accepted():
    script = "python3 -c '" + "x = 1; " * 1500 + "'"
    (cmd,) = parse_all(f'run "{script}"\n', width=1000, height=1000)
    assert isinstance(cmd, Command) and cmd.args["text"] == script


def test_places_of_elements_are_in_the_coordinates_the_model_writes():
    frame = Frame(jpeg=b"", width=1280, height=720, screen_width=1920, screen_height=1080)
    table = ElementTable(elements={1: UIElement(id=1, role="button", title="Save All", x=1540, y=860, width=80, height=36)})
    args = dict(task="t", turn=1, frame=frame, mode=Mode.DRIVE, elements=table)
    assert "@(823,812)" in build_turn_context(**args, coord_space=NORM1000)
    assert "@(1053,585)" in build_turn_context(**args)


def test_the_note_is_asked_for_after_the_commands():
    """Asking for it first, or in the text of the turn, made the model think 4 s longer before its first command."""
    system = build_system_prompt(mode=Mode.DRIVE, coord_space=NORM1000)
    assert 'add a last line note "..."' in system
    turn = build_turn_context(task="t", turn=30, frame=Frame(jpeg=b"", width=1280, height=720), mode=Mode.DRIVE)
    assert "note" not in turn


TOLD, HELD = "check the result along the way", "check a task like this once"


def test_a_long_task_is_told_to_check_along_the_way_and_then_ends_at_once():
    work = [f'note "fact {n}"\npress f{n}\n' for n in range(1, LONG_CHECK_TURNS)]
    res, provider = run_script([*work, 'done "first"\n', 'done "second"\n'])
    assert res.ok and res.summary == "first" and provider.calls == LONG_CHECK_TURNS
    assert TOLD in provider.prompts[-1] and TOLD not in provider.prompts[2]
    assert "(turn 1) fact 1" in provider.prompts[-1]  # more than six notes back


def test_a_result_that_nobody_looked_at_is_still_held_once():
    work = ['run "echo made"\n', *(f"press f{n}\n" for n in range(2, LONG_CHECK_TURNS))]
    res, provider = run_script([*work, 'done "first"\n', 'done "second"\n'])
    assert res.summary == "second" and HELD in provider.prompts[-1]


def test_done_of_a_short_task_is_not_held_back():
    res, provider = run_script(["press f1\n", 'done "ready"\n'])
    assert res.ok and res.summary == "ready" and provider.calls == 2


def test_a_detailed_request_and_file_work_are_told_sooner():
    work = [f"press f{n}\n" for n in range(1, DETAILED_TURNS)]
    _, provider = run_script([*work, 'done "a"\n'], task="Put the right name in each field of it " * 8)
    assert provider.calls == DETAILED_TURNS and TOLD in provider.prompts[-1]
    _, provider = run_script([*work, 'done "a"\n'], task="Put the right name in each field of it " * 5)
    assert TOLD not in provider.prompts[-1]  # an everyday request, even with several parts
    work = [f'run "echo {n}"\n' for n in range(1, FILE_WORK + 1)]
    _, provider = run_script([*work, 'done "a"\n', 'done "b"\n'])
    assert provider.calls == FILE_WORK + 1 and TOLD in provider.prompts[-1]


def test_giving_up_and_answers_are_not_held_back():
    work = [f"press f{n}\n" for n in range(1, LONG_CHECK_TURNS)]
    res, _ = run_script([*work, 'answer "It is 5"\ndone "told"\n'])
    assert res.ok and res.summary == "told" and res.answer_text == "It is 5"


def test_view_shows_pictures_and_says_why_it_cannot(tmp_path):
    from PIL import Image

    from skydive.ubuntu.file_view import MAX_SIDE, view_file

    Image.new("RGBA", (4000, 1000), (0, 0, 0, 0)).save(tmp_path / "wide.png")
    f = view_file(str(tmp_path / "wide.png"))
    assert (f.width, f.height) == (MAX_SIDE, 400) and f.jpeg[:2] == b"\xff\xd8"
    (tmp_path / "a.txt").write_text("words")
    for name, why in (("a.txt", "not a picture"), ("none.png", "no such file")):
        with pytest.raises(ValueError, match=why):
            view_file(str(tmp_path / name))


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="needs poppler-utils")
def test_view_shows_a_page_of_a_pdf(tmp_path):
    from PIL import Image

    from skydive.ubuntu.file_view import view_file

    pages = [Image.new("RGB", (300, 400), c) for c in ("red", "blue")]
    pages[0].save(tmp_path / "two.pdf", save_all=True, append_images=pages[1:])
    f = view_file(str(tmp_path / "two.pdf"), 2)
    r, _, b = Image.open(io.BytesIO(f.jpeg)).getpixel((50, 50))
    assert b > 200 > 50 > r
    with pytest.raises(ValueError, match="page 9"):
        view_file(str(tmp_path / "two.pdf"), 9)


def test_view_is_gated_like_reading_a_file_with_run():
    (cmd,) = parse_all('view "~/my scan.pdf" page 3\n')
    assert (cmd.verb, cmd.args["text"], cmd.args["page"]) == ("view", "~/my scan.pdf", 3)
    decide = lambda on, mode: asyncio.run(SafetyGate(confirmations=on).evaluate(cmd, mode=mode)).decision  # noqa: E731
    assert decide(True, Mode.DRIVE) == "confirm" and decide(False, Mode.DRIVE) == "allow" and decide(False, Mode.GUIDE) == "deny"


def test_a_file_address_opens_as_its_path():
    (cmd,) = parse_all('open "file:///tmp/my%20page.html"\n')
    assert cmd.verb == "open" and cmd.args["text"] == "/tmp/my page.html"


def test_keys_after_a_press_wait_until_the_app_has_moved_the_keyboard():
    """Text Editor opens a new tab a moment after the press; text typed at once went into the file open before."""
    import time

    from skydive.ubuntu.executor import FOCUS_FOLLOWS_S
    from skydive.ubuntu.fields import Field

    ex = BrainAgent(Config(provider="fake:demo"), fake=True).executor

    def waited(pressed, moves_after=99.0):
        t0 = time.monotonic()
        ex.fields.field = lambda: Field(number=2 if time.monotonic() - t0 > moves_after else 1, lost=0)
        ex._pressed = pressed and (1, t0 - pressed)
        ex._let_focus_follow()
        assert ex._pressed is None
        return time.monotonic() - t0

    assert waited(None) < 0.02  # nothing was pressed
    assert waited(5.0) < 0.02  # the model has thought in between
    assert 0.1 <= waited(0.001, moves_after=0.1) < 0.3
    assert FOCUS_FOLLOWS_S - 0.05 <= waited(0.001) < FOCUS_FOLLOWS_S + 0.2  # the keyboard stays where it is
