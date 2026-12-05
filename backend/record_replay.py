#!/usr/bin/env python3
"""Records live Polymarket data once, online, so the demo can later run fully offline.

    python backend/record_replay.py --events 8 --minutes 12 --interval 15

Writes backend/replay/clusters.json (static facts + verified edges + verifier verdict) and
backend/replay/frames.jsonl (one ask-ladder frame per round and cluster). Needs the network and,
for relation discovery and verification, GEMINI_API_KEY (answers are cached by the agents).
Re-running overwrites the previous recording.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents import discover_logical_relations, verify_resolution_rules_adversarially  # noqa: E402
from app.logic_graph import filter_deterministic_edge_errors  # noqa: E402
from app.polymarket import fetch_live_event_clusters  # noqa: E402
from app.replay import CLUSTERS_PATH, FRAMES_PATH, REPLAY_DIR  # noqa: E402

STATIC_MARKET_FIELDS = (
    "id", "question", "resolution_source", "end_date", "rules_text", "slug",
    "neg_risk", "fees_enabled", "fee_rate", "fee_exponent",
)


def ladder(levels) -> List[List[float]]:
    return [[round(l.price, 5), round(l.size, 2)] for l in levels]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=8)
    ap.add_argument("--markets-per-event", type=int, default=4)
    ap.add_argument("--minutes", type=float, default=12.0)
    ap.add_argument("--interval", type=float, default=15.0, help="seconds between rounds")
    args = ap.parse_args()

    REPLAY_DIR.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    first = await fetch_live_event_clusters(
        max_events=args.events, max_markets_per_event=args.markets_per_event, gamma_limit=60
    )
    first_fetch_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    if not first:
        raise SystemExit("No live clusters fetched. Is the network up?")
    print(f"Fetched {len(first)} clusters. Running discovery + adversarial verification once each...")

    meta: Dict[str, Any] = {}
    for cid, title, markets in first:
        raw = await discover_logical_relations(markets)
        clean, det_rej = filter_deterministic_edge_errors(markets, raw)
        verification, verified_edges = await verify_resolution_rules_adversarially(markets, clean + det_rej)
        meta[cid] = {
            "title": title,
            "markets": [{k: getattr(m, k) for k in STATIC_MARKET_FIELDS} for m in markets],
            "edges": [e.model_dump() for e in verified_edges],
            "verification": verification.model_dump(),
        }
        print(f"  {cid[:48]:48s} markets={len(markets)} edges={len(verified_edges)} ambiguity={verification.ambiguity}")

    CLUSTERS_PATH.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    def frames_from(clusters, rnd: int, fetch_ms: float) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        now = datetime.now(timezone.utc).isoformat()
        for cid, _title, markets in clusters:
            if cid not in meta:
                continue
            by_slug = {m.slug: m for m in markets}
            wanted = [m["slug"] for m in meta[cid]["markets"]]
            if any(s not in by_slug for s in wanted):
                continue  # a market dropped out of this fetch; skip rather than mix ids
            out.append(
                {
                    "round": rnd,
                    "recorded_at": now,
                    "cluster_id": cid,
                    "asks": {
                        s: {"yes": ladder(by_slug[s].yes_asks), "no": ladder(by_slug[s].no_asks)} for s in wanted
                    },
                }
            )
        return out

    total = 0
    deadline = time.monotonic() + args.minutes * 60.0
    rnd = 0
    with FRAMES_PATH.open("w", encoding="utf-8") as fh:
        pending = frames_from(first, rnd, first_fetch_ms)
        while True:
            for fr in pending:
                fh.write(json.dumps(fr) + "\n")
            fh.flush()
            total += len(pending)
            print(f"  round {rnd}: {len(pending)} frames (total {total})", flush=True)
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(args.interval)
            rnd += 1
            t = time.perf_counter()
            try:
                fresh = await fetch_live_event_clusters(
                    max_events=args.events, max_markets_per_event=args.markets_per_event, gamma_limit=60
                )
            except Exception as exc:  # keep recording through a transient network error
                print(f"  round {rnd}: fetch failed ({exc}); skipping")
                pending = []
                continue
            pending = frames_from(fresh, rnd, round((time.perf_counter() - t) * 1000.0, 1))

    print(f"Done. {total} frames over {rnd + 1} rounds -> {FRAMES_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
