"""Holds global shortcuts through the GNOME extension and prints "<name> down" / "<name> up".

Runs under Ubuntu's /usr/bin/python3 (needs PyGObject). Reads "grab <name> <accelerator>" and
"watch on|off" lines from stdin and ends when stdin closes. While watching, it prints "mouse <x> <y>"
whenever the pointer has moved.
"""

import sys
import threading

from gi.repository import Gio, GLib

ARGS = ("org.skydive.Shell", "/org/skydive/Shell", "org.skydive.Shell")


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    loop = GLib.MainLoop()
    actions = {}
    watching = []  # the timer, while the mouse is watched
    last = [None]

    def call(method, signature, *values):
        return bus.call_sync(
            *ARGS, method, GLib.Variant(signature, values), None, Gio.DBusCallFlags.NONE, 2000, None
        ).unpack()

    def look():
        try:
            pos = call("Pointer", "()")
        except GLib.Error:
            return True
        if last[0] not in (None, pos):
            print("mouse", *pos, flush=True)
        last[0] = pos
        return True

    def on_signal(_c, _s, _p, _i, signal, params):
        for name, action in actions.items():
            if action == params.unpack()[0]:
                print(name, "down" if signal == "KeyPressed" else "up", flush=True)

    def on_line(line):
        what, name, *rest = line.split()
        if what == "watch":
            while watching:
                GLib.source_remove(watching.pop())
            if name == "on":
                last[0] = None
                watching.append(GLib.timeout_add(60, look))
            return False
        try:
            if name in actions:
                call("UngrabKey", "(u)", actions.pop(name))
            if action := call("GrabKey", "(s)", rest[0])[0]:
                actions[name] = action
        except GLib.Error:
            pass
        return False

    def read():
        for line in sys.stdin:
            if line.strip():
                GLib.idle_add(on_line, line)
        GLib.idle_add(loop.quit)

    bus.signal_subscribe(ARGS[0], ARGS[2], None, ARGS[1], None, Gio.DBusSignalFlags.NONE, on_signal)
    threading.Thread(target=read, daemon=True).start()
    loop.run()


if __name__ == "__main__":
    main()
