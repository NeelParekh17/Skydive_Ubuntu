#!/usr/bin/env bash
# Prepare local release artifacts under dist/ (wheel, sdist, .deb, SHA256SUMS).
# Never publishes, tags, or pushes anything automatically.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

mkdir -p dist
rm -f dist/SHA256SUMS

echo "==> Building Python wheel and sdist"
if .venv/bin/python -m build --version >/dev/null 2>&1; then
  .venv/bin/python -m build --outdir dist
elif command -v uv >/dev/null 2>&1; then
  uv build --out-dir dist
else
  echo "Skipping wheel/sdist (install 'build' or 'uv' to emit Python dists)."
fi

if command -v dpkg-deb >/dev/null 2>&1 && command -v fakeroot >/dev/null 2>&1; then
  echo "==> Building Ubuntu .deb package"
  bash scripts/build-deb.sh
fi

echo "==> Generating CycloneDX 1.5 SBOM"
PY_BIN=".venv/bin/python"
[[ -x "$PY_BIN" ]] || PY_BIN="python3"
"$PY_BIN" scripts/generate-sbom.py

(cd dist && sha256sum * > SHA256SUMS)
echo ""
echo "==> Release artifacts prepared locally in dist/:"
cat dist/SHA256SUMS
