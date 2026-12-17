"""Tests for command grammar, streaming LineParser, norm1000 scaling, and #N elements."""

from __future__ import annotations

from skydive.commands import (
    NORM1000,
    Command,
    LineParser,
    Rejected,
    model_coordinate_space,
    parse_all,
    parse_line,
)
from skydive.types import ElementTable, UIElement


def test_parse_basic_commands():
    cmds = parse_all(
        """
        click 400 300
        double(120, 80)
        rightclick 50 60
        scroll 500 400 0 240
        type "hello world"
        press ctrl+shift+t
        open "Firefox"
        wait 250
        done "all finished"
        """,
        width=1280,
        height=720,
    )
    assert all(isinstance(c, Command) for c in cmds)
    verbs = [c.verb for c in cmds if isinstance(c, Command)]
    assert verbs == ["click", "double", "click", "scroll", "type", "press", "open", "wait", "done"]
    assert cmds[2].args["button"] == "right"
    assert cmds[5].args["keys"] == ["control", "shift", "t"]


def test_streaming_incremental_parser_and_fences():
    p = LineParser(width=1000, height=500)
    out = []
    for chunk in ["```text\n", "mo", "ve 100 200\n", "- click 200 300\n", "```\n"]:
        out.extend(p.feed(chunk))
    out.extend(p.flush())
    assert len(out) == 2
    assert isinstance(out[0], Command) and out[0].verb == "move"
    assert isinstance(out[1], Command) and out[1].verb == "click"


def test_norm1000_coordinate_conversion():
    cmds = parse_all(
        'click 500 500\nbox 100 200 400 300 "Search"\n',
        width=1280,
        height=720,
        space=NORM1000,
    )
    assert len(cmds) == 2
    c0, c1 = cmds
    assert isinstance(c0, Command) and c0.args["x"] == 640 and c0.args["y"] == 360
    assert isinstance(c1, Command) and c1.args["x"] == 128 and c1.args["y"] == 144
    assert c1.args["w"] == 512 and c1.args["h"] == 216


def test_element_commands_and_disabled_rejection():
    table = ElementTable(
        elements={
            1: UIElement(id=1, role="entry", title="Search", enabled=True),
            2: UIElement(id=2, role="push button", title="Disabled Btn", enabled=False),
        }
    )
    ok = parse_line('type #1 "Ubuntu 24.04"', elements=table)
    assert isinstance(ok, Command) and ok.verb == "el_type" and ok.args["text"] == "Ubuntu 24.04"

    bad_disabled = parse_line("press #2", elements=table)
    assert isinstance(bad_disabled, Rejected) and "disabled" in bad_disabled.reason

    bad_missing = parse_line("press #99", elements=table)
    assert isinstance(bad_missing, Rejected)


def test_open_blocks_dangerous_uri_schemes():
    ok_http = parse_line('open "https://ubuntu.com"')
    assert isinstance(ok_http, Command) and ok_http.verb == "open"

    ok_mail = parse_line('open "mailto:hello@example.com?subject=Hi"')
    assert isinstance(ok_mail, Command)

    bad_file = parse_line('open "javascript:alert(1)"')
    assert isinstance(bad_file, Rejected)


def test_model_coordinate_space_detection():
    assert model_coordinate_space("gemini-2.5-flash") == NORM1000
    assert model_coordinate_space("qwen/qwen3-vl-72b") == NORM1000
    assert model_coordinate_space("claude-sonnet-4-5") == "pixels"
    assert model_coordinate_space("gpt-4o") == "pixels"
