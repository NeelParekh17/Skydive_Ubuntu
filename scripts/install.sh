#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> Setting up Skydive Ubuntu in $ROOT_DIR"
if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -e ".[gui,dev]"
else
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -e ".[gui,dev]"
fi

mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT_DIR/.venv/bin/skydive" "$HOME/.local/bin/skydive"
.venv/bin/skydive install-desktop

echo ""
echo "==> Skydive Ubuntu installed!"
echo "    Run:  skydive doctor"
echo "    Demo: skydive demo"
echo "    GUI:  skydive gui"
