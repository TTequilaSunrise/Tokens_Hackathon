#!/usr/bin/env python3
"""
Continuous prospective forward scanner loop for LogicArb.
Reuses SHA-256 disk LLM cache (backend/cache/llm_cache.json) so repeated sweeps
refresh live Polymarket L2 CLOB orderbooks and re-solve Z3 + SciPy LP at ~0 LLM cost.

Usage:
  python3 backend/run_forward_loop.py --interval-minutes 15 --runs 16
"""

from __future__ import annotations

import argparse
import asyncio
import time
from datetime import datetime, timezone

from run_ablation import main as run_single_sweep


async def run_loop(interval_minutes: float, runs: int) -> None:
    for i in range(1, runs + 1):
        print(f"\n[{datetime.now(timezone.utc).isoformat()}] Forward Sweep {i}/{runs}")
        try:
            await run_single_sweep()
        except Exception as exc:
            print(f"[WARN] Sweep {i} encountered error (will retry next cycle): {exc}")
        if i < runs:
            sleep_sec = max(10, int(interval_minutes * 60))
            print(f"Sleeping {interval_minutes} min ({sleep_sec}s) before next sweep...")
            time.sleep(sleep_sec)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LogicArb Prospective Forward Scanner Loop")
    parser.add_argument("--interval-minutes", type=float, default=15.0, help="Minutes between live CLOB sweeps")
    parser.add_argument("--runs", type=int, default=12, help="Total number of sweeps to run")
    args = parser.parse_args()
    asyncio.run(run_loop(args.interval_minutes, args.runs))
