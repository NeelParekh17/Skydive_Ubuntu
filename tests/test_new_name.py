"""TuxDive was called Skydive Ubuntu. Both names must work wherever a user, a script or a safety rule relies on one."""

import os

import pytest

from skydive.audio.handsfree import VoiceRouter, is_stop
from skydive.safety.gate import danger_reason
from skydive.ubuntu.apps import RunningWindow, is_skydive_window


@pytest.mark.parametrize("wake", ["Hey TuxDive", "Hey Tux Dive", "Hey, tux-dive", "Hey Tucks Dive", "OK Tuxdive", "Hey Skydive"])
def test_wake_phrase(wake):
    assert VoiceRouter().route(f"{wake}, open Firefox.") == ("command", "open Firefox.")
    assert is_stop(f"{wake}, stop")


@pytest.mark.parametrize("text", ["TuxDive is my project", "Hey, tax season is here", "Hey ducks, dinner time"])
def test_not_the_wake_phrase(text):
    assert VoiceRouter().route(text)[0] == "ignore"


@pytest.mark.parametrize("wm_class", ["skydive-ubuntu", "TuxDive", "tuxdive"])
def test_never_works_in_its_own_window(wm_class):
    assert is_skydive_window(RunningWindow(1, os.getpid() + 1, "x", wm_class, "x"))


@pytest.mark.parametrize("command", ["skydive", "tuxdive", "python3 -m skydive", "python3 -m skydive.cli"])
def test_starting_itself_without_checks_is_dangerous(command):
    assert "safety checks disabled" in (danger_reason(f"{command} run --text x --no-confirm") or "")
