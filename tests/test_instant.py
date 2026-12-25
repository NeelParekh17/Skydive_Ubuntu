"""Tests for Ubuntu-native instant commands (Ctrl/Alt shortcuts, browser guards, repeat scroll)."""

from __future__ import annotations

import time

import pytest

from skydive.instant import intent_to_command_line, match_instant


def test_ubuntu_shortcuts_and_tabs():
    i_next = match_instant("next tab")
    assert i_next is not None and i_next.keys == ("control", "tab")

    i_prev = match_instant("previous tab")
    assert i_prev is not None and i_prev.keys == ("control", "shift", "tab")

    i_zoom = match_instant("zoom in")
    assert i_zoom is not None and i_zoom.keys == ("control", "equal")

    i_undo = match_instant("undo that")
    assert i_undo is not None and i_undo.keys == ("control", "z")


def test_browser_only_guard():
    # Outside browser: "reload" and "new tab" must go to the planner, not fire blindly
    assert match_instant("reload", app_name="gnome-terminal") is None
    assert match_instant("new tab", app_name="gedit") is None

    # Inside Firefox / Chrome: matches instantly with Linux Ctrl/Alt combos
    i_reload = match_instant("reload the page", app_name="Firefox")
    assert i_reload is not None and i_reload.keys == ("control", "r")

    i_back = match_instant("go back", app_name="Google Chrome")
    assert i_back is not None and i_back.keys == ("alt", "left")


def test_scroll_and_repeat():
    now = time.time()
    i_scroll = match_instant("scroll down 4")
    assert i_scroll is not None and i_scroll.dy == 480

    line = intent_to_command_line(i_scroll, pointer=(600, 400), frame_size=(1280, 720))
    assert line == "scroll 600 400 0 480"

    i_more = match_instant("a little more", last_scroll=(now - 3.0, 0, 480), now=now)
    assert i_more is not None and i_more.dy == 240

    # Expired after 15s
    assert match_instant("again", last_scroll=(now - 20.0, 0, 480), now=now) is None


def test_open_app_folder_and_domain():
    i_app = match_instant("please open Firefox")
    assert i_app is not None and i_app.kind == "open" and i_app.text == "Firefox"

    i_url = match_instant("open github.com.")
    assert i_url is not None and i_url.text == "https://github.com"

    i_yt = match_instant("open youtube in firefox")
    assert i_yt is not None and i_yt.kind == "open"
    assert i_yt.text == "https://www.youtube.com" and i_yt.browser.lower() == "firefox"
    assert (
        intent_to_command_line(i_yt, pointer=(0, 0), frame_size=(1280, 720))
        == 'open "https://www.youtube.com" in "firefox"'
    )

    # Complex multi-step requests must NOT match instant
    assert match_instant("open Firefox and search for Ubuntu LTS") is None
    assert match_instant("type a polite reply to Alice") is None


@pytest.mark.parametrize(
    "text",
    [
        "Hey open Firefox and in Firefox open YouTube.",  # real voice request that took 68s via the planner
        "Hey, open Firefox, and then go to YouTube.",
        "open firefox and open youtube",
        "Open Firefox and open YouTube in it.",
        "In Firefox, open YouTube.",
        "Okay, can you open YouTube in Firefox please?",
        "go to youtube.com in firefox",
    ],
)
def test_natural_browser_and_site_phrasings(text):
    intent = match_instant(text)
    assert intent is not None and intent.kind == "open"
    assert intent.text in ("https://www.youtube.com", "https://youtube.com")
    assert intent.browser.lower() == "firefox"


def test_question_mark_does_not_block_open():
    intent = match_instant("Can you open Firefox?")
    assert intent is not None and intent.text == "Firefox"


@pytest.mark.parametrize(
    "text",
    [
        "open Firefox and open YouTube and play some music",
        "open Firefox and in Chrome open YouTube",
        "open Firefox and go to my bank account",
        "open Files and open YouTube",
        "go to the next slide",
        "start recording and open YouTube",
    ],
)
def test_requests_needing_judgement_reach_the_planner(text):
    assert match_instant(text) is None


def test_bare_keys_and_dictated_symbols():
    assert match_instant("Backspace").keys == ("backspace",)
    assert match_instant("hit enter").keys == ("return",)
    assert match_instant("Now type slash exit").text == "/exit"
    assert match_instant("type slash exit over this Claude Chat") is None  # not literal text: for the planner
    assert match_instant("type hello in this box") is None
    assert match_instant("type hello world").text == "hello world"


@pytest.mark.parametrize("text", ["Open the chat of Utkarsh.", "open Somya's chat", "open the first video", "open the last mail"])
def test_things_inside_an_app_are_not_looked_up_as_apps(text):
    from skydive.brain.loop import can_skip_screen

    assert match_instant(text) is None
    assert not can_skip_screen(text)


@pytest.mark.parametrize("text", ["open Google Chat", "open Mail", "open Videos", 'open "Last Light"'])
def test_apps_and_folders_with_such_names_still_open(text):
    assert match_instant(text).kind == "open"


def test_full_screen_needs_no_model():
    for text in ("Put it in full screen", "make it fullscreen", "full screen", "go full screen", "Show the PDF in full screen."):
        i = match_instant(text, app_name="Document Viewer")
        assert i is not None and i.keys == ("f11",) and i.text == "full screen", text
    assert match_instant("exit full screen", app_name="Document Viewer").text == "leave full screen"
    assert match_instant("put the window in full screen", app_name="Firefox") is not None
    # "it" may be a video on the page, and in other apps F11 may do something else
    assert match_instant("put it in full screen", app_name="Firefox") is None
    assert match_instant("put it in full screen", app_name="LibreOffice Calc") is None
    assert match_instant("open the video in full screen", app_name="Document Viewer") is None


def test_programs_that_open_a_window_are_told_from_background_work():
    from skydive.brain.loop import _LAUNCHES

    for text in ("xdg-open a.pdf", "gedit a.txt &", "nohup vlc a.mp4"):
        assert _LAUNCHES.search(text), text
    for text in ("ls -la && pwd", "make 2>&1 | tail -3", "curl -s 'https://x.org/?a=1&b=2'", "cmd &> log"):
        assert not _LAUNCHES.search(text), text


def test_a_file_that_is_named_only_by_its_kind():
    from skydive.instant import LastFile, match_last_file

    pdf = LastFile("pdf", True, "that")
    for text in (
        "Now open that particular PDF in fullscreen",
        "open that PDF in full screen",
        "Okay, now open the last PDF in full screen.",
        "open the PDF you just created in full screen mode",
        "Can you show me this particular PDF file full screen?",
    ):
        assert match_last_file(text) == pdf, text
    assert match_last_file("open the picture") == LastFile("image", False, "the")
    assert match_last_file("put it in full screen") == LastFile("file", True, "it")
    for text in ("open the PDF about concerts", "open that PDF in Chrome", "open that PDF and print it", "put that file", "open the last page", "send that PDF to Neel"):
        assert match_last_file(text) is None, text
