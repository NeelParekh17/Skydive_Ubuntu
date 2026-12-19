"""Make the README picture of Privacy Shield: the real screen next to what a model is sent.

    OUT=docs/media/privacy-shield.png LOOK=tests/wayland/demo_look.txt SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \\
        tests/wayland/run.sh .venv/bin/python tests/wayland/shield_picture.py

The passwords app is GNOME's own, with made-up entries in the throwaway home folder of the test session.
"""

from __future__ import annotations

import io
import os
import subprocess
import time
from pathlib import Path

from check import APPROVE
from PIL import Image

from skydive.safety.shield import PrivacyShield
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.portal import shared_session

os.environ.setdefault("OUT", "docs/media/privacy-shield.png")
from record_demo import place_window  # noqa: E402

ENTRIES = """
import gi
gi.require_version("Secret", "1")
from gi.repository import Secret
for name in ("Example Bank", "Example Mail", "Example Shop", "Example Wi-Fi"):
    Secret.password_store_sync(None, {"name": name}, "default", name, "not-a-real-password", None)
"""


def main() -> int:
    home = Path(os.environ["HOME"])
    if "skydive-wl." not in str(home):
        raise SystemExit("Run this through tests/wayland/run.sh, so that it never touches your own passwords.")
    rings = home / ".local/share/keyrings"
    rings.mkdir(parents=True, exist_ok=True)
    (rings / "default").write_text("login")
    subprocess.run(["gnome-keyring-daemon", "--replace", "--unlock", "--components=secrets"], input=b"demo", check=False)
    time.sleep(1)
    subprocess.run(["/usr/bin/python3", "-c", ENTRIES], check=False, timeout=20)
    asker = subprocess.Popen(["/usr/bin/python3", "-c", APPROVE, "toggle button|MetaVendor", "check box|Allow Remote Interaction",
                              "check box|_Remember", "push button|Share"])  # fmt: skip
    shared_session().grab()
    asker.kill()
    note = home / "Notes.txt"
    note.write_text("Trip to Goa\n\n- Book the train\n- Pack sunscreen\n- Water the plants\n")
    apps = [subprocess.Popen(["gnome-text-editor", str(note)]), subprocess.Popen(["seahorse"])]
    time.sleep(6)
    place_window("seahorse", 600, 110)
    time.sleep(2)
    out = Path(os.environ["OUT"])
    pics = []
    for on in (False, True):
        cam = ScreenCapturer(max_width=1280, jpeg_quality=95)
        cam.shield = PrivacyShield(enabled=on)
        pics.append(Image.open(io.BytesIO(cam.capture().jpeg)).convert("RGB"))
        print("hidden:", cam.last_hidden, flush=True)
    both = Image.new("RGB", (pics[0].width * 2 + 24, pics[0].height), "white")
    both.paste(pics[0], (0, 0))
    both.paste(pics[1], (pics[0].width + 24, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    both.save(out)
    for app in apps:
        app.kill()
    shared_session().close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
