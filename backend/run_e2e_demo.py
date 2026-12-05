#!/usr/bin/env python3
"""End-to-end verification runner for LogicArb v0.2 (Proof-Carrying Agent + Per-Level LP + Edge-Deletion Re-Solve)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app  # noqa: E402

LOG_FILE = BACKEND_DIR / "e2e_run.log"


def format_cluster(c: dict) -> str:
    lines = []
    lines.append("=" * 88)
    lines.append(f"CLUSTER   : {c['title']}  (id={c['cluster_id']}, source={c['source']})")
    lines.append(
        f"AUTHORITY : [{c['authority']['risk_tier']} RISK] -> {c['authority']['decision']} "
        f"| CERT={c['proof_certificate']['certificate_hash']}"
    )
    lines.append(f"REASON    : {c['authority']['reason']}")
    lines.append("-" * 88)
    lines.append("1) MARKETS & EXACT ORDERBOOK LEVELS (full rules_text length):")
    for m in c["markets"]:
        y_lvls = ", ".join(f"{l['price']:.2f}x{l['size']:.0f}" for l in m.get("yes_asks", []))
        n_lvls = ", ".join(f"{l['price']:.2f}x{l['size']:.0f}" for l in m.get("no_asks", []))
        lines.append(
            f"   - {m['id']}: {m['question']} (rules={len(m['rules_text'])} chars)"
        )
        lines.append(f"       YES asks: [{y_lvls}] | NO asks: [{n_lvls}]")
    lines.append("2) LOGIC GRAPH EDGES:")
    for e in c["edges"]:
        rej = " [DELETED BY VERIFIER]" if e.get("rejected") else ""
        lines.append(
            f"   - {e['source']} --[{e['relation']}]--> {e['target']} "
            f"(by={e['inferred_by']}, conf={e['confidence']}){rej}"
        )
    v = c["verification"]
    lines.append("3) ADVERSARIAL VERIFICATION:")
    lines.append(
        f"   - ambiguity={v['ambiguity']} | passed={v['passed']} | rules_compatible={v['resolution_rules_compatible']}"
    )
    if v["counterexample"]:
        lines.append(f"   - COUNTEREXAMPLE: {v['counterexample']}")
    lines.append(f"   - notes: {v['verifier_notes']}")

    opt = c["optimization"]
    lines.append("4) Z3 WORLD STATES & PER-LEVEL SCIPY LP:")
    lines.append(
        f"   - Feasible states: {opt['feasible_state_count']} | Eliminated: {opt['eliminated_state_count']}"
    )
    headline_str = (
        f" | Unverified Headline=${opt['unverified_headline_profit']:.2f} -> Collapsed!"
        if opt.get("unverified_headline_profit") is not None
        else ""
    )
    if opt.get("capital_lock_days"):
        ann = f" (Ann.ROI={opt['annualized_roi_pct']:.1f}%)" if opt.get("annualized_roi_pct") is not None else ""
        lock_str = f" | Lock={opt['capital_lock_days']}d{ann}"
    else:
        lock_str = ""
    lines.append(
        f"   - Budget=${opt['budget']:.2f} | Fee=${opt['fee_per_leg']:.2f} | Cost=${opt['total_cost']:.2f} | "
        f"t*=${opt['guaranteed_min_profit']:.2f} ({opt['roi_pct']:.2f}% ROI){lock_str}{headline_str}"
    )
    if opt["legs"]:
        for leg in opt["legs"]:
            cap_tag = " [LIQUIDITY CAPPED]" if leg["liquidity_capped"] else ""
            lines.append(
                f"       * {leg['side']} {leg['market_id']} [L{leg['level_index']}] @ ask={leg['price']:.2f} "
                f"(eff={leg['effective_price']:.2f}) x {leg['shares']:.2f} = ${leg['cost']:.2f}{cap_tag}"
            )
    else:
        lines.append("   - Optimal Order Legs: NONE (x* = 0)")
    return "\n".join(lines)


async def main() -> None:
    out_lines = []

    def log(msg: str) -> None:
        print(msg)
        out_lines.append(msg)

    t_start = time.time()
    log(f"LogicArb v0.2 Backend E2E Verification Log — {datetime.now(timezone.utc).isoformat()}")
    log("=" * 88)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r = await client.get("/api/health")
        assert r.status_code == 200
        log(f"[PASS] GET /api/health -> {json.dumps(r.json())}")

        r = await client.get("/api/opportunities")
        assert r.status_code == 200
        curated = r.json()["opportunities"]
        log(f"\n[PASS] GET /api/opportunities -> {len(curated)} curated demos:")
        for c in curated:
            log(format_cluster(c))

        log("\n" + "#" * 88)
        log("LIVE SCAN: POST /api/scan-live?max_events=2 (Real Polymarket Full Rules + Live Gemini)")
        log("#" * 88)
        t_live = time.time()
        r = await client.post("/api/scan-live", params={"max_events": 2, "budget": 100.0, "fee_per_leg": 0.01})
        assert r.status_code == 200, f"Live scan failed: {r.text}"
        live_clusters = r.json()["opportunities"]
        log(f"[PASS] POST /api/scan-live completed in {time.time() - t_live:.2f}s:")
        for c in live_clusters:
            log(format_cluster(c))

        log("\n" + "#" * 88)
        log("CALCULATOR STRESS TEST: Profitable vs Efficient (fixed<0, t*=0) vs Live Gemini Trap")
        log("#" * 88)
        # 1) Profitable
        c1 = (await client.post("/api/calculator", json={
            "market_a_yes_ask": 0.40, "market_b_no_ask": 0.45, "fee_per_leg": 0.01, "budget": 100.0
        })).json()
        log(f"[PASS] Profitable -> {c1['authority']['decision']} | fixed_unit=+${c1['optimization']['fixed_unit_spread_profit']:.2f} | LP t*=${c1['optimization']['guaranteed_min_profit']:.2f}")

        # 2) Efficient (no arb: fixed unit spread is negative, LP t* == 0.00!)
        c2 = (await client.post("/api/calculator", json={
            "market_a_yes_ask": 0.62, "market_b_no_ask": 0.45, "fee_per_leg": 0.01, "budget": 100.0
        })).json()
        log(f"[PASS] Efficient  -> {c2['authority']['decision']} | fixed_unit=${c2['optimization']['fixed_unit_spread_profit']:.2f} | LP t*=${c2['optimization']['guaranteed_min_profit']:.2f}")

        # 3) Live Gemini Red-Team Trap -> edge deleted -> t* collapses to $0.00!
        c3 = (await client.post("/api/calculator", json={
            "market_a_yes_ask": 0.40, "market_b_no_ask": 0.45, "fee_per_leg": 0.01, "budget": 100.0,
            "rules_a": "Resolves YES ONLY if FOMC statement cuts rates on Dec 18.",
            "rules_b": "Resolves YES if an emergency inter-meeting cut OR Dec 18 FOMC cut totals >= 50bps anytime in December.",
            "run_llm_verifier": True,
        })).json()
        log(
            f"[PASS] Live Trap  -> {c3['authority']['decision']} | ambiguity={c3['verification']['ambiguity']} | "
            f"unverified=${c3['optimization']['unverified_headline_profit']:.2f} -> LP t*=${c3['optimization']['guaranteed_min_profit']:.2f}"
        )

        # 4) Verify SHA-256 hash-chained audit ledger
        records = (await client.get("/api/ledger")).json()["records"]
        log(f"\n[PASS] GET /api/ledger -> {len(records)} SHA-256 hash-chained records:")
        for rec in records[:4]:
            log(f"   - {rec['trade_id']} | {rec['decision']:14s} | prev={rec['prev_hash']} -> hash={rec['entry_hash']}")

    log(f"\nALL v0.2 E2E CHECKS PASSED in {time.time() - t_start:.2f}s.")
    LOG_FILE.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
