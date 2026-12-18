"""The tree shown to the model must belong to the window in front; apps Skydive starts get accessibility on."""

from __future__ import annotations

import pytest

import skydive.brain.loop as loop
import skydive.ubuntu.apps as apps
import skydive.ubuntu.shell as shell
from skydive.brain.loop import BrainAgent
from skydive.config import Config
from skydive.providers.fake import FakeProvider
from skydive.types import ElementTable, Mode, UIElement
from skydive.ubuntu.agent_desktop import AgentDesktopBridge

# OBS (Qt, started without accessibility) is in front; only the terminal behind it is on the accessibility bus
OBS_WIZARD = apps.RunningWindow(7, 349764, "Auto-Configuration Wizard", "obs obs", "obs", active=True)
TERMINAL_ROW = {"app_name": "gnome-terminal-server", "pid": 268887, "title": "◐ chat", "is_focused": False}


def _terminal_tree() -> ElementTable:
    names = ["Minimize", "Restore", "Close", "Find", "Menu", "New Tab"]
    els = {i: UIElement(id=i, role="button", title=n, app_name="gnome-terminal-server", pid=268887)
           for i, n in enumerate(names, 1)}  # fmt: skip
    return ElementTable(elements=els, app_name="gnome-terminal-server", pid=268887)


@pytest.fixture
def bridge(monkeypatch):
    b = AgentDesktopBridge()
    b.binary = "/usr/bin/agent-desktop"
    monkeypatch.setattr(b, "list_windows", lambda: [TERMINAL_ROW])
    calls = []
    monkeypatch.setattr(b, "_run_json", lambda args, **_kw: calls.append(args) or None)
    b.calls = calls
    return b


def test_window_missing_from_the_tree_is_not_replaced_by_another(bridge):
    assert bridge.pick_target_app(pid=OBS_WIZARD.pid) == ("", 0)
    assert bridge.pick_target_app() == ("", 0)  # nothing focused on the bus: no guess at some other window
    assert bridge.pick_target_app(pid=268887) == ("gnome-terminal-server", 268887)
    assert bridge.pick_target_app("firefox") == ("firefox", 0)


def test_snapshot_of_an_inaccessible_front_window_is_empty(bridge):
    table = bridge.snapshot(pid=OBS_WIZARD.pid)
    assert len(table) == 0 and not bridge.calls  # never asked agent-desktop for the terminal's tree


class _Recorder(FakeProvider):
    def __init__(self, script):
        super().__init__(script=script)
        self.seen: list[tuple[str, int]] = []

    async def stream(self, messages, *, images=(), max_tokens=700):
        self.seen.append((messages[-1].content, len(images)))
        async for chunk in super().stream(messages, images=images, max_tokens=max_tokens):
            yield chunk


@pytest.mark.asyncio
async def test_model_gets_a_screenshot_not_the_tree_of_a_window_behind(monkeypatch):
    provider = _Recorder(['done "ok"\n'])
    agent = BrainAgent(Config(provider="fake:demo", decider="local", tree_first=True), provider=provider, fake=True)
    agent.fake = False  # the observation code paths of a real desktop; executor and capturer stay fake

    class StaleBridge:
        """Returns the terminal's tree whatever it is asked for, as the old target picking did."""

        available = True

        def snapshot(self, **_kw):
            return _terminal_tree()

    agent.agent_desktop = StaleBridge()
    agent.atspi.snapshot = lambda **_kw: ElementTable()
    monkeypatch.setattr(loop, "work_window", lambda app="": OBS_WIZARD)
    monkeypatch.setattr(loop, "_work_app_name", lambda: "obs")
    monkeypatch.setattr(loop, "list_for_model", lambda **_kw: ["W1 obs: Auto-Configuration Wizard (front)"])
    monkeypatch.setattr(loop, "can_skip_screen", lambda _t: False)

    await agent.run("click optimise just for recording", mode=Mode.BACKGROUND)
    prompt, n_images = provider.seen[0]
    assert n_images == 1
    assert "gnome-terminal-server" not in prompt and '"New Tab"' not in prompt


def test_apps_are_started_with_accessibility_on(monkeypatch, tmp_path):
    monkeypatch.setenv("NO_AT_BRIDGE", "1")
    started = []
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)))
    apps.launch(["obs"])
    apps.launch(["/usr/bin/google-chrome", "https://example.com"], cwd=tmp_path)

    (obs_argv, obs_kw), (chrome_argv, chrome_kw) = started
    assert obs_argv == ["obs"]
    assert obs_kw["env"]["QT_ACCESSIBILITY"] == "1" and obs_kw["env"]["QT_LINUX_ACCESSIBILITY_ALWAYS_ON"] == "1"
    assert "NO_AT_BRIDGE" not in obs_kw["env"] and obs_kw["start_new_session"]
    assert chrome_argv == ["/usr/bin/google-chrome", "--force-renderer-accessibility", "https://example.com"]
    assert chrome_kw["cwd"] == tmp_path


def test_flag_is_only_for_chromium_and_added_once():
    assert apps.with_a11y_flags(["code", "."]) == ["code", "."]
    assert apps.with_a11y_flags(["chromium", "--force-renderer-accessibility"]) == [
        "chromium",
        "--force-renderer-accessibility",
    ]
    assert apps.with_a11y_flags([]) == []


def test_run_commands_get_accessibility_env_too(monkeypatch):
    monkeypatch.setenv("NO_AT_BRIDGE", "1")
    env = shell.launch_env({"PAGER": "cat"})
    assert env["QT_ACCESSIBILITY"] == "1" and env["PAGER"] == "cat" and "NO_AT_BRIDGE" not in env
