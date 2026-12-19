"""Updates: what counts as new, when GitHub is asked, and what is never installed."""

from __future__ import annotations

import subprocess
from contextlib import suppress
from pathlib import Path

import httpx
import pytest

from skydive import updater
from skydive.config import Config
from skydive.updater import UpdateError


@pytest.fixture(autouse=True)
def own_state(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "data_dir", lambda: tmp_path)


def test_only_a_higher_release_is_new():
    assert updater.is_newer("0.2.10", "0.2.9") and updater.is_newer("v1.0.0", "0.9.9")
    for same_or_odd in ("0.2.1", "0.2.0", "0.3.0-rc1", "", "latest", "1.0.0; rm"):
        assert not updater.is_newer(same_or_odd, "0.2.1")


def test_github_is_asked_once_a_day_and_told_nothing(monkeypatch):
    asked = []

    def get(url, **kw):
        asked.append((url, kw["headers"]))
        return httpx.Response(200, json={"tag_name": "v99.0.0"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(updater.httpx, "get", get)
    assert updater.daily_check() == "99.0.0" == updater.daily_check()
    assert asked == [(updater.LATEST_URL, {"User-Agent": "skydive-ubuntu"})]
    updater._remember(checked_at=0)
    updater.daily_check()
    assert len(asked) == 2


def test_without_internet_the_daily_check_is_quiet_and_does_not_repeat(monkeypatch):
    tries = []

    def get(url, **_kw):
        tries.append(url)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(updater.httpx, "get", get)
    assert updater.daily_check() == "" == updater.daily_check()
    assert len(tries) == 1
    with pytest.raises(UpdateError, match="Could not reach GitHub"):
        updater.latest_version()


@pytest.mark.parametrize("sums", ["{good}  other.deb\n", "", "{bad}  {name}\n"])
def test_a_package_without_the_right_checksum_is_not_installed(monkeypatch, sums):
    ran = []
    real = subprocess.run

    def run(cmd, **kw):
        if cmd[0] in {"pkexec", "sudo"}:
            ran.append(cmd)
        return real(["echo", "amd64"], **kw)

    def download(url, target, *_a):
        target.write_text(sums.format(good="a" * 64, bad="b" * 64, name="skydive-ubuntu_9.0.0_amd64.deb"))
        return "a" * 64

    monkeypatch.setattr(updater.subprocess, "run", run)
    monkeypatch.setattr(updater, "_download", download)
    with pytest.raises(UpdateError, match="checksum"):
        updater._install_deb("9.0.0", lambda _t: None)
    assert not ran


@pytest.mark.parametrize(("code", "error"), [(0, None), (126, "password"), (100, "could not install")])
def test_the_package_is_installed_after_the_password_window(monkeypatch, code, error):
    ran = []

    def run(cmd, **kw):
        if cmd[0] == "pkexec":
            ran.append(cmd)
            assert Path(cmd[-2]).name == "skydive-ubuntu_9.0.0_amd64.deb" and Path(cmd[-2]).exists()
            return subprocess.CompletedProcess(cmd, code)
        return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n")

    def download(_url, target, *_a):
        target.write_text(f"{'a' * 64}  skydive-ubuntu_9.0.0_amd64.deb\n")
        return "a" * 64

    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(updater.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(updater.subprocess, "run", run)
    monkeypatch.setattr(updater, "_download", download)
    if error:
        with pytest.raises(UpdateError, match=error):
            updater._install_deb("9.0.0", lambda _t: None)
    else:
        updater._install_deb("9.0.0", lambda _t: None)
    assert len(ran) == 1 and ran[0][-1] == "a" * 64


def _git(folder: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A release on "GitHub" and a copy of the version before it."""
    up, mine = tmp_path / "up", tmp_path / "mine"
    up.mkdir()
    _git(up, "init", "-q", "-b", "master")
    for version in ("1.0.0", "9.0.0"):
        (up / "code.py").write_text(version)
        _git(up, "add", "-A")
        _git(up, "commit", "-qm", version)
        _git(up, "tag", f"v{version}")
    real = updater._run
    installs = []

    def run(cmd, cwd, error):
        if cmd[0] != "git":
            installs.append(cmd)
            return ""
        return real([str(up) if part.startswith("https://github.com/") else part for part in cmd], cwd, error)

    monkeypatch.setattr(updater, "_run", run)
    monkeypatch.setattr(updater, "has_gpu_voice", lambda: False)
    return up, mine, installs


@pytest.mark.parametrize("how", ["full", "shallow", "detached"])
def test_a_checkout_moves_to_the_release(checkout, how):
    up, mine, installs = checkout
    _git(up.parent, "clone", "-q", *(["--depth", "1"] if how == "shallow" else []), "-b", "v1.0.0", f"file://{up}", str(mine))
    if how != "detached":
        _git(mine, "checkout", "-q", "-b", "master")
    updater._install_git("9.0.0", lambda _t: None, mine)
    assert (mine / "code.py").read_text() == "9.0.0" and len(installs) == 1


def test_changed_code_is_left_alone(checkout):
    up, mine, installs = checkout
    _git(up.parent, "clone", "-q", "-b", "v1.0.0", f"file://{up}", str(mine))
    (mine / "code.py").write_text("my change")
    with pytest.raises(UpdateError, match="changed the code"):
        updater._install_git("9.0.0", lambda _t: None, mine)
    assert (mine / "code.py").read_text() == "my change" and not installs


def test_a_failed_install_goes_back_to_the_old_code(checkout, monkeypatch):
    up, mine, _ = checkout
    _git(up.parent, "clone", "-q", "-b", "v1.0.0", f"file://{up}", str(mine))
    _git(mine, "checkout", "-q", "-b", "master")
    run = updater._run

    def failing(cmd, cwd, error):
        if cmd[0] != "git":
            raise UpdateError("no internet")
        return run(cmd, cwd, error)

    monkeypatch.setattr(updater, "_run", failing)
    with pytest.raises(UpdateError, match="no internet"):
        updater._install_git("9.0.0", lambda _t: None, mine)
    assert (mine / "code.py").read_text() == "1.0.0"


def test_the_window_offers_the_update_and_starts_again(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from skydive.gui.app import SkydiveDesktopApp

    app = SkydiveDesktopApp(Config(provider="fake:demo", speak_replies=False, hands_free=False), fake=True)
    try:
        win, calls = app.main_window, []
        assert win.update_bar.isHidden() and not app.act_update.isVisible()
        app._ui_update_found("99.0.0")
        assert not win.update_bar.isHidden() and "99.0.0" in win.lbl_update.text() and app.act_update.isVisible()

        app._running = True
        app.install_update()
        assert not app._updating and "busy" in win.lbl_update.text()
        app._running = False

        app._updating = True
        app._ui_update_finished("Nothing was installed, because the password was not given.")
        assert "password" in win.lbl_update.text() and not win.btn_update.isHidden()

        monkeypatch.setattr(updater, "restart", lambda *a: calls.append("restart"))
        monkeypatch.setattr(app, "quit", lambda: calls.append("quit"))
        app._ui_update_finished("")
        assert calls == ["restart", "quit"]

        app._postpone_update()
        assert win.update_bar.isHidden()
        app._ui_update_found("99.0.0")
        assert win.update_bar.isHidden() and app.act_update.isVisible()
        app._ui_update_found("99.0.1")
        assert not win.update_bar.isHidden()
    finally:
        monkeypatch.undo()
        with suppress(Exception):
            app.quit()
