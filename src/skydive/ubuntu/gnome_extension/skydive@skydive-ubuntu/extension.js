// Wayland keeps window lists, focus changes and global shortcuts away from apps. This extension offers TuxDive
// exactly those, on the user's own session bus, and nothing else: no screen contents, no typed keys. It can put
// text on the clipboard (for letters that are not on the keyboard) but never hands clipboard contents out.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `
<node><interface name="org.skydive.Shell">
  <method name="ListWindows"><arg type="s" direction="out" name="json"/></method>
  <method name="Activate"><arg type="u" direction="in" name="id"/><arg type="b" direction="out" name="ok"/></method>
  <method name="Close"><arg type="u" direction="in" name="id"/><arg type="b" direction="out" name="ok"/></method>
  <method name="LendClipboard"><arg type="s" direction="in" name="text"/><arg type="u" direction="in" name="ms"/></method>
  <method name="Pointer"><arg type="i" direction="out" name="x"/><arg type="i" direction="out" name="y"/></method>
  <method name="GrabKey"><arg type="s" direction="in" name="accelerator"/><arg type="u" direction="out" name="action"/></method>
  <method name="UngrabKey"><arg type="u" direction="in" name="action"/><arg type="b" direction="out" name="ok"/></method>
  <signal name="KeyPressed"><arg type="u" name="action"/></signal>
  <signal name="KeyReleased"><arg type="u" name="action"/></signal>
</interface></node>`;

const NORMAL_TYPES = [Meta.WindowType.NORMAL, Meta.WindowType.DIALOG, Meta.WindowType.MODAL_DIALOG, Meta.WindowType.UTILITY];
const MODIFIERS = {
    '<Control>': Clutter.ModifierType.CONTROL_MASK, '<Alt>': Clutter.ModifierType.MOD1_MASK,
    '<Shift>': Clutter.ModifierType.SHIFT_MASK, '<Super>': Clutter.ModifierType.MOD4_MASK,
};

export default class SkydiveExtension extends Extension {
    enable() {
        this._grabs = new Map(); // action -> {owner: D-Bus name of the program that asked for it, mask, timer}
        this._clipboardTimer = 0;
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/skydive/Shell');
        this._owner = Gio.bus_own_name_on_connection(
            Gio.DBus.session, 'org.skydive.Shell', Gio.BusNameOwnerFlags.NONE, null, null);
        this._pressed = global.display.connect('accelerator-activated', (_d, action) => this._onPressed(action));
        // A program that crashed must not leave a key taken
        this._names = Gio.DBus.session.signal_subscribe(
            'org.freedesktop.DBus', 'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus', null,
            Gio.DBusSignalFlags.NONE, (_c, _s, _p, _i, _n, params) => {
                const [name, , owner] = params.deepUnpack();
                if (!owner)
                    this._grabs.forEach((grab, action) => grab.owner === name && this._ungrab(action));
            });
    }

    disable() {
        this._grabs.forEach((_grab, action) => this._ungrab(action));
        global.display.disconnect(this._pressed);
        if (this._clipboardTimer)
            GLib.source_remove(this._clipboardTimer);
        this._clipboardTimer = 0;
        Gio.DBus.session.signal_unsubscribe(this._names);
        Gio.bus_unown_name(this._owner);
        this._dbus.unexport();
        this._dbus = null;
        this._grabs = null;
    }

    // The shell reports only the press, so the release is when the shortcut's Ctrl/Alt/Shift/Super is let go.
    // A shortcut without any of these works as a switch: press to start, press again to stop.
    _onPressed(action) {
        const grab = this._grabs.get(action);
        if (!grab || grab.timer)
            return;
        const emit = name => this._dbus.emit_signal(name, new GLib.Variant('(u)', [action]));
        if (!grab.mask) {
            grab.on = !grab.on;
            emit(grab.on ? 'KeyPressed' : 'KeyReleased');
            return;
        }
        emit('KeyPressed');
        grab.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 30, () => {
            if ((global.get_pointer()[2] & grab.mask) === grab.mask)
                return GLib.SOURCE_CONTINUE;
            grab.timer = 0;
            emit('KeyReleased');
            return GLib.SOURCE_REMOVE;
        });
    }

    _windows() {
        const all = global.get_window_actors().map(a => a.meta_window).filter(w => w && NORMAL_TYPES.includes(w.get_window_type()));
        return global.display.sort_windows_by_stacking(all).reverse(); // topmost first
    }

    _find(id) {
        return this._windows().find(w => w.get_id() === id);
    }

    ListWindows() {
        const focus = global.display.focus_window;
        const here = global.workspace_manager.get_active_workspace();
        const tracker = Shell.WindowTracker.get_default();
        return JSON.stringify(this._windows()
            .filter(w => !w.minimized && w.located_on_workspace(here) && w.get_frame_rect().width > 0)
            .map(w => {
                const r = w.get_frame_rect();
                const b = w.get_buffer_rect(); // with the invisible shadow; apps count their positions from here
                return {
                    id: w.get_id(), pid: w.get_pid(), title: w.get_title() ?? '', wm_class: w.get_wm_class() ?? '',
                    app: tracker.get_window_app(w)?.get_name() ?? '',
                    x: r.x, y: r.y, width: r.width, height: r.height, buffer_x: b.x, buffer_y: b.y, active: w === focus,
                };
            }));
    }

    Activate(id) {
        const win = this._find(id);
        if (!win)
            return false;
        Main.activateWindow(win);
        return true;
    }

    Close(id) {
        const win = this._find(id);
        win?.delete(global.display.get_current_time_roundtrip());
        return !!win;
    }

    // Puts text on the clipboard for a moment, so that it can be pasted, then gives the user's own text back
    LendClipboardAsync([text, ms], invocation) {
        const board = St.Clipboard.get_default();
        const kind = St.ClipboardType.CLIPBOARD;
        board.get_text(kind, (_b, old) => {
            board.set_text(kind, text);
            if (this._clipboardTimer)
                GLib.source_remove(this._clipboardTimer);
            this._clipboardTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, Math.min(ms, 5000), () => {
                this._clipboardTimer = 0;
                board.set_text(kind, old ?? '');
                return GLib.SOURCE_REMOVE;
            });
            invocation.return_value(null); // only now is it ready to be pasted
        });
    }

    Pointer() {
        const [x, y] = global.get_pointer();
        return [x, y];
    }

    GrabKeyAsync([accelerator], invocation) {
        const action = global.display.grab_accelerator(accelerator, Meta.KeyBindingFlags.IGNORE_AUTOREPEAT);
        if (action !== Meta.KeyBindingAction.NONE) {
            Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.ALL);
            const mask = Object.keys(MODIFIERS).reduce((m, k) => accelerator.includes(k) ? m | MODIFIERS[k] : m, 0);
            this._grabs.set(action, {owner: invocation.get_sender(), mask, timer: 0, on: false});
        }
        invocation.return_value(new GLib.Variant('(u)', [action]));
    }

    _ungrab(action) {
        const {timer} = this._grabs.get(action);
        if (timer)
            GLib.source_remove(timer);
        this._grabs.delete(action);
        Main.wm.allowKeybinding(Meta.external_binding_name_for_action(action), Shell.ActionMode.NONE);
        return global.display.ungrab_accelerator(action);
    }

    UngrabKey(action) {
        return this._grabs.has(action) && this._ungrab(action);
    }
}
