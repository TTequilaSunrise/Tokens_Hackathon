"""FastAPI application exposing LogicArb Proof-Carrying Financial Agent endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .agents import discover_logical_relations, verify_resolution_rules_adversarially
from . import replay as replay_mod
from .curated_scenarios import build_curated_scenarios
from .logic_graph import build_logic_graph_and_states, filter_deterministic_edge_errors
from .optimizer import polymarket_taker_fee_per_share, solve_arbitrage_lp
from .polymarket import fetch_cross_event_semantic_clusters, fetch_live_event_clusters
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
        "mode": "offline_replay" if replay_mod.is_offline() else "live",
        "recording_available": replay_mod.has_recording(),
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
) -> Dict[str, List[OpportunityCluster]]:
    """
    Full live pipeline: Polymarket Gamma (full rules + feeSchedule) + CLOB (exact levels)
    -> Gemini Discovery -> Gemini Adversarial Verifier -> Z3 -> SciPy Per-Level LP -> Authority Gate.
    """
    if replay_mod.is_offline():
        if not replay_mod.has_recording():
            raise HTTPException(
                status_code=503,
                detail="Offline mode needs backend/replay/. Run backend/record_replay.py once, online.",
            )
        recorded = replay_mod.latest_clusters(budget=budget)
        for c in recorded:
            if c.authority.decision in ("AUTO_EXECUTE", "REJECTED"):
                ledger.record_cluster_action(c)
        _live_cache.clear()
        _live_cache.extend(recorded)
        return {"opportunities": recorded}

    cross_clusters = await fetch_cross_event_semantic_clusters()
    same_event_clusters = await fetch_live_event_clusters(max_events=max_events, max_markets_per_event=4)
    raw_clusters = cross_clusters + same_event_clusters
    results: List[OpportunityCluster] = []

    for cluster_id, title, markets in raw_clusters:
        raw_edges = await discover_logical_relations(markets)
        clean_edges, det_rejected = filter_deterministic_edge_errors(markets, raw_edges)
        verification, verified_edges = await verify_resolution_rules_adversarially(
            markets, clean_edges + det_rejected
        )

        unverified_profit = None
        if any(e.rejected for e in verified_edges):
            _, _, u_feas, u_infeas = build_logic_graph_and_states(markets, clean_edges)
            naive_opt = solve_arbitrage_lp(markets, u_feas, u_infeas, budget=budget)
            if naive_opt.guaranteed_min_profit > 0:
                unverified_profit = naive_opt.guaranteed_min_profit

        is_consistent, final_edges, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
        optimization = solve_arbitrage_lp(
            markets=markets,
            feasible_states=feas,
            infeasible_states=infeas,
            budget=budget,
            unverified_headline_profit=unverified_profit,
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
    """Interactive stress-test sandbox using official Polymarket taker fee formula."""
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
        fee_rate=req.fee_rate,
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
        fee_rate=req.fee_rate,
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

    if req.relation == "IMPLIES":
        p1, p2 = (
            (req.market_a_yes_ask, req.market_b_no_ask)
            if req.source_is_b
            else (req.market_b_yes_ask, req.market_a_no_ask)
        )
        unit_cost = (
            p1 + polymarket_taker_fee_per_share(p1, req.fee_rate)
            + p2 + polymarket_taker_fee_per_share(p2, req.fee_rate)
        )
        fixed_unit_profit = round(1.0 - unit_cost, 4)
    elif req.relation == "MUTUALLY_EXCLUSIVE":
        p1, p2 = req.market_a_no_ask, req.market_b_no_ask
        unit_cost = (
            p1 + polymarket_taker_fee_per_share(p1, req.fee_rate)
            + p2 + polymarket_taker_fee_per_share(p2, req.fee_rate)
        )
        fixed_unit_profit = round(1.0 - unit_cost, 4)
    else:
        fixed_unit_profit = None

    unverified_profit = None
    if req.run_llm_verifier and (req.rules_a or req.rules_b):
        verification, verified_edges = await verify_resolution_rules_adversarially(markets, edges)
        if any(e.rejected for e in verified_edges):
            _, _, u_feas, u_infeas = build_logic_graph_and_states(markets, edges)
            naive_opt = solve_arbitrage_lp(markets, u_feas, u_infeas, budget=req.budget, fee_rate_override=req.fee_rate)
            unverified_profit = naive_opt.guaranteed_min_profit
    else:
        verification = VerificationResult(
            passed=True,
            ambiguity="CLEAR",
            resolution_rules_compatible=True,
            counterexample=None,
            verifier_notes="Sandbox mode: resolution rules assumed CLEAR unless LLM Red-Team toggle is enabled.",
        )
        verified_edges = edges

    is_consistent, final_edges, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
    optimization = solve_arbitrage_lp(
        markets=markets,
        feasible_states=feas,
        infeasible_states=infeas,
        budget=req.budget,
        fee_rate_override=req.fee_rate,
        unverified_headline_profit=unverified_profit,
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
async def get_audit_log(source: str | None = None) -> Dict[str, List[PaperTradeRecord]]:
    return {"records": ledger.list_records(source=source)}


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


@app.get("/api/ablation")
async def get_ablation_report() -> dict:
    """Returns the latest controlled ablation benchmark report from backend/evidence/."""
    import json
    from pathlib import Path

    report_path = Path(__file__).resolve().parents[1] / "evidence" / "ablation_report.json"
    if not report_path.exists():
        raise HTTPException(status_code=404, detail="Ablation report not generated yet. Run python3 backend/run_ablation.py")
    return json.loads(report_path.read_text(encoding="utf-8"))


@app.get("/api/gold-eval")
async def get_gold_eval_report() -> dict:
    """Returns the 30-pair Gold-Set Precision/Recall/F1 report."""
    import json
    from pathlib import Path

    eval_path = Path(__file__).resolve().parents[1] / "evidence" / "gold_set_eval.json"
    if not eval_path.exists():
        raise HTTPException(status_code=404, detail="Gold-set evaluation not generated yet.")
    return json.loads(eval_path.read_text(encoding="utf-8"))


from fastapi import FastAPI, HTTPException, Request


@app.get("/api/stream")
async def stream_live_board(request: Request):
    """
    Server-Sent Events (SSE) live streaming board endpoint:
      1. Immediately replays the latest real snapshots from backend/evidence/forward_snapshots.jsonl.
      2. Continuously streams live Polymarket L2 CLOB + deterministic Z3/LP hot-path ticks every 6 seconds.
    """
    import asyncio
    import json
    import time
    from pathlib import Path
    from fastapi.responses import StreamingResponse

    forward_log = Path(__file__).resolve().parents[1] / "evidence" / "forward_snapshots.jsonl"

    async def event_generator():
        if replay_mod.is_offline() and replay_mod.has_recording():
            async for chunk in replay_mod.stream(request.is_disconnected):
                yield chunk
            return

        if forward_log.exists():
            lines = [l for l in forward_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            for raw in lines[-8:]:
                if await request.is_disconnected():
                    return
                try:
                    snap = json.loads(raw)
                    snap["stream_type"] = "REPLAY_SNAPSHOT"
                    yield f"data: {json.dumps(snap)}\n\n"
                except Exception:
                    continue

        tick_idx = 0
        while not await request.is_disconnected():
            try:
                t_clob = time.perf_counter()
                clusters = await fetch_live_event_clusters(max_events=4, max_markets_per_event=3, gamma_limit=20)
                clob_ms = round((time.perf_counter() - t_clob) * 1000.0, 1)

                if clusters:
                    cid, title, markets = clusters[tick_idx % len(clusters)]
                    tick_idx += 1

                    # Deterministic hot-path check using temporal ordering (0 LLM latency!)
                    t_solve = time.perf_counter()
                    from .logic_graph import extract_market_deadline

                    dated = [(extract_market_deadline(m), m) for m in markets]
                    dated = [(d, m) for d, m in dated if d is not None]
                    dated.sort(key=lambda x: x[0])

                    auto_edges: List[LogicEdge] = []
                    best_spread_cost = None
                    for i in range(len(dated)):
                        for j in range(i + 1, len(dated)):
                            if dated[i][0] < dated[j][0]:
                                auto_edges.append(
                                    LogicEdge(
                                        source=dated[i][1].id,
                                        target=dated[j][1].id,
                                        relation="IMPLIES",
                                        inferred_by="Z3_TRANSITIVE",
                                        confidence=1.0,
                                        reasoning="Deterministic temporal nesting",
                                    )
                                )
                                c_val = round(dated[i][1].no_ask + dated[j][1].yes_ask, 4)
                                if best_spread_cost is None or c_val < best_spread_cost:
                                    best_spread_cost = c_val

                    ok, final_edges, feas, infeas = build_logic_graph_and_states(markets, auto_edges)
                    opt = solve_arbitrage_lp(markets, feas, infeas, budget=100.0)
                    ver = VerificationResult(passed=True, ambiguity="CLEAR", resolution_rules_compatible=True)
                    auth = evaluate_authority(ver, opt, is_graph_consistent=ok)
                    cert = build_proof_certificate(final_edges, ver, opt, auth)
                    solve_ms = round((time.perf_counter() - t_solve) * 1000.0, 2)

                    payload = {
                        "stream_type": "LIVE_CLOB_TICK",
                        "snapshot_at": datetime.now(timezone.utc).isoformat(),
                        "cluster_id": cid,
                        "title": title,
                        "markets_count": len(markets),
                        "min_spread_cost": best_spread_cost,
                        "t_star": opt.guaranteed_min_profit,
                        "decision": auth.decision,
                        "certificate_hash": cert.certificate_hash,
                        "latency_ms": {
                            "clob_fetch_ms": clob_ms,
                            "z3_lp_gate_ms": solve_ms,
                            "data_to_submit_ms": round(clob_ms + solve_ms, 1),
                        },
                    }
                    yield f"data: {json.dumps(payload)}\n\n"
            except Exception as exc:
                if replay_mod.has_recording():
                    # Network unavailable mid-demo: carry on from the recording instead of going quiet.
                    async for chunk in replay_mod.stream(request.is_disconnected):
                        yield chunk
                    return
                yield f"data: {json.dumps({'stream_type': 'HEARTBEAT', 'snapshot_at': datetime.now(timezone.utc).isoformat(), 'error': str(exc)})}\n\n"

            await asyncio.sleep(6.0)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


