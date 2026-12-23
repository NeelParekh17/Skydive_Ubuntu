"""Typed text has to arrive in the field, whatever else opens on the screen meanwhile."""

import sys

import pytest
from PIL import Image, ImageDraw

from skydive.types import Frame
from skydive.ubuntu import executor as executor_module
from skydive.ubuntu.apps import RunningWindow
from skydive.ubuntu.capture import ScreenCapturer
from skydive.ubuntu.executor import UbuntuExecutor
from skydive.ubuntu.fields import Field, FieldReader, missing_end


@pytest.mark.parametrize(
    "before, after, text, missing",
    [
        ("", "Ravi Menon", "Ravi Menon", ""),
        ("Dear ", "Dear Ravi", "Ravi", ""),
        ("old", "Ravi", "Ravi", ""),  # typed over a selection
        ("Ravi", "Ravi", "Ravi", ""),  # the same text again
        ("", "(987) 654-3210", "9876543210", ""),  # the field adds its own signs
        ("", "RAVI", "ravi", ""),
        ("", "ravi@example", "ravi@example.org", ".org"),
        ("", "", "Ravi", "Ravi"),
        ("13", "13", "3", "3"),
        ("Asha", "Asha", "ravi@example.org", "ravi@example.org"),
        ("Asha", "", "ravi@example.org", "ravi@example.org"),
        ("", "raviample.org", "ravi@example.org", None),  # a gap cannot be mended at the end
    ],
)
def test_missing_end(before, after, text, missing):
    assert missing_end(before, after, text) == missing


class Fields:
    """One text field; `drops` says for each typing burst which part arrives."""

    def __init__(self, *drops, lost=True, text=""):
        self.drops, self.lost_too, self.text, self.lost, self.number = list(drops), lost, text, 0, 1

    def field(self):
        return Field(self.number, self.lost, True, self.text, (10, 10, 200, 30), 7, ("t", 800, 600))

    def type(self, text):
        keep = self.drops.pop(0) if self.drops else None
        self.text += text if keep is None else text[:keep]
        self.lost += keep is not None and self.lost_too
        return True, ""


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(executor_module, "list_running_windows", lambda: [RunningWindow(1, 7, "t", "chrome", "Chrome", active=True)])

    def build(fields):
        ex = UbuntuExecutor(capturer=ScreenCapturer(fake=True), atspi=None, fake=True)
        ex.fields, ex._type_text_drive = fields, fields.type
        return ex

    return build


@pytest.mark.parametrize("drops", [(), (12,), (0,), (5, 3)])
def test_a_lost_end_is_typed_again(make, drops):
    fields = Fields(*drops)
    assert make(fields)._type_and_check("ravi@example.org") == (True, "typed 16 chars")
    assert fields.text == "ravi@example.org"


def test_text_that_never_arrives_is_reported_and_the_app_not_relied_on_again(make):
    fields = Fields(0, 0, 0, lost=False)
    ex = make(fields)
    ok, msg = ex._type_and_check("ravi@example.org")
    assert not ok and "does not contain" in msg and len(fields.drops) == 2  # it did not go on typing blindly
    assert ex._readable_field() is None


def test_losing_the_keyboard_is_reported_where_no_field_can_be_read(make):
    fields = Fields(12)
    ex = make(fields)
    fields.field = lambda: Field(0, fields.lost)
    ex._type_and_look = lambda text: fields.type(text)
    ok, msg = ex._type_and_check("ravi@example.org")
    assert not ok and "another window took the keyboard" in msg


@pytest.mark.parametrize("pale, covered, changed", [(True, True, True), (True, False, False), (False, True, False)])
def test_a_pale_list_over_the_target_counts_right_after_typing(pale, covered, changed):
    page = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(page).rectangle([50, 100, 300, 130], outline="gray")
    now = page.copy()
    if pale:
        ImageDraw.Draw(now).rectangle([150, 80, 330, 122], fill="#f5f4f2")
    ex = UbuntuExecutor(capturer=ScreenCapturer(fake=True), atspi=None, fake=True)
    import io

    page.save(buf := io.BytesIO(), "JPEG", quality=80)
    frame = Frame(jpeg=buf.getvalue(), width=400, height=300, screen_width=400, screen_height=300)
    assert ex._target_changed(frame, 200, 110, now, (0, 0, 400, 300), covered=page if covered else None) is changed


def test_a_button_that_the_mouse_was_on_is_not_compared():
    img = Image.new("RGB", (9, 9))
    assert UbuntuExecutor._screen_before((img, (338, 231)), 340, 230) is None
    assert UbuntuExecutor._screen_before((img, (60, 231)), 340, 230) is img


def test_letters_that_are_redrawn_are_not_a_list():
    was = Image.new("RGB", (400, 300), "#efefef")
    now = was.copy()
    for img, colour in ((was, "#000000"), (now, "#303030")):
        ImageDraw.Draw(img).text((185, 104), "Search", fill=colour)
    assert not ScreenCapturer.covered(was, now, 200, 110, (0, 0, 400, 300))


def test_reader_gives_up_on_a_helper_that_fails_or_is_silent(monkeypatch):
    monkeypatch.setattr("skydive.ubuntu.fields.FIRST_ANSWER_S", 0.2)
    for code in ("raise SystemExit(1)", "import time; time.sleep(9)"):
        reader = FieldReader(command=[sys.executable, "-c", code])
        assert reader.field() is None and reader._proc is None
        assert reader.field() is None and reader._proc is None  # and does not try again at once
    off = FieldReader(off=True)
    off.start()
    assert off.field() is None and off._proc is None
