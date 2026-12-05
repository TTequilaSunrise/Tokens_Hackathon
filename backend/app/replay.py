"""Offline replay of recorded Polymarket data.

A recording is made once, online, with `record_replay.py`:
  - backend/replay/clusters.json : static facts per cluster (questions, full rules text, fee schedule,
    the verified logic edges and the verifier verdict, so replay needs neither Gemini nor the network).
  - backend/replay/frames.jsonl  : one line per (round, cluster) with the recorded ask ladders.

Replay re-runs the deterministic pipeline (Z3, per-level LP, authority gate, proof certificate) on every
recorded frame. Only the inputs are recorded; the outputs are recomputed.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from .curated_scenarios import build_curated_scenarios
from .logic_graph import build_logic_graph_and_states, extract_market_deadline
from .optimizer import solve_arbitrage_lp
from .risk_engine import build_proof_certificate, evaluate_authority
from .schemas import (
    LogicEdge,
    MarketInfo,
    OpportunityCluster,
    OrderbookLevel,
    VerificationResult,
)

REPLAY_DIR = Path(__file__).resolve().parents[1] / "replay"
CLUSTERS_PATH = REPLAY_DIR / "clusters.json"
FRAMES_PATH = REPLAY_DIR / "frames.jsonl"


def is_offline() -> bool:
    return os.environ.get("LOGICARB_OFFLINE", "").strip().lower() in {"1", "true", "yes", "on"}


def has_recording() -> bool:
    return CLUSTERS_PATH.exists() and FRAMES_PATH.exists()


@lru_cache(maxsize=1)
def load_recording() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    clusters = json.loads(CLUSTERS_PATH.read_text(encoding="utf-8"))
    frames = [json.loads(line) for line in FRAMES_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    frames.sort(key=lambda f: (f["round"], f["cluster_id"]))
    return clusters, frames


def _levels(raw: List[List[float]]) -> List[OrderbookLevel]:
    return [OrderbookLevel(price=float(p), size=float(s)) for p, s in raw]


def markets_for_frame(meta: Dict[str, Any], frame: Dict[str, Any]) -> List[MarketInfo]:
    """Static market facts from the recording, with the ask ladders of this frame laid over them."""
    markets: List[MarketInfo] = []
    for m in meta["markets"]:
        asks = frame["asks"][m["slug"]]
        yes_lv, no_lv = _levels(asks["yes"]), _levels(asks["no"])
        base = dict(m)
        base.update(
            yes_asks=yes_lv,
            no_asks=no_lv,
            yes_ask=yes_lv[0].price if yes_lv else 1.0,
            no_ask=no_lv[0].price if no_lv else 1.0,
            yes_liquidity=sum(l.size for l in yes_lv),
            no_liquidity=sum(l.size for l in no_lv),
        )
        markets.append(MarketInfo.model_validate(base))
    return markets


def _recorded_at(frame: Dict[str, Any]) -> datetime:
    return datetime.fromisoformat(frame["recorded_at"])


def evaluate_frame(
    meta: Dict[str, Any], frame: Dict[str, Any], budget: float = 100.0
) -> Tuple[OpportunityCluster, float, List[MarketInfo]]:
    """Runs Z3, the per-level LP and the authority gate on one recorded frame. Returns (cluster, solve_ms, markets)."""
    markets = markets_for_frame(meta, frame)
    edges = [LogicEdge.model_validate(e) for e in meta["edges"]]
    verification = VerificationResult.model_validate(meta["verification"])

    t0 = time.perf_counter()
    ok, final_edges, feas, infeas = build_logic_graph_and_states(markets, edges)
    opt = solve_arbitrage_lp(markets, feas, infeas, budget=budget, now=_recorded_at(frame))
    auth = evaluate_authority(verification, opt, is_graph_consistent=ok)
    cert = build_proof_certificate(final_edges, verification, opt, auth)
    solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    cluster = OpportunityCluster(
        cluster_id=frame["cluster_id"],
        title=f"[RECORDED] {meta['title']}",
        source="recorded",
        fetched_at=frame["recorded_at"],
        markets=markets,
        edges=final_edges,
        verification=verification,
        optimization=opt,
        authority=auth,
        proof_certificate=cert,
    )
    return cluster, solve_ms, markets


def latest_clusters(budget: float = 100.0) -> List[OpportunityCluster]:
    """The most recent recorded frame of every cluster, run through the full deterministic pipeline."""
    clusters_meta, frames = load_recording()
    last: Dict[str, Dict[str, Any]] = {}
    for f in frames:
        last[f["cluster_id"]] = f
    return [evaluate_frame(clusters_meta[cid], f, budget)[0] for cid, f in last.items() if cid in clusters_meta]


def _best_spread_cost(markets: List[MarketInfo]) -> Optional[float]:
    dated = [(extract_market_deadline(m), m) for m in markets]
    dated = sorted([(d, m) for d, m in dated if d is not None], key=lambda x: x[0])
    best: Optional[float] = None
    for i in range(len(dated)):
        for j in range(i + 1, len(dated)):
            if dated[i][0] < dated[j][0]:
                cost = round(dated[i][1].no_ask + dated[j][1].yes_ask, 4)
                best = cost if best is None else min(best, cost)
    return best


def recorded_tick(meta: Dict[str, Any], frame: Dict[str, Any]) -> Dict[str, Any]:
    cluster, solve_ms, markets = evaluate_frame(meta, frame)
    return {
        "stream_type": "REPLAY_FRAME",
        "source": "recorded",
        "snapshot_at": frame["recorded_at"],
        "cluster_id": frame["cluster_id"],
        "title": meta["title"],
        "markets_count": len(markets),
        "min_spread_cost": _best_spread_cost(markets),
        "t_star": cluster.optimization.guaranteed_min_profit,
        "decision": cluster.authority.decision,
        "certificate_hash": cluster.proof_certificate.certificate_hash,
        # Only the compute that actually runs during replay. Network fetch time is not replayed.
        "latency_ms": {"z3_lp_gate_ms": solve_ms},
    }


def curated_ticks(at_iso: str) -> List[Dict[str, Any]]:
    """Labelled stress scenarios, interleaved so the board also shows act / ask / refuse. Not recorded data."""
    ticks: List[Dict[str, Any]] = []
    for c in build_curated_scenarios():
        ticks.append(
            {
                "stream_type": "REPLAY_FRAME",
                "source": "curated",
                "snapshot_at": at_iso,
                "cluster_id": c.cluster_id,
                "title": c.title,
                "markets_count": len(c.markets),
                "min_spread_cost": None,
                "t_star": c.optimization.guaranteed_min_profit,
                "decision": c.authority.decision,
                "certificate_hash": c.proof_certificate.certificate_hash,
            }
        )
    return ticks


async def stream(is_disconnected, seconds_per_tick: float = 1.5, include_curated: bool = True) -> AsyncIterator[str]:
    """Server-sent events built from the recording. Loops forever so a long demo never runs dry."""
    clusters_meta, frames = load_recording()
    rounds: Dict[int, List[Dict[str, Any]]] = {}
    for f in frames:
        rounds.setdefault(f["round"], []).append(f)

    if not rounds:
        return

    curated_idx = 0
    while True:
        for rnd in sorted(rounds):
            for frame in rounds[rnd]:
                meta = clusters_meta.get(frame["cluster_id"])
                if meta is None:
                    continue
                if await is_disconnected():
                    return
                yield f"data: {json.dumps(recorded_tick(meta, frame))}\n\n"
                await asyncio.sleep(seconds_per_tick)
            if include_curated and rounds[rnd]:
                ticks = curated_ticks(rounds[rnd][0]["recorded_at"])
                if ticks:
                    if await is_disconnected():
                        return
                    yield f"data: {json.dumps(ticks[curated_idx % len(ticks)])}\n\n"
                    curated_idx += 1
                    await asyncio.sleep(seconds_per_tick)
