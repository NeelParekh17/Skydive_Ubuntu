#!/usr/bin/env bash
# Standalone Ubuntu bootstrapper for Skydive Ubuntu.
#
# Usage (inspect before running!):
#   curl -fsSL https://raw.githubusercontent.com/NeelParekh17/Skydive_Ubuntu/master/scripts/get-skydive.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/NeelParekh17/Skydive_Ubuntu/master/scripts/get-skydive.sh | bash -s -- --wayland --gpu
#
# Options:
#   --dir <path>      Install checkout directory (default: ~/.local/share/skydive-src)
#   --ref <git-ref>   Branch or tag to check out (default: master)
#   --no-sys-deps     Skip apt system dependency installation
#   --wayland         Also run `skydive setup wayland` after install
#   --gpu             Also run `skydive setup gpu` after install
#   --dry-run         Print steps without modifying the machine
set -euo pipefail

REPO_URL="${SKYDIVE_REPO_URL:-https://github.com/NeelParekh17/Skydive_Ubuntu.git}"
INSTALL_DIR="${SKYDIVE_INSTALL_DIR:-$HOME/.local/share/skydive-src}"
GIT_REF="${SKYDIVE_REF:-master}"
INSTALL_SYS_DEPS=1
SETUP_WAYLAND=0
SETUP_GPU=0
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) INSTALL_DIR="$2"; shift 2 ;;
    --ref) GIT_REF="$2"; shift 2 ;;
    --no-sys-deps) INSTALL_SYS_DEPS=0; shift ;;
    --wayland) SETUP_WAYLAND=1; shift ;;
    --gpu) SETUP_GPU=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help)
      sed -n '2,15p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

run_step() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}

echo "==> Skydive Ubuntu bootstrapper"
if [[ -f /etc/os-release ]]; then
  . /etc/os-release
  echo "    OS: ${PRETTY_NAME:-Linux}"
fi

if ! command -v git >/dev/null 2>&1; then
  echo "==> Installing git"
  run_step sudo apt-get update
  run_step sudo apt-get install -y git
fi

if [[ -d "$INSTALL_DIR/.git" ]]; then
  echo "==> Updating existing checkout in $INSTALL_DIR ($GIT_REF)"
  run_step git -C "$INSTALL_DIR" fetch --depth 1 origin "$GIT_REF"
  run_step git -C "$INSTALL_DIR" checkout FETCH_HEAD
else
  echo "==> Cloning $REPO_URL ($GIT_REF) into $INSTALL_DIR"
  run_step mkdir -p "$(dirname "$INSTALL_DIR")"
  run_step git clone --depth 1 --branch "$GIT_REF" "$REPO_URL" "$INSTALL_DIR"
fi

INSTALL_ARGS=()
if [[ "$INSTALL_SYS_DEPS" -eq 1 ]]; then
  INSTALL_ARGS+=(--install-sys-deps)
fi

echo "==> Running scripts/install.sh ${INSTALL_ARGS[*]}"
run_step bash "$INSTALL_DIR/scripts/install.sh" "${INSTALL_ARGS[@]}"

SKYDIVE_BIN="$INSTALL_DIR/.venv/bin/skydive"
if [[ "$SETUP_WAYLAND" -eq 1 ]]; then
  echo "==> Configuring GNOME Wayland support"
  run_step "$SKYDIVE_BIN" setup wayland
fi
if [[ "$SETUP_GPU" -eq 1 ]]; then
  echo "==> Configuring NVIDIA GPU acceleration"
  run_step "$SKYDIVE_BIN" setup gpu
fi

echo ""
echo "==> Done! Try:"
echo "    $SKYDIVE_BIN doctor"
echo "    $SKYDIVE_BIN sandbox"
echo "    $SKYDIVE_BIN gui"
