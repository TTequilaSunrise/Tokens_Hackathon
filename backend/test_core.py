#!/usr/bin/env python3
"""Deterministic unit & regression tests for LogicArb core math (Polymarket official fee formula), Z3, and authority gate."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.curated_scenarios import build_curated_scenarios  # noqa: E402
from app.logic_graph import build_logic_graph_and_states, filter_deterministic_edge_errors  # noqa: E402
from app.optimizer import polymarket_taker_fee_per_share, solve_arbitrage_lp  # noqa: E402
from app.risk_engine import evaluate_authority  # noqa: E402
from app.schemas import LogicEdge, MarketInfo, VerificationResult  # noqa: E402


def test_official_polymarket_fee_three_tiers() -> None:
    """
    Verifies official Polymarket formula fee = C * rate * p * (1 - p) on A_yes=0.40, B_no=0.45, budget=$100:
      - rate=0.00 (Geopolitics)          -> cost=0.85000 -> t* = $17.65
      - rate=0.01 (Economics / Crypto)   -> cost=0.85488 -> t* = $16.98
      - rate=0.05 (Finance / Tech / Pol) -> cost=0.87438 -> t* = $14.37
    """
    assert polymarket_taker_fee_per_share(0.50, 0.05) == 0.0125
    assert polymarket_taker_fee_per_share(0.05, 0.05) == 0.00238  # 100 shares -> $0.24 per official docs

    ma = MarketInfo(id="a", question="Cut >=25bp?", yes_ask=0.40, no_ask=0.62, yes_liquidity=500, no_liquidity=500)
    mb = MarketInfo(id="b", question="Cut >=50bp?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500)
    ok, _, feas, infeas = build_logic_graph_and_states([ma, mb], [LogicEdge(source="b", target="a", relation="IMPLIES")])
    assert ok is True and len(feas) == 3 and len(infeas) == 1

    opt_00 = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_rate_override=0.00)
    opt_01 = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_rate_override=0.01)
    opt_05 = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_rate_override=0.05)

    assert abs(opt_00.guaranteed_min_profit - 17.65) < 0.02
    assert abs(opt_01.guaranteed_min_profit - 16.98) < 0.02
    assert abs(opt_05.guaranteed_min_profit - 14.37) < 0.02
    assert opt_00.guaranteed_min_profit > opt_01.guaranteed_min_profit > opt_05.guaranteed_min_profit


def test_fees_enabled_false_overrides_to_zero() -> None:
    """When market metadata has fees_enabled=False (e.g. Geopolitics), LP must charge 0 fee."""
    ma = MarketInfo(id="a", question="A?", yes_ask=0.40, no_ask=0.62, yes_liquidity=500, no_liquidity=500, fees_enabled=False, fee_rate=0.05)
    mb = MarketInfo(id="b", question="B?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500, fees_enabled=False, fee_rate=0.05)
    _, _, feas, infeas = build_logic_graph_and_states([ma, mb], [LogicEdge(source="b", target="a", relation="IMPLIES")])
    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0)
    assert opt.fee_rate == 0.0
    assert abs(opt.guaranteed_min_profit - 17.65) < 0.02


def test_arbitrage_free_market_yields_t_star_zero() -> None:
    """When effective cost >= 1.00, LP must return t* == 0.00 and x* == 0 (NO_TRADE), never negative t*."""
    ma = MarketInfo(id="a", question="A?", yes_ask=0.62, no_ask=0.40, yes_liquidity=500, no_liquidity=500)
    mb = MarketInfo(id="b", question="B?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500)
    ok, _, feas, infeas = build_logic_graph_and_states([ma, mb], [LogicEdge(source="b", target="a", relation="IMPLIES")])
    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_rate_override=0.05)
    assert opt.guaranteed_min_profit == 0.0
    assert opt.total_cost == 0.0
    assert opt.legs == []

    ver = VerificationResult(passed=True, ambiguity="CLEAR", resolution_rules_compatible=True)
    assert evaluate_authority(ver, opt, is_graph_consistent=ok).decision == "NO_TRADE"


def test_per_level_orderbook_walk_and_liquidity_cap() -> None:
    """Demo 3 (rate=0.05): walks L0 (25 @ 0.41) + L1 (20 @ 0.44), stops at 45 shares -> HUMAN_APPROVAL."""
    scenarios = {c.cluster_id: c for c in build_curated_scenarios()}
    s3 = scenarios["curated_mutual_exclusion_thin_book"]
    assert s3.authority.decision == "HUMAN_APPROVAL"
    assert any(l.liquidity_capped for l in s3.optimization.legs)
    assert s3.optimization.guaranteed_min_profit > 4.0
    assert s3.optimization.total_cost < 42.0


def test_deterministic_temporal_guardrail_blocks_reversed_implication() -> None:
    """Later deadline (Mar 2027) CANNOT imply earlier deadline (Dec 2026); guardrail must reject it."""
    m1 = MarketInfo(id="m1", question="Kraken IPO by December 31, 2026?", yes_ask=0.05, no_ask=0.96, yes_liquidity=100, no_liquidity=100)
    m2 = MarketInfo(id="m2", question="Kraken IPO by March 31, 2027?", yes_ask=0.10, no_ask=0.91, yes_liquidity=100, no_liquidity=100)
    accepted, rejected = filter_deterministic_edge_errors(
        [m1, m2],
        [LogicEdge(source="m2", target="m1", relation="IMPLIES"), LogicEdge(source="m1", target="m2", relation="IMPLIES")],
    )
    assert len(accepted) == 1 and accepted[0].source == "m1"
    assert len(rejected) == 1 and rejected[0].source == "m2" and rejected[0].rejected is True


def test_z3_detects_contradictory_logic_graph() -> None:
    """Contradictory constraints (EQUIVALENT + COMPLEMENTARY) must return is_consistent=False -> REJECTED."""
    m1 = MarketInfo(id="m1", question="A?", yes_ask=0.5, no_ask=0.5, yes_liquidity=100, no_liquidity=100)
    m2 = MarketInfo(id="m2", question="B?", yes_ask=0.5, no_ask=0.5, yes_liquidity=100, no_liquidity=100)
    ok, _, feas, _ = build_logic_graph_and_states(
        [m1, m2],
        [LogicEdge(source="m1", target="m2", relation="EQUIVALENT"), LogicEdge(source="m1", target="m2", relation="COMPLEMENTARY")],
    )
    assert ok is False and feas == []
    auth = evaluate_authority(VerificationResult(passed=True, ambiguity="CLEAR"), solve_arbitrage_lp([m1, m2], [], []), is_graph_consistent=ok)
    assert auth.decision == "REJECTED" and "Z3_LOGIC_CONTRADICTION" in auth.flags


def test_demo2_counterexample_deletes_edge_and_collapses_profit() -> None:
    """Demo 2 must show unverified headline profit collapsing to $0.00 after broken edge deletion."""
    scenarios = {c.cluster_id: c for c in build_curated_scenarios()}
    s2 = scenarios["curated_adversarial_trap"]
    assert s2.authority.decision == "REJECTED"
    assert s2.verification.ambiguity == "INCOMPATIBLE"
    assert s2.optimization.unverified_headline_profit is not None and s2.optimization.unverified_headline_profit > 15.0
    assert s2.optimization.guaranteed_min_profit == 0.0
    assert s2.optimization.feasible_state_count == 4
    assert s2.edges[0].rejected is True


def test_explicit_now_parameter_determinism() -> None:
    """Passing explicit `now` produces deterministic capital_lock_days."""
    ma = MarketInfo(id="a", question="A?", yes_ask=0.40, no_ask=0.62, yes_liquidity=500, no_liquidity=500, end_date="2027-01-05T00:00:00Z")
    mb = MarketInfo(id="b", question="B?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500, end_date="2027-01-05T00:00:00Z")
    fixed_now = datetime(2026, 12, 5, 0, 0, 0, tzinfo=timezone.utc)
    _, _, feas, infeas = build_logic_graph_and_states([ma, mb], [LogicEdge(source="b", target="a", relation="IMPLIES")])
    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, now=fixed_now)
    assert opt.capital_lock_days == 31


def test_replay_recomputes_decisions_from_recorded_asks() -> None:
    """Offline replay re-runs Z3 + LP + gate on every recorded frame; outputs are never stored."""
    import pytest

    from app import replay

    if not replay.has_recording():
        pytest.skip("no recording in backend/replay/")
    clusters_meta, frames = replay.load_recording()
    assert frames
    allowed = {"AUTO_EXECUTE", "HUMAN_APPROVAL", "REJECTED", "NO_TRADE"}
    for frame in frames[:40]:
        meta = clusters_meta[frame["cluster_id"]]
        cluster, _ms, markets = replay.evaluate_frame(meta, frame)
        again, _ms2, _ = replay.evaluate_frame(meta, frame)
        assert cluster.optimization.guaranteed_min_profit >= 0.0
        assert cluster.authority.decision in allowed
        assert cluster.source == "recorded"
        assert cluster.proof_certificate.certificate_hash == again.proof_certificate.certificate_hash
        for m in markets:
            recorded = frame["asks"][m.slug]
            assert [(l.price, l.size) for l in m.yes_asks] == [tuple(x) for x in recorded["yes"]]
            assert [(l.price, l.size) for l in m.no_asks] == [tuple(x) for x in recorded["no"]]


def test_replay_stream_is_labelled_and_offline() -> None:
    """The offline stream yields RECORDED ticks plus clearly labelled CURATED ones, with no network."""
    import asyncio
    import json

    import pytest

    from app import replay

    if not replay.has_recording():
        pytest.skip("no recording in backend/replay/")

    async def collect(n: int) -> list:
        seen = 0

        async def is_disconnected() -> bool:
            return seen >= n

        out = []
        async for chunk in replay.stream(is_disconnected, seconds_per_tick=0.0):
            out.append(json.loads(chunk[len("data: "):]))
            seen += 1
        return out

    ticks = asyncio.run(collect(60))
    assert len(ticks) == 60
    assert all(t["stream_type"] == "REPLAY_FRAME" for t in ticks)
    assert {t["source"] for t in ticks} == {"recorded", "curated"}
    assert all(t["source"] == "curated" for t in ticks if t["cluster_id"].startswith("curated_"))


def test_offline_flag_reads_environment(monkeypatch) -> None:
    from app import replay

    monkeypatch.setenv("LOGICARB_OFFLINE", "1")
    assert replay.is_offline() is True
    monkeypatch.setenv("LOGICARB_OFFLINE", "0")
    assert replay.is_offline() is False


if __name__ == "__main__":
    tests = [
        test_official_polymarket_fee_three_tiers,
        test_fees_enabled_false_overrides_to_zero,
        test_arbitrage_free_market_yields_t_star_zero,
        test_per_level_orderbook_walk_and_liquidity_cap,
        test_deterministic_temporal_guardrail_blocks_reversed_implication,
        test_z3_detects_contradictory_logic_graph,
        test_demo2_counterexample_deletes_edge_and_collapses_profit,
        test_explicit_now_parameter_determinism,
    ]
    for fn in tests:
        fn()
        print(f"[PASS] {fn.__name__}")
    print(f"\nALL {len(tests)} CORE UNIT TESTS PASSED.")
