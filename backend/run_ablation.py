#!/usr/bin/env python3
"""
Prospective Forward Scanner & 4-Variant Controlled Ablation Study for LogicArb.

Saves reproducible evidence to:
  - backend/evidence/forward_snapshots.jsonl   (timestamped live Polymarket snapshots)
  - backend/evidence/ablation_report.json      (4-variant ablation metrics & per-cluster breakdown)
  - backend/evidence/ABLATION_SUMMARY.md       (clean Markdown table for slides / README)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402
from app.agents import discover_logical_relations, verify_resolution_rules_adversarially  # noqa: E402
from app.curated_scenarios import build_curated_scenarios  # noqa: E402
from app.logic_graph import build_logic_graph_and_states, filter_deterministic_edge_errors  # noqa: E402
from app.optimizer import solve_arbitrage_lp  # noqa: E402
from app.polymarket import CLOB_BOOK_URL, GAMMA_EVENTS_URL, HEADERS, _parse_ask_levels  # noqa: E402
from app.risk_engine import build_proof_certificate, evaluate_authority  # noqa: E402
from app.schemas import LogicEdge, MarketInfo, OrderbookLevel, VerificationResult  # noqa: E402

EVIDENCE_DIR = BACKEND_DIR / "evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
FORWARD_LOG = EVIDENCE_DIR / "forward_snapshots.jsonl"
ABLATION_JSON = EVIDENCE_DIR / "ablation_report.json"
ABLATION_MD = EVIDENCE_DIR / "ABLATION_SUMMARY.md"


async def fetch_non_negrisk_live_clusters(max_events: int = 5) -> List[Tuple[str, str, List[MarketInfo]]]:
    """Fetches real active non-negRisk multi-market Polymarket clusters with full rules & L2 asks."""
    clusters: List[Tuple[str, str, List[MarketInfo]]] = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        resp = await client.get(
            GAMMA_EVENTS_URL,
            params={"active": "true", "closed": "false", "limit": 50},
        )
        resp.raise_for_status()
        events = resp.json()

        for ev in events:
            if len(clusters) >= max_events:
                break
            if ev.get("negRisk", False):
                continue

            live_raw = [
                m for m in ev.get("markets", [])
                if m.get("enableOrderBook")
                and not m.get("closed", False)
                and m.get("active", True)
                and m.get("acceptingOrders", True)
                and m.get("clobTokenIds")
            ]
            if len(live_raw) < 2:
                continue

            live_raw.sort(key=lambda m: float(m.get("liquidityNum") or 0.0), reverse=True)
            selected = live_raw[:4]
            markets: List[MarketInfo] = []
            for idx, m in enumerate(selected):
                try:
                    tids = json.loads(m["clobTokenIds"])
                    if len(tids) < 2:
                        continue
                    yr = await client.get(CLOB_BOOK_URL, params={"token_id": tids[0]})
                    nr = await client.get(CLOB_BOOK_URL, params={"token_id": tids[1]})
                    if yr.status_code != 200 or nr.status_code != 200:
                        continue
                    y_lvls, y_best, y_depth = _parse_ask_levels(yr.json(), max_levels=3)
                    n_lvls, n_best, n_depth = _parse_ask_levels(nr.json(), max_levels=3)
                except Exception:
                    continue

                short_id = f"m{idx + 1}"
                full_rules = (m.get("description") or ev.get("description") or "").strip()
                markets.append(
                    MarketInfo(
                        id=short_id,
                        question=m.get("question") or m.get("groupItemTitle") or short_id,
                        yes_ask=y_best,
                        no_ask=n_best,
                        yes_liquidity=y_depth,
                        no_liquidity=n_depth,
                        yes_asks=y_lvls,
                        no_asks=n_lvls,
                        resolution_source=m.get("resolutionSource") or ev.get("resolutionSource") or "Polymarket UMA Oracle",
                        end_date=m.get("endDate") or ev.get("endDate") or "",
                        rules_text=full_rules,
                        slug=m.get("slug") or "",
                        neg_risk=False,
                    )
                )

            if len(markets) >= 2:
                cid = ev.get("slug") or f"poly_{ev.get('id')}"
                clusters.append((cid, ev.get("title") or cid, markets))

    return clusters


def _uncap_markets(markets: List[MarketInfo]) -> List[MarketInfo]:
    """Removes CLOB depth caps (L = 1e6) to simulate a liquidity-unaware naive solver."""
    out = []
    for m in markets:
        y_p = m.yes_asks[0].price if m.yes_asks else m.yes_ask
        n_p = m.no_asks[0].price if m.no_asks else m.no_ask
        out.append(
            m.model_copy(
                update={
                    "yes_liquidity": 1_000_000.0,
                    "no_liquidity": 1_000_000.0,
                    "yes_asks": [OrderbookLevel(price=y_p, size=1_000_000.0)],
                    "no_asks": [OrderbookLevel(price=n_p, size=1_000_000.0)],
                }
            )
        )
    return out


def _exceeds_real_depth(markets: List[MarketInfo], legs: list) -> bool:
    """Checks if LP legs exceed real total CLOB ask depth on any (market_id, side)."""
    real_depth = {}
    for m in markets:
        y_cap = sum(l.size for l in m.yes_asks) if m.yes_asks else m.yes_liquidity
        n_cap = sum(l.size for l in m.no_asks) if m.no_asks else m.no_liquidity
        real_depth[(m.id, "BUY_YES")] = y_cap
        real_depth[(m.id, "BUY_NO")] = n_cap

    used: Dict[Tuple[str, str], float] = {}
    for leg in legs:
        key = (leg.market_id, leg.side)
        used[key] = used.get(key, 0.0) + leg.shares

    return any(shares > real_depth.get(key, 0.0) + 1e-3 for key, shares in used.items())


def evaluate_variant_on_bundle(
    variant: str,
    bundle: Dict[str, Any],
    budget: float = 100.0,
) -> Dict[str, Any]:
    """
    Runs one ablation variant on a prepared cluster bundle (with cached LLM outputs so
    all 4 variants see the EXACT same LLM proposals and real orderbook snapshot!).
    """
    markets: List[MarketInfo] = bundle["markets"]
    raw_edges: List[LogicEdge] = [e.model_copy(update={"rejected": False}) for e in bundle["raw_edges"]]
    det_rejected_count: int = bundle["det_rejected_count"]
    is_rule_trap: bool = bundle["is_rule_trap"]

    use_temporal_guard = variant != "1_raw_llm_naive_lp"
    use_verifier = variant in ("3_wo_clob_depth_cap", "4_logicarb_full")
    use_depth_cap = variant in ("2_wo_adversarial_verifier", "4_logicarb_full")
    fee = 0.0 if variant == "1_raw_llm_naive_lp" else 0.01

    if use_temporal_guard:
        clean_edges, det_rej = filter_deterministic_edge_errors(markets, raw_edges)
        hallucinated_kept = 0
    else:
        clean_edges, det_rej = raw_edges, []
        hallucinated_kept = det_rejected_count

    if use_verifier:
        verification: VerificationResult = bundle["verification"]
        edges_for_z3 = bundle["verified_edges"] if use_temporal_guard else raw_edges
    else:
        verification = VerificationResult(
            passed=True,
            ambiguity="CLEAR",
            resolution_rules_compatible=True,
            verifier_notes="Adversarial Verifier DISABLED in ablation variant.",
        )
        edges_for_z3 = clean_edges + det_rej

    # Build Z3 states WITHOUT temporal filtering if variant == 1_raw_llm_naive_lp
    if not use_temporal_guard:
        from z3 import And, Bool, Implies, Not, Or, Solver, unsat
        from itertools import product

        mids = [m.id for m in markets]
        vmap = {mid: Bool(mid) for mid in mids}
        s = Solver()
        for e in edges_for_z3:
            if e.source in vmap and e.target in vmap:
                if e.relation == "IMPLIES":
                    s.add(Implies(vmap[e.source], vmap[e.target]))
                elif e.relation == "MUTUALLY_EXCLUSIVE":
                    s.add(Not(And(vmap[e.source], vmap[e.target])))
                elif e.relation == "EQUIVALENT":
                    s.add(vmap[e.source] == vmap[e.target])
        is_consistent = s.check() != unsat
        feas, infeas = [], []
        if is_consistent:
            for bits in product([True, False], repeat=len(mids)):
                asg = dict(zip(mids, bits))
                s.push()
                for mid, val in asg.items():
                    s.add(vmap[mid] if val else Not(vmap[mid]))
                (feas if s.check() != unsat else infeas).append(asg)
                s.pop()
    else:
        is_consistent, _, feas, infeas = build_logic_graph_and_states(markets, edges_for_z3)

    lp_markets = markets if use_depth_cap else _uncap_markets(markets)
    opt = solve_arbitrage_lp(lp_markets, feas, infeas, budget=budget, fee_per_leg=fee)
    auth = evaluate_authority(verification, opt, is_graph_consistent=is_consistent)

    oversized = _exceeds_real_depth(markets, opt.legs)
    rule_trap_blowup = bool(is_rule_trap and auth.decision in ("AUTO_EXECUTE", "HUMAN_APPROVAL"))
    valid_profit = opt.guaranteed_min_profit if (not is_rule_trap and not oversized and auth.decision in ("AUTO_EXECUTE", "HUMAN_APPROVAL")) else 0.0

    return {
        "cluster_id": bundle["cluster_id"],
        "source": bundle["source"],
        "decision": auth.decision,
        "risk_tier": auth.risk_tier,
        "t_star": opt.guaranteed_min_profit,
        "hallucinated_edges_kept": hallucinated_kept,
        "rule_trap_blowup": rule_trap_blowup,
        "liquidity_oversize_error": oversized,
        "valid_profit_captured": round(valid_profit, 2),
    }


async def main() -> None:
    t0 = time.time()
    run_ts = datetime.now(timezone.utc).isoformat()
    print(f"=== LogicArb Prospective Forward Scan & Ablation Study ({run_ts}) ===")

    bundles: List[Dict[str, Any]] = []

    # 1) Load 3 curated stress-test scenarios
    curated = build_curated_scenarios()
    for c in curated:
        raw_edges = [e for e in c.edges if e.inferred_by != "Z3_TRANSITIVE"]
        bundles.append({
            "cluster_id": c.cluster_id,
            "title": c.title,
            "source": "curated",
            "markets": c.markets,
            "raw_edges": raw_edges,
            "det_rejected_count": 0,
            "verification": c.verification,
            "verified_edges": raw_edges,
            "is_rule_trap": (c.verification.ambiguity == "INCOMPATIBLE"),
        })

    # 2) Fetch 5 real live non-negRisk Polymarket clusters & run Gemini once per cluster
    print("Fetching 5 live non-negRisk Polymarket clusters (Gamma + L2 CLOB)...")
    live_raw = await fetch_non_negrisk_live_clusters(max_events=5)
    print(f"Fetched {len(live_raw)} live clusters. Running Gemini Discovery + Per-Edge Verifier...")

    for cid, title, markets in live_raw:
        raw_edges = await discover_logical_relations(markets)
        clean_edges, det_rej = filter_deterministic_edge_errors(markets, raw_edges)
        verification, verified_edges = await verify_resolution_rules_adversarially(
            markets, clean_edges + det_rej
        )
        is_consistent, final_edges, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
        opt = solve_arbitrage_lp(markets, feas, infeas, budget=100.0, fee_per_leg=0.01)
        auth = evaluate_authority(verification, opt, is_graph_consistent=is_consistent)
        cert = build_proof_certificate(final_edges, verification, opt, auth)

        # Save prospective timestamped snapshot to JSONL
        snapshot = {
            "snapshot_at": datetime.now(timezone.utc).isoformat(),
            "cluster_id": cid,
            "title": title,
            "markets_count": len(markets),
            "raw_llm_edges": len(raw_edges),
            "temporal_guardrail_blocked": len(det_rej),
            "verifier_ambiguity": verification.ambiguity,
            "feasible_states": opt.feasible_state_count,
            "eliminated_states": opt.eliminated_state_count,
            "t_star": opt.guaranteed_min_profit,
            "decision": auth.decision,
            "certificate_hash": cert.certificate_hash,
            "market_asks": [
                {"id": m.id, "q": m.question, "yes_asks": [l.model_dump() for l in m.yes_asks], "no_asks": [l.model_dump() for l in m.no_asks]}
                for m in markets
            ],
        }
        snapshot["snapshot_sha256"] = hashlib.sha256(
            json.dumps(snapshot, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        with FORWARD_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(snapshot) + "\n")

        print(
            f"  [LIVE] {title[:48]:48s} | mkts={len(markets)} | raw_edges={len(raw_edges)} "
            f"| temporal_blocked={len(det_rej)} | ver={verification.ambiguity:12s} | t*=${opt.guaranteed_min_profit:.2f} -> {auth.decision}"
        )

        bundles.append({
            "cluster_id": cid,
            "title": f"[LIVE] {title}",
            "source": "live",
            "markets": markets,
            "raw_edges": raw_edges,
            "det_rejected_count": len(det_rej),
            "verification": verification,
            "verified_edges": verified_edges,
            "is_rule_trap": (verification.ambiguity == "INCOMPATIBLE"),
        })

    # 3) Run 4-variant controlled ablation across all bundles
    variants = [
        ("1_raw_llm_naive_lp", "Raw LLM + Naive LP (No Guardrail/Verifier/Cap)"),
        ("2_wo_adversarial_verifier", "w/o Adversarial Verifier"),
        ("3_wo_clob_depth_cap", "w/o CLOB Depth Cap"),
        ("4_logicarb_full", "LogicArb (Full Proof-Carrying Agent)"),
    ]

    summary_rows = []
    per_variant_details: Dict[str, List[dict]] = {}

    for v_key, v_label in variants:
        details = [evaluate_variant_on_bundle(v_key, b) for b in bundles]
        per_variant_details[v_key] = details
        summary_rows.append({
            "variant_key": v_key,
            "variant_label": v_label,
            "clusters_evaluated": len(details),
            "hallucinated_edges_kept": sum(d["hallucinated_edges_kept"] for d in details),
            "rule_trap_blowups": sum(1 for d in details if d["rule_trap_blowup"]),
            "liquidity_oversize_errors": sum(1 for d in details if d["liquidity_oversize_error"]),
            "valid_arb_profit_usd": round(sum(d["valid_profit_captured"] for d in details), 2),
            "auto_execute": sum(1 for d in details if d["decision"] == "AUTO_EXECUTE"),
            "human_approval": sum(1 for d in details if d["decision"] == "HUMAN_APPROVAL"),
            "rejected": sum(1 for d in details if d["decision"] == "REJECTED"),
            "no_trade": sum(1 for d in details if d["decision"] == "NO_TRADE"),
        })

    report = {
        "generated_at": run_ts,
        "elapsed_seconds": round(time.time() - t0, 2),
        "dataset": {
            "total_clusters": len(bundles),
            "live_polymarket_clusters": len(live_raw),
            "curated_stress_clusters": len(curated),
        },
        "summary": summary_rows,
        "details": per_variant_details,
    }
    ABLATION_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Write clean Markdown report
    md_lines = [
        "# LogicArb Controlled Ablation & Prospective Forward Evidence",
        "",
        f"- **Generated At (UTC)**: `{run_ts}`",
        f"- **Benchmark Set**: `{len(bundles)}` clusters (`{len(live_raw)}` real live non-`negRisk` Polymarket clusters + `{len(curated)}` curated stress-test scenarios)",
        f"- **Prospective Forward Log**: `backend/evidence/forward_snapshots.jsonl`",
        "",
        "## 4-Variant Ablation Results",
        "",
        "| Variant | Hallucinated Edges Kept ↓ | Rule-Trap Blowups ↓ | CLOB Oversize Errors ↓ | Safe Valid Arb Captured ($) ↑ | Decisions (Auto / Human / Reject / NoTrade) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for row in summary_rows:
        decs = f"{row['auto_execute']} / {row['human_approval']} / {row['rejected']} / {row['no_trade']}"
        md_lines.append(
            f"| **{row['variant_label']}** | {row['hallucinated_edges_kept']} | {row['rule_trap_blowups']} | "
            f"{row['liquidity_oversize_errors']} | ${row['valid_arb_profit_usd']:.2f} | {decs} |"
        )
    md_lines.append("")
    ABLATION_MD.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print("\n" + "\n".join(md_lines[6:]))
    print(f"Saved evidence to:\n  - {FORWARD_LOG}\n  - {ABLATION_JSON}\n  - {ABLATION_MD}")


if __name__ == "__main__":
    asyncio.run(main())
