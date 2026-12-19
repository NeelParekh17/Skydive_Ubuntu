"""Answers GNOME Shell's request to start its X11 helpers. The test session has no systemd of its own, and without
an answer GNOME never finishes starting XWayland: every X11 program, Skydive's window included, would hang."""

from gi.repository import Gio, GLib

XML = """<node><interface name="org.freedesktop.systemd1.Manager">
<method name="GetUnit"><arg type="s" direction="in"/><arg type="o" direction="out"/></method>
<method name="StartUnit"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="o" direction="out"/></method>
<method name="StopUnit"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="o" direction="out"/></method>
<method name="Subscribe"/>
<signal name="JobRemoved"><arg type="u"/><arg type="o"/><arg type="s"/><arg type="s"/></signal>
</interface></node>"""
PATH, MANAGER, JOB = "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", "/org/freedesktop/systemd1/job/1"


def answer(bus, _sender, _path, _iface, method, args, call):
    if method == "Subscribe":
        call.return_value(None)
    elif method == "GetUnit":
        call.return_value(GLib.Variant("(o)", (PATH + "/unit/stub",)))
    else:
        call.return_value(GLib.Variant("(o)", (JOB,)))
        bus.emit_signal(None, PATH, MANAGER, "JobRemoved", GLib.Variant("(uoss)", (1, JOB, args[0], "done")))


info = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
Gio.bus_own_name(
    Gio.BusType.SESSION, "org.freedesktop.systemd1", 0, lambda bus, _n: bus.register_object(PATH, info, answer, None, None), None, None
)
GLib.MainLoop().run()
