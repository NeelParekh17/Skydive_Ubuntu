#!/usr/bin/env bash
# Environment-safe desktop launcher for Skydive Ubuntu.
# Avoids `set -u` because user ~/.profile or ~/.bashrc often references unset vars like $LD_LIBRARY_PATH.

LOG_DIR="$HOME/.local/share/skydive"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/gui.log"
export PATH="$HOME/.local/bin:$PATH"

{
  echo "=== Skydive Ubuntu launch $(date) ==="
  if [ -f "$HOME/.profile" ]; then
    # shellcheck disable=SC1091
    source "$HOME/.profile" 2>/dev/null || true
  fi
  if [ -f "$HOME/.bashrc" ]; then
    while IFS= read -r line; do
      eval "$line" 2>/dev/null || true
    done < <(grep -E '^[[:space:]]*export[[:space:]]+[A-Za-z_][A-Za-z0-9_]*=' "$HOME/.bashrc" 2>/dev/null || true)
  fi
} >>"$LOG_FILE" 2>&1

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Expose pip-installed NVIDIA CUDA 12 libraries (if installed) for RTX GPU inference
for nvdir in "$ROOT_DIR"/.venv/lib/python*/site-packages/nvidia/*/lib; do
  if [ -d "$nvdir" ]; then
    LD_LIBRARY_PATH="$nvdir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
done
export LD_LIBRARY_PATH

exec "$ROOT_DIR/.venv/bin/skydive" gui "$@" >>"$LOG_FILE" 2>&1
