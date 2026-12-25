"""Tests for background shell commands and GitHub folder uploads (real git, local bare remote)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from skydive.brain.loop import BrainAgent, RunCallbacks
from skydive.commands import Command, parse_line
from skydive.config import Config
from skydive.memory import MemoryStore
from skydive.providers.fake import FakeProvider
from skydive.safety.gate import SafetyGate
from skydive.types import Frame, Mode
from skydive.ubuntu import github
from skydive.ubuntu.shell import is_read_only, run_shell


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    proj = home / "Desktop" / "Personal_Projects" / "Skydive_Ubuntu"
    (proj / "src").mkdir(parents=True)
    (proj / "README.md").write_text("hi")
    (proj / "src" / "a.py").write_text("print(1)")
    (proj / ".venv").mkdir()
    (proj / ".venv" / "big").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "t")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    git("init", "-q", "--bare", "-b", "main", str(tmp_path / "remote.git"), cwd=tmp_path)
    repo = github.Repo("me/skydive-ubuntu", str(tmp_path / "remote.git"), private=False)
    monkeypatch.setattr(github, "find_repo", lambda name: repo)
    return home


def remote_files(home):
    return git("ls-tree", "-r", "--name-only", "main", cwd=home.parent / "remote.git").splitlines()


@pytest.mark.parametrize("name", ["~/Desktop/Personal_Projects/Skydive_Ubuntu", "~/desktop/personal projects/skydive.ubuntu", "skydive ubuntu"])
def test_folder_names_may_be_dictated_loosely(home, name):
    assert github.resolve_folder(name).name == "Skydive_Ubuntu"


@pytest.mark.parametrize("name", ["~", "~/Desktop", "/", "~/nope"])
def test_refuses_whole_home_and_unknown_folders(home, name):
    with pytest.raises(github.UploadError):
        github.resolve_folder(name)


def test_upload_new_folder_then_changes(home):
    plan = github.plan_upload("skydive ubuntu", "skydive-ubuntu")
    assert plan.files == 2 and "PUBLIC" in plan.describe()
    assert not (plan.folder / ".git").exists()  # planning changes nothing
    assert "verified" in github.execute_upload(plan)
    assert remote_files(home) == ["README.md", "src/a.py"]

    (plan.folder / "new.txt").write_text("more")
    github.execute_upload(github.plan_upload("skydive ubuntu", "skydive-ubuntu"))
    assert "new.txt" in remote_files(home)
    github.execute_upload(github.plan_upload("skydive ubuntu", "skydive-ubuntu"))  # nothing new: still fine


def test_upload_resumes_after_commit_without_push(home):
    proj = home / "Desktop/Personal_Projects/Skydive_Ubuntu"
    (proj / ".gitignore").write_text(".venv/\n")
    git("init", "-q", "-b", "master", cwd=proj)
    git("add", ".", cwd=proj)
    git("commit", "-qm", "Initial commit", cwd=proj)
    plan = github.plan_upload("skydive ubuntu", "x")
    plan.repo.default_branch = "main"
    github.execute_upload(plan)
    assert "README.md" in remote_files(home)


def test_upload_never_overwrites_other_content(home, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "theirs.txt").write_text("keep me")
    git("init", "-q", "-b", "main", cwd=other)
    git("add", ".", cwd=other)
    git("commit", "-qm", "theirs", cwd=other)
    git("push", "-q", str(home.parent / "remote.git"), "main", cwd=other)
    with pytest.raises(github.UploadError, match="already has different content"):
        github.execute_upload(github.plan_upload("skydive ubuntu", "x"))
    assert remote_files(home) == ["theirs.txt"]


def test_upload_warns_about_secrets(home):
    proj = home / "Desktop/Personal_Projects/Skydive_Ubuntu"
    (proj / "api_keys.txt").write_text("x")
    (proj / "conf.py").write_text("T='ghp_" + "a" * 36 + "'")
    (proj / ".env.example").write_text("KEY=")
    plan = github.plan_upload("skydive ubuntu", "x")
    assert plan.suspicious == ["api_keys.txt", "conf.py"] and "WARNING" in plan.describe()


@pytest.mark.parametrize(
    ("command", "ok"),
    [
        ("ls -la ~/Desktop", True),
        ("cd ~/x && git status", True),
        ("cat ~/Desktop/api_keys.txt", False),
        ("ls; rm x", False),
        ("ls $(touch x)", False),
        ("ls > x", False),
        ("ls & touch x", False),
        ("git branch -D main", False),
        ("git remote add origin x", False),
        ("git push", False),
        ("git log --output=x", False),
    ],
)
def test_only_harmless_commands_skip_the_question(command, ok):
    assert is_read_only(command) is ok


@pytest.mark.asyncio
@pytest.mark.parametrize(("confirmations", "risky"), [(True, "confirm"), (False, "allow")])
async def test_gate_for_run_upload_and_terminals(confirmations, risky):
    gate = SafetyGate(confirmations=confirmations)

    async def decide(line, **kw):
        cmd = parse_line(line, width=100, height=100)
        assert isinstance(cmd, Command), cmd
        return (await gate.evaluate(cmd, mode=kw.pop("mode", Mode.DRIVE), **kw)).decision

    assert await decide('run "ls -la ~/Desktop"') == "allow"
    assert await decide('run "git commit -m \\"x\\""') == risky
    assert await decide('run "sudo apt-get install -y x"') == "confirm"  # asks even with confirmations off
    assert await decide('run "rm -rf ~/x"') == "confirm"
    assert await decide('type "sudo ls"', in_terminal=True) == "confirm"
    assert await decide('run "sudo ls"', mode=Mode.GUIDE) == "deny"
    assert await decide('upload "~/a" to "b"') == risky
    assert await decide('upload "~/a" to "b"', mode=Mode.GUIDE) == "deny"
    assert await decide('type "ls"', in_terminal=True) == risky
    assert await decide("press return", in_terminal=True) == risky


def test_asks_by_default_and_other_programs_are_always_checked():
    from skydive.server.ws import BrainWebSocketServer

    cfg_default = Config(provider="fake:demo")
    assert BrainAgent(cfg_default, fake=True).safety.confirmations is True

    cfg_off = Config(provider="fake:demo", confirmations=False)
    assert BrainAgent(cfg_off, fake=True).safety.confirmations is False
    assert BrainWebSocketServer(cfg_off, fake=True).agent.safety.confirmations is True
    assert cfg_off.confirmations is False  # the caller's settings are untouched


@pytest.mark.asyncio
async def test_mcp_refuses_risky_commands(monkeypatch):
    from skydive.mcp.server import create_mcp_server

    mcp = create_mcp_server(Config(provider="fake:demo"), fake=True)
    res = await mcp.call_tool("skydive_act", {"commands": ['run "touch x"'], "mode": "background"})
    assert "CANCELLED" in str(res)


@pytest.mark.asyncio
async def test_run_shell_output_failure_and_timeout(tmp_path):
    assert await run_shell("echo hi") == (True, "hi")
    ok, msg = await run_shell("echo bad; exit 3")
    assert not ok and "exit code 3" in msg and "bad" in msg
    ok, msg = await run_shell("sleep 30", timeout_s=0.5)
    assert not ok and "timed out" in msg


@pytest.mark.asyncio
@pytest.mark.parametrize("approve", [True, False])
async def test_agent_upload_asks_with_details(home, monkeypatch, approve):
    import skydive.brain.loop as loop

    monkeypatch.setattr(loop, "plan_upload", github.plan_upload)
    provider = FakeProvider(script=['upload "skydive ubuntu" to "skydive-ubuntu"\ndone "Uploaded."\n'])
    agent = BrainAgent(Config(provider="fake:demo", confirmations=True), provider=provider, memory=MemoryStore(None))
    blank = Frame(jpeg=b"", width=1280, height=720)  # the test must not need a desktop
    monkeypatch.setattr(agent.capturer, "capture", lambda **_kw: blank)
    asked = []

    async def confirm(_cmd, verdict):
        asked.append(verdict.reason)
        return approve

    res = await agent.run("upload it", mode=Mode.BACKGROUND, callbacks=RunCallbacks(on_confirm=confirm))
    assert "2 files" in asked[0] and "PUBLIC" in asked[0]
    if approve:
        assert res.ok and remote_files(home) == ["README.md", "src/a.py"]
    else:
        assert "CANCELLED" in res.summary
        assert not (home / "Desktop/Personal_Projects/Skydive_Ubuntu/.git").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("approve", [True, False])
async def test_sudo_runs_only_after_a_yes(approve):
    agent = BrainAgent(Config(provider="fake:demo", confirmations=False), fake=True, memory=MemoryStore(None))
    asked = []

    async def confirm(cmd, verdict):
        asked.append((cmd.describe(), verdict.reason))
        return approve

    res = await agent.execute_lines(['run "sudo true"'], mode=Mode.DRIVE, callbacks=RunCallbacks(on_confirm=confirm))
    assert len(asked) == 1 and "sudo true" in asked[0][0] and "administrator" in asked[0][1]
    assert ("CANCELLED" in res.summary) is not approve


@pytest.mark.asyncio
async def test_sudo_gets_a_password_window_but_other_commands_do_not(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("SUDO_ASKPASS", raising=False)
    monkeypatch.setattr("skydive.ubuntu.shell.keyring_get", lambda _key: None)
    monkeypatch.setattr("skydive.ubuntu.shell.shutil.which", lambda name, **_kw: f"/usr/bin/{name}")
    ok, path = await run_shell(": sudo; echo $SUDO_ASKPASS")
    assert ok and os.access(path, os.X_OK) and "zenity --password" in Path(path).read_text()
    assert (await run_shell("echo [$SUDO_ASKPASS]"))[1] == "[]"


@pytest.mark.asyncio
async def test_saved_sudo_password_is_given_once_per_sudo_and_never_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("skydive.ubuntu.shell.keyring_get", lambda _key: "pw 1$x")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "zenity": "echo window",
        # Like sudo: ask, and ask again when the first answer is wrong
        "sudo": '[ "$($SUDO_ASKPASS)" = "pw 1$x" ] && echo accepted; $SUDO_ASKPASS',
    }.items():
        (bin_dir / name).write_text(f"#!/bin/bash\nx='x'\n{body}\n".replace("pw 1$x", "pw 1\\$x"))
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    ok, out = await run_shell("sudo a; sudo b | cat; cat $SKYDIVE_SUDO_DIR/password")
    assert ok and out.split("\n") == ["accepted", "window", "accepted", "window", "[REDACTED]"]
    assert not list(tmp_path.glob("skydive-*"))  # removed afterwards


@pytest.mark.asyncio
async def test_a_password_window_nobody_answers_does_not_hold_up_the_task(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("skydive.ubuntu.shell.keyring_get", lambda _key: None)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "zenity": f'echo "$@" >> {tmp_path}/windows; exit 5',  # what zenity returns when its time is up
        "sudo": "$SUDO_ASKPASS",
    }.items():
        (bin_dir / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    ok, out = await run_shell("sudo a 2>/dev/null; sudo b || echo without")
    assert ok and out.startswith("without") and "nobody typed the administrator password" in out
    windows = (tmp_path / "windows").read_text().splitlines()
    assert len(windows) == 1 and "--timeout=120" in windows[0]  # the second sudo does not ask again
