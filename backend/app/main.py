"""FastAPI application exposing LogicArb Proof-Carrying Financial Agent endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .agents import discover_logical_relations, verify_resolution_rules_adversarially
from .curated_scenarios import build_curated_scenarios
from .logic_graph import build_logic_graph_and_states
from .optimizer import solve_arbitrage_lp
from .polymarket import fetch_live_event_clusters
from .risk_engine import PaperTradingLedger, build_proof_certificate, evaluate_authority
from .schemas import (
    CalculatorRequest,
    LogicEdge,
    MarketInfo,
    OpportunityCluster,
    OrderbookLevel,
    PaperTradeRecord,
    VerificationResult,
)

app = FastAPI(
    title="LogicArb API",
    description="A Proof-Carrying Financial Agent for Logical Arbitrage in Prediction Markets",
    version="0.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

ledger = PaperTradingLedger()
_live_cache: List[OpportunityCluster] = []
_curated_cache: List[OpportunityCluster] = build_curated_scenarios()

for _c in _curated_cache:
    if _c.authority.decision in ("AUTO_EXECUTE", "REJECTED"):
        ledger.record_cluster_action(_c)


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "service": "LogicArb Proof-Carrying Agent API",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "curated_count": len(_curated_cache),
        "live_cached_count": len(_live_cache),
    }


@app.get("/api/opportunities")
async def get_opportunities() -> Dict[str, List[OpportunityCluster]]:
    return {"opportunities": _live_cache + _curated_cache}


@app.post("/api/scan-live")
async def scan_live_polymarket(
    max_events: int = 2,
    budget: float = 100.0,
    fee_per_leg: float = 0.01,
) -> Dict[str, List[OpportunityCluster]]:
    """
    Full live pipeline: Polymarket Gamma (full rules) + CLOB (exact levels)
    -> Gemini Discovery -> Gemini Adversarial Verifier -> Z3 -> SciPy Per-Level LP -> Authority Gate.
    If Verifier flags INCOMPATIBLE, rejected edges are removed before final LP solve.
    """
    raw_clusters = await fetch_live_event_clusters(max_events=max_events, max_markets_per_event=4)
    results: List[OpportunityCluster] = []

    for cluster_id, title, markets in raw_clusters:
        edges = await discover_logical_relations(markets)
        verification = await verify_resolution_rules_adversarially(markets, edges)

        if verification.ambiguity == "INCOMPATIBLE":
            # Compute unverified headline profit before deleting broken edges
            _, aug_unverified, u_feas, u_infeas = build_logic_graph_and_states(markets, edges)
            naive_opt = solve_arbitrage_lp(markets, u_feas, u_infeas, budget=budget, fee_per_leg=fee_per_leg)
            for e in aug_unverified:
                e.rejected = True
            # Re-solve with broken edges removed
            is_consistent, _, feas, infeas = build_logic_graph_and_states(markets, [])
            optimization = solve_arbitrage_lp(
                markets=markets,
                feasible_states=feas,
                infeasible_states=infeas,
                budget=budget,
                fee_per_leg=fee_per_leg,
                unverified_headline_profit=naive_opt.guaranteed_min_profit,
            )
            final_edges = aug_unverified
        else:
            is_consistent, final_edges, feas, infeas = build_logic_graph_and_states(markets, edges)
            optimization = solve_arbitrage_lp(
                markets=markets,
                feasible_states=feas,
                infeasible_states=infeas,
                budget=budget,
                fee_per_leg=fee_per_leg,
            )

        authority = evaluate_authority(
            verification=verification,
            optimization=optimization,
            is_graph_consistent=is_consistent,
        )
        cert = build_proof_certificate(final_edges, verification, optimization, authority)
        cluster = OpportunityCluster(
            cluster_id=cluster_id,
            title=f"[LIVE] {title}",
            source="live",
            fetched_at=datetime.now(timezone.utc).isoformat(),
            markets=markets,
            edges=final_edges,
            verification=verification,
            optimization=optimization,
            authority=authority,
            proof_certificate=cert,
        )
        results.append(cluster)
        if authority.decision in ("AUTO_EXECUTE", "REJECTED"):
            ledger.record_cluster_action(cluster)

    _live_cache.clear()
    _live_cache.extend(results)
    return {"opportunities": results}


@app.post("/api/calculator")
async def run_calculator(req: CalculatorRequest) -> OpportunityCluster:
    """Interactive stress-test sandbox returning BOTH fixed-unit spread (can be negative) and LP t* (>= 0)."""
    mkt_a = MarketInfo(
        id="mkt_a",
        question=req.market_a_question,
        yes_ask=req.market_a_yes_ask,
        no_ask=req.market_a_no_ask,
        yes_liquidity=req.market_a_liquidity,
        no_liquidity=req.market_a_liquidity,
        yes_asks=[OrderbookLevel(price=req.market_a_yes_ask, size=req.market_a_liquidity)],
        no_asks=[OrderbookLevel(price=req.market_a_no_ask, size=req.market_a_liquidity)],
        rules_text=req.rules_a or "Standard FOMC / official resolution criteria.",
    )
    mkt_b = MarketInfo(
        id="mkt_b",
        question=req.market_b_question,
        yes_ask=req.market_b_yes_ask,
        no_ask=req.market_b_no_ask,
        yes_liquidity=req.market_b_liquidity,
        no_liquidity=req.market_b_liquidity,
        yes_asks=[OrderbookLevel(price=req.market_b_yes_ask, size=req.market_b_liquidity)],
        no_asks=[OrderbookLevel(price=req.market_b_no_ask, size=req.market_b_liquidity)],
        rules_text=req.rules_b or "Standard FOMC / official resolution criteria.",
    )
    markets = [mkt_a, mkt_b]
    src, dst = ("mkt_b", "mkt_a") if req.source_is_b else ("mkt_a", "mkt_b")
    edges = [
        LogicEdge(
            source=src,
            target=dst,
            relation=req.relation,
            inferred_by="MANUAL",
            confidence=1.0,
            reasoning=f"Interactive sandbox constraint: {src} {req.relation} {dst}.",
        )
    ]

    # Fixed 1-unit naive spread profit (can be negative when market is efficiently priced!)
    if req.relation == "IMPLIES":
        # If B => A: buy A YES + B NO; if A => B: buy B YES + A NO
        unit_cost = (
            (req.market_a_yes_ask + req.market_b_no_ask + 2 * req.fee_per_leg)
            if req.source_is_b
            else (req.market_b_yes_ask + req.market_a_no_ask + 2 * req.fee_per_leg)
        )
        fixed_unit_profit = round(1.0 - unit_cost, 4)
    elif req.relation == "MUTUALLY_EXCLUSIVE":
        unit_cost = req.market_a_no_ask + req.market_b_no_ask + 2 * req.fee_per_leg
        fixed_unit_profit = round(1.0 - unit_cost, 4)
    else:
        fixed_unit_profit = None

    if req.run_llm_verifier and (req.rules_a or req.rules_b):
        verification = await verify_resolution_rules_adversarially(markets, edges)
    else:
        verification = VerificationResult(
            passed=True,
            ambiguity="CLEAR",
            resolution_rules_compatible=True,
            counterexample=None,
            verifier_notes="Sandbox mode: resolution rules assumed CLEAR unless LLM Red-Team toggle is enabled.",
        )

    if verification.ambiguity == "INCOMPATIBLE":
        _, aug_unverified, u_feas, u_infeas = build_logic_graph_and_states(markets, edges)
        naive_opt = solve_arbitrage_lp(markets, u_feas, u_infeas, budget=req.budget, fee_per_leg=req.fee_per_leg)
        for e in aug_unverified:
            e.rejected = True
        is_consistent, _, feas, infeas = build_logic_graph_and_states(markets, [])
        optimization = solve_arbitrage_lp(
            markets=markets,
            feasible_states=feas,
            infeasible_states=infeas,
            budget=req.budget,
            fee_per_leg=req.fee_per_leg,
            unverified_headline_profit=naive_opt.guaranteed_min_profit,
            fixed_unit_spread_profit=fixed_unit_profit,
        )
        final_edges = aug_unverified
    else:
        is_consistent, final_edges, feas, infeas = build_logic_graph_and_states(markets, edges)
        optimization = solve_arbitrage_lp(
            markets=markets,
            feasible_states=feas,
            infeasible_states=infeas,
            budget=req.budget,
            fee_per_leg=req.fee_per_leg,
            fixed_unit_spread_profit=fixed_unit_profit,
        )

    authority = evaluate_authority(
        verification=verification,
        optimization=optimization,
        is_graph_consistent=is_consistent,
        simulated_multi_leg_flag=req.simulated_multi_leg_flag,
    )
    cert = build_proof_certificate(final_edges, verification, optimization, authority)

    return OpportunityCluster(
        cluster_id="interactive_sandbox",
        title="Interactive Arbitrage & Trust Calculator",
        source="curated",
        fetched_at=datetime.now(timezone.utc).isoformat(),
        markets=markets,
        edges=final_edges,
        verification=verification,
        optimization=optimization,
        authority=authority,
        proof_certificate=cert,
    )


@app.get("/api/audit-log")
@app.get("/api/ledger")
async def get_audit_log() -> Dict[str, List[PaperTradeRecord]]:
    return {"records": ledger.list_records()}


@app.post("/api/approve/{cluster_id}")
async def approve_medium_risk_trade(cluster_id: str) -> PaperTradeRecord:
    """Human-in-the-loop approval endpoint for MEDIUM risk trades."""
    pool = _live_cache + _curated_cache
    target = next((c for c in pool if c.cluster_id == cluster_id), None)
    if not target:
        raise HTTPException(status_code=404, detail=f"Cluster '{cluster_id}' not found.")
    if target.authority.decision == "REJECTED":
        raise HTTPException(
            status_code=400,
            detail="Cannot override a HIGH-RISK REJECTED trade blocked by the Adversarial Verifier.",
        )
    return ledger.record_cluster_action(target, approved_by="HUMAN_APPROVE", override_decision="APPROVED_PAPER_FILL")


@app.post("/api/reject/{cluster_id}")
async def reject_trade(cluster_id: str) -> PaperTradeRecord:
    """Human-in-the-loop rejection endpoint."""
    pool = _live_cache + _curated_cache
    target = next((c for c in pool if c.cluster_id == cluster_id), None)
    if not target:
        raise HTTPException(status_code=404, detail=f"Cluster '{cluster_id}' not found.")
    return ledger.record_cluster_action(target, approved_by="HUMAN_REJECT", override_decision="HUMAN_REJECTED")
