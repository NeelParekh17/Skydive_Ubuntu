"""Record Skydive doing a spoken request: the real app, model, mouse and keyboard, in a separate GNOME session.

    OUT=/tmp/demo LOOK=tests/wayland/demo_look.txt SCREEN=1760x990 PLACE=24,70 \
        SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/record_demo.py "open the text editor and write a packing list for a trip"

The request is spoken by a Kokoro voice and goes through the same wake phrase, speech and routing code as a microphone.
OUT gets the uncut screen recording (screen.webm) and the sound of both voices (sound.wav). REAL_HOME is where the
speech models are kept. The dock and desktop icons are off, as they show phones and disks of the computer this runs on;
keep away from the Wi-Fi page in Settings for the same reason.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
from check import APPROVE, wait_for

OUT = Path(os.environ["OUT"])
RATE = 24000
REAL = Path(os.environ.get("REAL_HOME", f"/home/{os.environ.get('USER', '')}"))
os.environ.setdefault("HF_HOME", str(REAL / ".cache/huggingface"))
os.environ.setdefault("HF_HUB_OFFLINE", "1")
data = Path(os.environ["HOME"]) / ".local/share/skydive"
data.mkdir(parents=True, exist_ok=True)
(data / "kokoro").symlink_to(REAL / ".local/share/skydive/kokoro")

from skydive.audio import handsfree, tts  # noqa: E402
from skydive.audio.stt import _pcm_to_float32_16k  # noqa: E402
from skydive.config import Config  # noqa: E402
from skydive.gui import app as gui  # noqa: E402
from skydive.gui.qt_compat import QtCore  # noqa: E402
from skydive.ubuntu.portal import shared_session  # noqa: E402

TALK = Path(os.environ["HOME"]) / "talk.raw"
MIC = """
import pathlib, sys, time
talk, said = pathlib.Path(sys.argv[1]), b''
t = time.monotonic(); n = 0
while True:
    if not said and talk.exists(): said = talk.read_bytes(); talk.unlink()
    out, said = said[:1024].ljust(1024, b'\\0'), said[1024:]
    n += 1; time.sleep(max(0, t + n * 0.032 - time.monotonic()))
    sys.stdout.buffer.write(out); sys.stdout.buffer.flush()
"""
sounds: list[tuple[float, np.ndarray]] = []


# GNOME stops recording when the program that asked for it goes away, so this one stays until its input closes
RECORD = """
import sys
from gi.repository import Gio, GLib
p = Gio.DBusProxy.new_for_bus_sync(Gio.BusType.SESSION, 0, None, "org.gnome.Shell.Screencast",
    "/org/gnome/Shell/Screencast", "org.gnome.Shell.Screencast", None)
opts = {"framerate": GLib.Variant("i", 30), "draw-cursor": GLib.Variant("b", True)}
print(p.call_sync("Screencast", GLib.Variant("(sa{sv})", (sys.argv[1], opts)), 0, 20000, None), flush=True)
sys.stdin.read()
print(p.call_sync("StopScreencast", None, 0, 20000, None), flush=True)
"""



def place_window(name: str, x: int, y: int) -> None:
    """On Wayland a program cannot place its own window, so GNOME is asked to. `name` is a title or an app's class."""
    js = (
        "global.get_window_actors().map(a => a.meta_window)"
        f".filter(w => w.title === '{name}' || (w.get_wm_class() || '').toLowerCase().includes('{name}'))"
        f".forEach(w => {{ w.move_frame(true, {x}, {y}); w.activate(global.get_current_time()); }})"
    )
    subprocess.run(["gdbus", "call", "--session", "-d", "org.gnome.Shell", "-o", "/org/gnome/Shell", "-m", "org.gnome.Shell.Eval", js])


def main() -> int:
    request = sys.argv[1]
    OUT.mkdir(parents=True, exist_ok=True)
    asker = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
                              "check box|_Remember", "push button|Share"])  # fmt: skip
    shared_session().grab()
    asker.kill()
    for extra in sys.argv[2:]:  # programs to have open before the recording starts
        subprocess.Popen(extra, shell=True)
        time.sleep(3)

    # Nothing is played aloud; the sound is kept with the moment it would have started
    speak = tts.synthesize_kokoro_pcm

    def keep(text: str, **kw):
        pcm, rate = speak(text, **kw)
        sounds.append((time.monotonic(), np.frombuffer(pcm, dtype="<i2")))
        return pcm, rate

    tts.synthesize_kokoro_pcm = keep
    tts._find_audio_player = lambda rate, sink="": [
        sys.executable, "-c", f"import sys,time; d=sys.stdin.buffer.read(); time.sleep(len(d)/{rate * 2})"
    ]  # fmt: skip
    gui.play_chime = lambda: None
    handsfree._recorder_command = lambda **_kw: [sys.executable, "-c", MIC, str(TALK)]
    handsfree.load_echo_cancel_module = lambda: ""
    gui.SkydiveDesktopApp._ensure_consent = lambda self: True

    cfg = Config(
        provider=os.environ.get("MODEL", "agy:gemini-helium"), default_mode="drive", allow_drive_mode=True, confirmations=False,
        hands_free=True, speak_replies=True, stt="local:large-v3-turbo", stt_language="en", follow_up_seconds=0,
    )  # fmt: skip
    gui.choose_qt_platform()
    app = gui.SkydiveDesktopApp(cfg, compact="COMPACT" in os.environ)
    result: list[str] = []
    app.bridge.run_finished.connect(lambda ok, summary, _a: result.append(f"ok={ok} {summary}"))

    def director() -> None:
        voice = os.environ.get("VOICE", "am_michael")
        pcm, _ = speak(f"Hey Skydive, {request}.", voice=voice)
        spoken = np.frombuffer(pcm, dtype="<i2")
        from skydive.audio.stt import get_stt

        get_stt(cfg.stt, cfg).warm_sync()
        time.sleep(float(os.environ.get("SETTLE", "14")))  # the model program starts in the background
        if where := os.environ.get("PLACE"):  # "x,y" of Skydive's window
            place_window("skydive", *map(int, where.split(",")))
        sounds.clear()
        recorder = subprocess.Popen(
            ["/usr/bin/python3", "-c", RECORD, str(OUT / "screen.webm")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        print(recorder.stdout.readline(), flush=True)
        start = time.monotonic()
        time.sleep(1.5)
        sounds.append((time.monotonic(), spoken))
        TALK.with_suffix(".tmp").write_bytes((_pcm_to_float32_16k(pcm, RATE) * 32767).astype("<i2").tobytes())
        TALK.with_suffix(".tmp").rename(TALK)
        wait_for(lambda: result, 150)
        took = time.monotonic() - start
        time.sleep(1.0)
        wait_for(lambda: not app.speaker.speaking, 12)
        time.sleep(1.5)
        total = time.monotonic() - start
        print(recorder.communicate(timeout=30)[0], flush=True)
        track = np.zeros(int((total + 1) * RATE), dtype="float32")
        for at, sound in sounds:
            i = int((at - start) * RATE)
            if 0 <= i < len(track):
                part = sound[: len(track) - i]
                track[i : i + len(part)] += part
        with wave.open(str(OUT / "sound.wav"), "wb") as f:
            f.setnchannels(1), f.setsampwidth(2), f.setframerate(RATE)
            f.writeframes(np.clip(track, -32767, 32767).astype("<i2").tobytes())
        print(f"{result} after {took:.1f} s; recording {total:.1f} s", flush=True)
        QtCore.QMetaObject.invokeMethod(app.qt_app, "quit", QtCore.Qt.QueuedConnection)

    threading.Thread(target=director, daemon=True).start()
    app.run()
    shared_session().close()
    os._exit(0 if result and result[0].startswith("ok=True") else 1)


if __name__ == "__main__":
    main()
