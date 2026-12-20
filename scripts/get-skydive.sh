#!/usr/bin/env bash
# Skydive Ubuntu is now TuxDive. This keeps old install commands working: it runs get-tuxdive.sh.
set -euo pipefail

script="$(curl -fsSL https://raw.githubusercontent.com/NeelParekh17/TuxDive/master/scripts/get-tuxdive.sh)"
exec bash -c "$script" get-tuxdive.sh "$@"
