#!/usr/bin/env bash
# Run a command inside a throwaway GNOME Wayland session without a monitor.
# Nothing touches the desktop you are using: it has its own session bus, home folder and virtual screen.
#   tests/wayland/run.sh .venv/bin/python tests/wayland/check.py
set -euo pipefail

WL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export WL_DIR
BASE="$(mktemp -d "${TMPDIR:-/tmp}/skydive-wl.XXXXXX")"
PW_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export HOME="$BASE/home" XDG_RUNTIME_DIR="$BASE/rt" SKYDIVE_WL_LOG="$BASE/shell.log"
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share" XDG_CACHE_HOME="$HOME/.cache"
export PIPEWIRE_RUNTIME_DIR="$PW_DIR" XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=GNOME GSETTINGS_BACKEND=keyfile
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS XAUTHORITY GNOME_KEYRING_CONTROL SSH_AUTH_SOCK GDK_BACKEND QT_QPA_PLATFORM
mkdir -p "$HOME/Desktop" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
export GVFS_DISABLE_FUSE=1
clean_up() {
  # Services started by the session bus outlive it, and their mounts would stay behind in /tmp
  for pid in $(grep -lzsF "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" /proc/[0-9]*/environ 2>/dev/null | grep -o "[0-9]\+"); do
    [ "$pid" = $$ ] || kill "$pid" 2>/dev/null || true
  done
  sleep 0.3
  for dir in gvfs doc; do fusermount3 -uz "$XDG_RUNTIME_DIR/$dir" 2>/dev/null || true; done
  rm -rf --one-file-system "$BASE" 2>/dev/null || true
}
trap clean_up EXIT

dbus-run-session -- bash -c '
  if [ -d "${SKYDIVE_EXT:-}" ]; then
    uuid="$(basename "$SKYDIVE_EXT")"
    mkdir -p "$XDG_DATA_HOME/gnome-shell/extensions"
    cp -r "$SKYDIVE_EXT" "$XDG_DATA_HOME/gnome-shell/extensions/"
    gsettings set org.gnome.shell enabled-extensions "[\"$uuid\"]"
  fi
  gsettings set org.gnome.desktop.interface toolkit-accessibility true
  if [ -f "${LOOK:-}" ]; then  # "schema key value" per line; set before GNOME starts, which can undo later changes
    while read -r schema key value; do gsettings set "$schema" "$key" "$value"; done <"$LOOK"
  fi
  /usr/bin/python3 "$WL_DIR/systemd_stub.py" 2>/dev/null &
  sleep 0.5
  gnome-shell --headless --wayland --unsafe-mode --virtual-monitor "${SCREEN:-1280x720}" >"$SKYDIVE_WL_LOG" 2>&1 &
  shell=$!
  for _ in $(seq 60); do
    sock="$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name "wayland-*" ! -name "*.lock" -printf "%f\n" | head -1)"
    [ -n "$sock" ] && break
    sleep 0.25
  done
  export WAYLAND_DISPLAY="$sock"
  export DISPLAY="$(grep -oP "(?:Using public X11 display |X11 display name.*?)\K:\d+" "$SKYDIVE_WL_LOG" | head -1)"
  if [ -z "$DISPLAY" ]; then unset DISPLAY; fi
  xauth="$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name ".mutter-Xwaylandauth.*" | head -1)"
  if [ -n "$xauth" ]; then export XAUTHORITY="$xauth"; fi
  dbus-update-activation-environment WAYLAND_DISPLAY XDG_RUNTIME_DIR XDG_CURRENT_DESKTOP XDG_SESSION_TYPE ${DISPLAY:+DISPLAY} ${XAUTHORITY:+XAUTHORITY} 2>/dev/null
  sleep 2
  # A new session starts in the Activities overview, which would catch all clicks
  gdbus call --session -d org.gnome.Shell -o /org/gnome/Shell -m org.gnome.Shell.Eval "Main.overview.hide()" >/dev/null
  sleep 1
  "$@"; rc=$?
  kill $shell 2>/dev/null
  [ $rc -ne 0 ] && grep -iE "skydive|JS ERROR" "$SKYDIVE_WL_LOG" | head -20
  exit $rc
' _ "$@" 2> >(grep -vE "dbus-daemon|WARNING|CRITICAL|fusermount|fuse init|Fontconfig|Tracker|goa-daemon|bus can.t|Registry|keyring|Calendar|max threads|^$" >&2)
