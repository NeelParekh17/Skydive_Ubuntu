"""The companion and its label must always be fully visible."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("skydive.gui.qt_compat")

from skydive.gui.overlay import place_label  # noqa: E402
from skydive.instant import match_instant  # noqa: E402

AREA = (70, 27, 1920, 1080)  # screen minus dock and top bar


@pytest.mark.parametrize("w", [80, 400, 830])
@pytest.mark.parametrize("cx", [70, 100, 960, 1890, 1920])
@pytest.mark.parametrize("cy", [0, 27, 142, 1080])
def test_label_is_inside_the_screen(cx, cy, w):
    x, y = place_label(cx + 18, cy - 14, w, 28, AREA, flip_x=cx - 18)
    assert AREA[0] <= x and x + w <= AREA[2] and AREA[1] <= y and y + 28 <= AREA[3]


def test_label_moves_to_the_left_instead_of_covering_the_target():
    x, _ = place_label(1890 + 18, 128, 400, 28, AREA, flip_x=1890 - 18)
    assert x + 400 == 1872
    assert place_label(518, 128, 400, 28, AREA, flip_x=482) == (518, 128)  # room on the right: unchanged


def test_go_to_top_is_instant():
    for text, key in (("Go to Top", "home"), ("scroll down to the bottom", "end"), ("go to the top of the page", "home")):
        assert match_instant(text).keys == ("control", key)
    assert match_instant("go to top gear website") is None
