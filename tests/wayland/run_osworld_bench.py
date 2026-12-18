"""Run the live OSWorld-format 20-task Ubuntu desktop benchmark inside headless GNOME Shell 46 Wayland.

Usage:
  SKYDIVE_EXT=src/skydive/ubuntu/gnome_extension/skydive@skydive-ubuntu \
      tests/wayland/run.sh .venv/bin/python tests/wayland/run_osworld_bench.py \
      --provider chatgpt:default --out /tmp/bench_chatgpt.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from skydive.osworld_eval import DEFAULT_SUITE_PATH, run_suite_async
from skydive.ubuntu.portal import shared_session

APPROVE = """
import gi, sys, time
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi
def find(n, role, name):
    if n is None: return None
    if n.get_role_name() == role and name in (n.get_name() or ''): return n
    for i in range(n.get_child_count()):
        if hit := find(n.get_child_at_index(i), role, name): return hit
def press(role, name):
    for _ in range(60):
        d = Atspi.get_desktop(0)
        for i in range(d.get_child_count()):
            a = d.get_child_at_index(i)
            if a and 'portal-gnome' in (a.get_name() or '') and (n := find(a, role, name)):
                states = n.get_state_set()
                on = states.contains(Atspi.StateType.CHECKED) or states.contains(Atspi.StateType.PRESSED)
                if role == 'push button' or not on:
                    acts = n.get_action_iface()
                    if acts and acts.get_n_actions():
                        acts.do_action(0)
                time.sleep(0.4); return True
        time.sleep(0.25)
for want in sys.argv[1:]:
    press(*want.split('|'))
"""


def _warm_wayland_portal() -> None:
    approver = subprocess.Popen(
        [
            "/usr/bin/python3",
            "-c",
            APPROVE,
            "toggle button|MetaVendor",
            "check box|Allow Remote Interaction",
            "check box|_Remember",
            "push button|Share",
        ]
    )
    try:
        img, *_ = shared_session().grab()
        assert img.width > 0
        approver.wait(timeout=15)
        time.sleep(0.3)
    finally:
        if approver.poll() is None:
            approver.terminate()


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="chatgpt:default")
    ap.add_argument("--suite", default=str(DEFAULT_SUITE_PATH))
    ap.add_argument("--category", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    ap.add_argument("--real-home", default="")
    args = ap.parse_args()

    if args.real_home:
        rh = Path(args.real_home)
        cur_h = Path.home()
        if rh.is_dir() and rh.resolve() != cur_h.resolve():
            for sub in (".codex", ".gemini"):
                src = rh / sub
                dst = cur_h / sub
                if src.exists() and not dst.exists():
                    dst.symlink_to(src)
            if (rh / ".codex").is_dir():
                os.environ.setdefault("CODEX_HOME", str(rh / ".codex"))
            # Ensure ~/.local/bin stays reachable
            local_bin = str(rh / ".local/bin")
            if local_bin not in os.environ.get("PATH", ""):
                os.environ["PATH"] = f"{local_bin}:{os.environ.get('PATH', '')}"

    print(f"==> Warming headless GNOME Shell 46 Wayland portal session for {args.provider}...", flush=True)
    _warm_wayland_portal()
    print("==> Portal session ready. Starting live evaluation...", flush=True)

    cats = {c.strip().lower() for c in args.category.split(",") if c.strip()} or None

    def _prog(idx: int, total: int, r) -> None:
        tag = "PASS" if r.passed else "FAIL"
        print(
            f"  [{idx:02d}/{total:02d}] [{tag}] {r.id:24s} ({r.category:9s}, {r.turns}t, {r.ms:6.0f}ms) | {r.eval_detail[:90]}",
            flush=True,
        )

    rep = await run_suite_async(
        suite_path=Path(args.suite),
        provider_spec=args.provider,
        categories=cats,
        limit=args.limit,
        progress_cb=_prog,
    )
    data = rep.to_dict()
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(
        f"\n==> RESULT {rep.suite} [{rep.provider}]: {rep.passed}/{rep.total} ({rep.pass_rate_pct}%) "
        f"| median {rep.median_ms:.0f} ms | median {rep.median_turns} turns",
        flush=True,
    )
    for cat, st in sorted(rep.by_category.items()):
        print(f"    {cat:12s}: {st['passed']}/{st['total']} ({st['pass_rate_pct']}%)", flush=True)
    shared_session().close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
