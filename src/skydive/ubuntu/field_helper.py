"""Follows which text field has the keyboard, through the desktop's accessibility service (AT-SPI).

Runs as its own process under Ubuntu's /usr/bin/python3, because PyGObject comes from apt and is not in TuxDive's
virtual environment. Only the standard library and `gi` may be imported here.

Protocol: one JSON request per line on stdin, one JSON reply per line on stdout. The text of password fields is
never read.
"""

import json
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

MOST_CHARS = 5000
SEARCH_S = 0.15
STATE = Atspi.StateType


class Follower:
    def __init__(self):
        self.field = None  # what has the focus now
        self.number = 0  # which one that is; it gets its old number when the focus comes back to it
        self.seen = []
        self.count = 0
        self.lost = 0  # how often a window lost the keyboard
        self.target = None  # the field found by the last `at`

    def on_focus(self, event):
        if event.detail1:
            self.note(event.source)

    def on_window(self, event):
        # Browsers report nothing about the page before somebody has asked for it
        self.search(event.source)

    def search_front(self):
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            for j in range(app.get_child_count() if app else 0):
                window = app.get_child_at_index(j)
                if window and window.get_state_set().contains(STATE.ACTIVE):
                    self.search(window)

    def search(self, window):
        """Find what has the focus in a window, if that does not take long."""
        give_up_at = time.monotonic() + SEARCH_S
        todo = [window]
        while todo and time.monotonic() < give_up_at:
            node = todo.pop()
            try:
                states = node.get_state_set()
                if states.contains(STATE.FOCUSED):
                    self.note(node)
                    if states.contains(STATE.EDITABLE):
                        return
                todo += [c for i in range(min(node.get_child_count(), 100)) if (c := node.get_child_at_index(i))]
            except Exception:  # it has gone meanwhile
                continue

    def note(self, node):
        if node == self.field:
            return
        self.field = node
        for node, number in self.seen:
            if node == self.field:
                self.number = number
                return
        self.count += 1
        self.number = self.count
        self.seen = [*self.seen[-9:], (self.field, self.number)]

    def on_lost(self, _event):
        self.lost += 1

    @staticmethod
    def frame_of(node):
        while node is not None and node.get_role_name() not in ("frame", "window", "dialog"):
            node = node.get_parent()
        return node

    @staticmethod
    def rect(node, kind):
        e = node.get_component_iface().get_extents(kind)
        return [e.x, e.y, e.width, e.height]

    def describe(self):
        node = self.field
        out = {"lost": self.lost, "number": self.number, "known": False}
        if node is None:
            return out
        node.clear_cache_single()
        states, role = node.get_state_set(), node.get_role_name()
        if not states.contains(STATE.FOCUSED) or not states.contains(STATE.EDITABLE) or role == "password text":
            return out
        words = node.get_text_iface()
        count = Atspi.Text.get_character_count(words) if words else MOST_CHARS
        if count >= MOST_CHARS:
            return out
        frame = self.frame_of(node)
        if frame is None:
            return out
        size = self.rect(frame, Atspi.CoordType.WINDOW)[2:]
        return {
            **out,
            "known": True,
            "text": Atspi.Text.get_text(words, 0, count),
            "rect": self.rect(node, Atspi.CoordType.WINDOW),
            "pid": node.get_process_id(),
            "frame": [frame.get_name() or "", *size],
        }

    def at(self, x, y, on_screen):
        """Is there another text field at this place of the page that has the focus?"""
        self.target = None
        node = self.field
        while node is not None and node.get_role_name() not in ("document web", "frame", "window", "dialog"):
            node = node.get_parent()
        kind = Atspi.CoordType.SCREEN if on_screen else Atspi.CoordType.WINDOW
        node = node and node.get_component_iface().get_accessible_at_point(x, y, kind)
        for _ in range(4):  # the point may be on the text inside the field
            if node is None or node == self.field:
                break
            if node.get_state_set().contains(STATE.EDITABLE):
                self.target = node
                break
            node = node.get_parent()
        return {"other": self.target is not None}

    def focus(self):
        return {"done": bool(self.target is not None and self.target.get_component_iface().grab_focus())}

    def on_target(self):
        return {"there": self.target is not None and self.field == self.target}


def main():
    Atspi.set_timeout(300, 300)
    follower = Follower()
    focus = Atspi.EventListener.new(follower.on_focus)
    lost = Atspi.EventListener.new(follower.on_lost)
    window = Atspi.EventListener.new(follower.on_window)
    focus.register("object:state-changed:focused")
    lost.register("window:deactivate")
    window.register("window:activate")
    try:
        follower.search_front()
    except Exception:
        pass
    loop = GLib.MainLoop()

    def on_request(channel, _condition):
        line = channel.readline()
        if not line:
            loop.quit()
            return False
        req = json.loads(line)
        try:
            if req["op"] == "field":
                reply = follower.describe()
            elif req["op"] == "at":
                reply = follower.at(req["x"], req["y"], req["on_screen"])
            elif req["op"] == "focus":
                reply = follower.focus()
            else:
                reply = follower.on_target()
        except Exception as exc:  # the app closed or did not answer
            reply = {"error": type(exc).__name__}
        print(json.dumps(reply), flush=True)
        return True

    GLib.io_add_watch(sys.stdin, GLib.PRIORITY_DEFAULT_IDLE, GLib.IO_IN | GLib.IO_HUP, on_request)
    loop.run()


if __name__ == "__main__":
    main()
