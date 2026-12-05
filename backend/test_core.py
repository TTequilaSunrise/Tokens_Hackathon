#!/usr/bin/env python3
"""Deterministic unit & regression tests for LogicArb core math, Z3 logic, guardrails, and authority gate."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.curated_scenarios import build_curated_scenarios  # noqa: E402
from app.logic_graph import build_logic_graph_and_states, filter_deterministic_edge_errors  # noqa: E402
from app.optimizer import solve_arbitrage_lp  # noqa: E402
from app.risk_engine import evaluate_authority  # noqa: E402
from app.schemas import LogicEdge, MarketInfo, OrderbookLevel, VerificationResult  # noqa: E402


def test_exact_implication_lp_and_budget_with_fees() -> None:
    """B => A with A_yes=0.40, B_no=0.45, fee=0.01 -> eff cost 0.87/pair, $100 budget -> 114.94 shares, t*=$14.94."""
    ma = MarketInfo(id="a", question="Cut >=25bp?", yes_ask=0.40, no_ask=0.62, yes_liquidity=500, no_liquidity=500)
    mb = MarketInfo(id="b", question="Cut >=50bp?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500)
    edges = [LogicEdge(source="b", target="a", relation="IMPLIES")]

    ok, _, feas, infeas = build_logic_graph_and_states([ma, mb], edges)
    assert ok is True
    assert len(feas) == 3 and len(infeas) == 1

    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_per_leg=0.01)
    assert abs(opt.total_cost - 100.0) < 0.05
    assert abs(opt.guaranteed_min_profit - 14.94) < 0.02
    assert abs(opt.roi_pct - 14.94) < 0.02
    assert len(opt.legs) == 2


def test_arbitrage_free_market_yields_t_star_zero() -> None:
    """When eff_cost >= 1.00, LP must return t* == 0.00 and x* == 0 (NO_TRADE), never negative t*."""
    ma = MarketInfo(id="a", question="Cut >=25bp?", yes_ask=0.62, no_ask=0.40, yes_liquidity=500, no_liquidity=500)
    mb = MarketInfo(id="b", question="Cut >=50bp?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500)
    edges = [LogicEdge(source="b", target="a", relation="IMPLIES")]

    ok, _, feas, infeas = build_logic_graph_and_states([ma, mb], edges)
    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_per_leg=0.01)
    assert opt.guaranteed_min_profit == 0.0
    assert opt.total_cost == 0.0
    assert opt.legs == []

    ver = VerificationResult(passed=True, ambiguity="CLEAR", resolution_rules_compatible=True)
    auth = evaluate_authority(ver, opt, is_graph_consistent=ok)
    assert auth.decision == "NO_TRADE"


def test_per_level_orderbook_walk_and_liquidity_cap() -> None:
    """Multi-level LP walks L0 (25 @ 0.41) + L1 (20 @ 0.44), stops at 45 shares -> cost $40.65, t*=$4.35."""
    scenarios = {c.cluster_id: c for c in build_curated_scenarios()}
    s3 = scenarios["curated_mutual_exclusion_thin_book"]
    assert s3.authority.decision == "HUMAN_APPROVAL"
    assert abs(s3.optimization.total_cost - 40.65) < 0.02
    assert abs(s3.optimization.guaranteed_min_profit - 4.35) < 0.02
    assert any(l.liquidity_capped for l in s3.optimization.legs)
    assert s3.optimization.annualized_roi_pct is not None and s3.optimization.annualized_roi_pct < 200.0


def test_deterministic_temporal_guardrail_blocks_reversed_implication() -> None:
    """Later deadline (Mar 2027) CANNOT imply earlier deadline (Dec 2026); guardrail must reject it."""
    m1 = MarketInfo(id="m1", question="Kraken IPO by December 31, 2026?", yes_ask=0.05, no_ask=0.96, yes_liquidity=100, no_liquidity=100)
    m2 = MarketInfo(id="m2", question="Kraken IPO by March 31, 2027?", yes_ask=0.10, no_ask=0.91, yes_liquidity=100, no_liquidity=100)
    bad_edge = LogicEdge(source="m2", target="m1", relation="IMPLIES")
    good_edge = LogicEdge(source="m1", target="m2", relation="IMPLIES")

    accepted, rejected = filter_deterministic_edge_errors([m1, m2], [bad_edge, good_edge])
    assert len(accepted) == 1 and accepted[0].source == "m1"
    assert len(rejected) == 1 and rejected[0].source == "m2" and rejected[0].rejected is True


def test_z3_detects_contradictory_logic_graph() -> None:
    """Contradictory constraints (EQUIVALENT + COMPLEMENTARY) must return is_consistent=False -> REJECTED."""
    m1 = MarketInfo(id="m1", question="Event A?", yes_ask=0.5, no_ask=0.5, yes_liquidity=100, no_liquidity=100)
    m2 = MarketInfo(id="m2", question="Event B?", yes_ask=0.5, no_ask=0.5, yes_liquidity=100, no_liquidity=100)
    edges = [
        LogicEdge(source="m1", target="m2", relation="EQUIVALENT"),
        LogicEdge(source="m1", target="m2", relation="COMPLEMENTARY"),
    ]
    ok, _, feas, _ = build_logic_graph_and_states([m1, m2], edges)
    assert ok is False
    assert feas == []

    ver = VerificationResult(passed=True, ambiguity="CLEAR", resolution_rules_compatible=True)
    opt = solve_arbitrage_lp([m1, m2], feas, [], budget=100.0)
    auth = evaluate_authority(ver, opt, is_graph_consistent=ok)
    assert auth.decision == "REJECTED"
    assert "Z3_LOGIC_CONTRADICTION" in auth.flags


def test_demo2_counterexample_deletes_edge_and_collapses_profit() -> None:
    """Demo 2 must show unverified headline +$16.28 collapsing to $0.00 after broken edge deletion."""
    scenarios = {c.cluster_id: c for c in build_curated_scenarios()}
    s2 = scenarios["curated_adversarial_trap"]
    assert s2.authority.decision == "REJECTED"
    assert s2.verification.ambiguity == "INCOMPATIBLE"
    assert s2.optimization.unverified_headline_profit == 16.28
    assert s2.optimization.guaranteed_min_profit == 0.0
    assert s2.optimization.feasible_state_count == 4
    assert s2.edges[0].rejected is True


def test_explicit_now_parameter_determinism() -> None:
    """Passing explicit `now` produces deterministic capital_lock_days."""
    ma = MarketInfo(id="a", question="A?", yes_ask=0.40, no_ask=0.62, yes_liquidity=500, no_liquidity=500, end_date="2027-01-05T00:00:00Z")
    mb = MarketInfo(id="b", question="B?", yes_ask=0.56, no_ask=0.45, yes_liquidity=500, no_liquidity=500, end_date="2027-01-05T00:00:00Z")
    fixed_now = datetime(2026, 12, 5, 0, 0, 0, tzinfo=timezone.utc)
    _, _, feas, infeas = build_logic_graph_and_states([ma, mb], [LogicEdge(source="b", target="a", relation="IMPLIES")])
    opt = solve_arbitrage_lp([ma, mb], feas, infeas, budget=100.0, fee_per_leg=0.01, now=fixed_now)
    assert opt.capital_lock_days == 31


if __name__ == "__main__":
    tests = [
        test_exact_implication_lp_and_budget_with_fees,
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
