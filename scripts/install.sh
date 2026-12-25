#!/usr/bin/env bash
# One-command installer for TuxDive (X11 & GNOME Wayland, CPU & NVIDIA GPU).
#
# Usage:
#   ./scripts/install.sh                     # Standard install (auto-detects GPU / Wayland hints)
#   ./scripts/install.sh --with-gpu          # Also install CUDA 12 + onnxruntime-gpu==1.26.0
#   ./scripts/install.sh --wayland           # Also install the GNOME Wayland extension
#   ./scripts/install.sh --install-sys-deps  # Run `sudo apt install` for Ubuntu system packages
#   ./scripts/install.sh --verify-sha256 FILE EXPECTED_HEX   # Verify an archive checksum
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

WITH_GPU=0
WITH_WAYLAND=0
INSTALL_SYS_DEPS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-gpu) WITH_GPU=1; shift ;;
    --wayland) WITH_WAYLAND=1; shift ;;
    --install-sys-deps) INSTALL_SYS_DEPS=1; shift ;;
    --verify-sha256)
      FILE="${2:-}"
      EXPECTED="${3:-}"
      if [[ -z "$FILE" || -z "$EXPECTED" ]]; then
        echo "Usage: $0 --verify-sha256 <file> <expected-sha256>" >&2
        exit 2
      fi
      ACTUAL="$(sha256sum "$FILE" | awk '{print $1}')"
      if [[ "$ACTUAL" != "$EXPECTED" ]]; then
        echo "SHA-256 mismatch for $FILE: expected $EXPECTED, got $ACTUAL" >&2
        exit 1
      fi
      echo "SHA-256 verified OK: $FILE"
      exit 0
      ;;
    -h|--help)
      sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown flag: $1" >&2
      exit 2
      ;;
  esac
done

echo "==> Setting up TuxDive in $ROOT_DIR"

SYS_PKGS=(
  git curl
  xdotool xclip xdg-utils
  pulseaudio-utils alsa-utils
  zenity
  python3-venv python3-gi gir1.2-atspi-2.0 at-spi2-core
  gir1.2-gstreamer-1.0 gstreamer1.0-pipewire
  xdg-desktop-portal xdg-desktop-portal-gnome
  gnome-keyring libsecret-1-0
  speech-dispatcher espeak-ng poppler-utils
  gnome-shell-extension-appindicator
)

if [[ "$INSTALL_SYS_DEPS" -eq 1 ]] && command -v apt-get >/dev/null 2>&1; then
  echo "==> Installing Ubuntu system packages (requires sudo)"
  sudo apt-get update
  sudo apt-get install -y "${SYS_PKGS[@]}"
  gsettings set org.gnome.desktop.interface toolkit-accessibility true 2>/dev/null || true
fi

if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -e ".[gui,dev]"
else
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -e ".[gui,dev]"
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT_DIR/.venv/bin/tuxdive" "$HOME/.local/bin/tuxdive"
ln -sf "$ROOT_DIR/.venv/bin/skydive" "$HOME/.local/bin/skydive"  # the name before TuxDive
.venv/bin/skydive install-desktop

if [[ "$WITH_GPU" -eq 1 ]]; then
  echo "==> Configuring NVIDIA CUDA 12 GPU acceleration"
  .venv/bin/skydive setup gpu
elif command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
  echo "==> NVIDIA GPU detected! Run 'tuxdive setup gpu' anytime for CUDA voice acceleration (CPU already works)."
fi

if [[ "$WITH_WAYLAND" -eq 1 ]] || [[ "${XDG_SESSION_TYPE:-}" == "wayland" ]]; then
  echo "==> Setting up GNOME Wayland extension & portal check"
  .venv/bin/skydive setup wayland || true
fi

echo ""
echo "==> TuxDive installed!"
echo "    Check:    tuxdive doctor"
echo "    Sandbox:  tuxdive sandbox"
echo "    GUI:      tuxdive gui"
