"""Screen and input on Wayland through the XDG desktop portals (ScreenCast + RemoteDesktop).

Runs as its own process under Ubuntu's /usr/bin/python3, because PyGObject and GStreamer come from apt and
are not in TuxDive's virtual environment. Only the standard library and `gi` may be imported here.

Protocol: one JSON request per line on stdin, one JSON reply per line on stdout. A reply with "bytes": N is
followed by N raw bytes (an RGB picture). The first line says whether the session could be opened.
"""

import argparse
import json
import os
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst  # noqa: E402

BUS = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
KEYBOARD, POINTER = 1, 2
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}


class PortalError(Exception):
    pass


class Session:
    """One combined screen + input session. The user approves it once in GNOME's own dialog."""

    def __init__(self, token_file):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.token_file = token_file
        self.handle = ""
        self.node = 0
        self.pos = (0, 0)
        self.size = (0, 0)
        self.devices = 0
        self.sink = None
        self.pipeline = None
        self._n = 0

    def _ask(self, iface, method, signature, args, options, timeout_s=20):
        """Call a portal method and wait for the Response signal of its Request object."""
        self._n += 1
        token = f"skydive{os.getpid()}_{self._n}"
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        request = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        loop, answer = GLib.MainLoop(), []

        def on_response(_c, _s, _p, _i, _sig, params):
            answer.append(params.unpack())
            loop.quit()

        sub = self.bus.signal_subscribe(
            BUS, "org.freedesktop.portal.Request", "Response", request, None, Gio.DBusSignalFlags.NONE, on_response
        )
        options = {**options, "handle_token": GLib.Variant("s", token)}
        timer = GLib.timeout_add_seconds(timeout_s, loop.quit)
        try:
            self.bus.call_sync(
                BUS, PATH, iface, method, GLib.Variant(signature, (*args, options)), None, Gio.DBusCallFlags.NONE, 20000, None
            )
            if not answer:
                loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
            if answer:
                GLib.source_remove(timer)
        if not answer:
            raise PortalError("nobody answered the screen sharing question")
        code, results = answer[0]
        if code:
            raise PortalError("screen sharing was declined" if code == 1 else "the desktop ended the request")
        return results

    def _saved_token(self):
        try:
            with open(self.token_file, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def _save_token(self, token):
        os.makedirs(os.path.dirname(self.token_file), mode=0o700, exist_ok=True)
        tmp = f"{self.token_file}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
        os.replace(tmp, self.token_file)

    def open(self, with_input):
        session_opts = {"session_handle_token": GLib.Variant("s", f"skydive{os.getpid()}")}
        main = REMOTE if with_input else CAST
        self.handle = self._ask(main, "CreateSession", "(a{sv})", (), session_opts)["session_handle"]
        persist = {"persist_mode": GLib.Variant("u", 2)}  # until the user revokes it in Settings
        if saved := self._saved_token():
            persist["restore_token"] = GLib.Variant("s", saved)
        if with_input:
            self._ask(
                REMOTE, "SelectDevices", "(oa{sv})", (self.handle,), {"types": GLib.Variant("u", KEYBOARD | POINTER), **persist}
            )
        # Monitor, without the mouse pointer drawn in (it would hide what is under it)
        source = {"types": GLib.Variant("u", 1), "multiple": GLib.Variant("b", False), "cursor_mode": GLib.Variant("u", 1)}
        self._ask(CAST, "SelectSources", "(oa{sv})", (self.handle,), source if with_input else {**source, **persist})
        res = self._ask(main, "Start", "(osa{sv})", (self.handle, ""), {}, timeout_s=120)
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("no screen was shared")
        self.devices = int(res.get("devices", 0))
        if with_input and self.devices & (KEYBOARD | POINTER) != KEYBOARD | POINTER:
            # A saved "screen only" answer would be reused silently, so it is not remembered
            raise PortalError('turn on "Allow Remote Interaction" in the screen sharing window')
        if token := res.get("restore_token"):
            self._save_token(token)
        self.node, props = streams[0]
        self.pos = tuple(props.get("position", (0, 0)))
        self.size = tuple(props.get("size", (0, 0)))
        self.stream_size = (0, 0)
        self._start_video()

    def _start_video(self):
        reply, fds = self.bus.call_with_unix_fd_list_sync(
            BUS, PATH, CAST, "OpenPipeWireRemote", GLib.Variant("(oa{sv})", (self.handle, {})),
            None, Gio.DBusCallFlags.NONE, 10000, None, None,
        )  # fmt: skip
        fd = fds.get(reply.unpack()[0])
        self.pipeline = Gst.parse_launch(
            f"pipewiresrc fd={fd} path={self.node} always-copy=true ! videoconvert ! video/x-raw,format=RGB "
            "! appsink name=sink max-buffers=1 drop=true sync=false"
        )
        self.sink = self.pipeline.get_by_name("sink")
        self.pipeline.set_state(Gst.State.PLAYING)
        sample = self.sink.emit("try-pull-preroll", 8 * Gst.SECOND)
        if sample is None:
            raise PortalError("the desktop sent no picture")
        info = sample.get_caps().get_structure(0)
        self.stream_size = (int(info.get_value("width")), int(info.get_value("height")))

    def frame(self):
        """The newest picture. An unchanged screen sends nothing new, so the last one is still right."""
        sample = self.sink.get_property("last-sample")
        if sample is None:
            raise PortalError("no picture yet")
        info = sample.get_caps().get_structure(0)
        w, h = info.get_value("width"), info.get_value("height")
        data = sample.get_buffer()
        raw = data.extract_dup(0, data.get_size())
        stride = len(raw) // h
        if stride != w * 3:  # rows are padded to 4 bytes
            raw = b"".join(raw[r * stride : r * stride + w * 3] for r in range(h))
        return w, h, raw

    def _notify(self, method, signature, *args):
        self.bus.call_sync(
            BUS, PATH, REMOTE, method, GLib.Variant(signature, (self.handle, {}, *args)), None, Gio.DBusCallFlags.NONE, 3000, None
        )

    def move(self, x, y):
        self._notify("NotifyPointerMotionAbsolute", "(oa{sv}udd)", self.node, float(x), float(y))

    def button(self, name, down):
        self._notify("NotifyPointerButton", "(oa{sv}iu)", BUTTONS.get(name, 0x110), int(down))

    def scroll(self, axis, steps):
        self._notify("NotifyPointerAxisDiscrete", "(oa{sv}ui)", int(axis), int(steps))

    def key(self, keysym, down):
        self._notify("NotifyKeyboardKeysym", "(oa{sv}iu)", int(keysym), int(down))


def handle(session, req):
    op = req["op"]
    if op == "frame":
        w, h, raw = session.frame()
        return {"ok": True, "width": w, "height": h, "bytes": len(raw)}, raw
    if op == "move":
        session.move(req["x"], req["y"])
    elif op == "button":
        session.button(req["button"], req["down"])
    elif op == "scroll":
        session.scroll(req["axis"], req["steps"])
    elif op == "key":
        session.key(req["keysym"], req["down"])
    elif op == "text":
        for sym in req["keysyms"]:
            session.key(sym, True)
            session.key(sym, False)
            GLib.usleep(int(req.get("delay_ms", 6)) * 1000)
    else:
        return {"ok": False, "error": f"unknown request {op}"}, b""
    return {"ok": True}, b""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--no-input", action="store_true")
    args = ap.parse_args()
    out = sys.stdout.buffer

    def send(obj, raw=b""):
        out.write(json.dumps(obj).encode() + b"\n" + raw)
        out.flush()

    # While the question is open nothing reads stdin, so the end of TuxDive has to be noticed another way
    parent = os.getppid()

    def watch_parent():
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(4)

    threading.Thread(target=watch_parent, daemon=True).start()
    Gst.init(None)
    session = Session(args.token_file)
    try:
        session.open(with_input=not args.no_input)
    except (PortalError, GLib.Error) as exc:
        send({"ok": False, "error": getattr(exc, "message", "") or str(exc)})
        return 1
    send(
        {
            "ok": True,
            "position": session.pos,
            "size": session.size,
            "stream_size": session.stream_size,
            "input": not args.no_input,
        }
    )

    # The desktop closes the session when the user clicks "stop sharing" in the top bar
    def closed(*_args):
        os._exit(3)

    session.bus.signal_subscribe(
        BUS, "org.freedesktop.portal.Session", "Closed", session.handle, None, Gio.DBusSignalFlags.NONE, closed
    )
    threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
    for line in sys.stdin:
        try:
            send(*handle(session, json.loads(line)))
        except (PortalError, GLib.Error, KeyError, ValueError) as exc:
            send({"ok": False, "error": getattr(exc, "message", "") or str(exc)})
    session.pipeline.set_state(Gst.State.NULL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
