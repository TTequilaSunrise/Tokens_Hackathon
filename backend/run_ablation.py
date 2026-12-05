#!/usr/bin/env python3
"""
Prospective Forward Scanner, 4-Variant Controlled Ablation Study, and Gold-Set Exporter for LogicArb.

Ablation Variants:
  1) LogicArb (Full)                          — Temporal Guardrail + Per-Edge Verifier + Z3 Global Graph + Per-Level LP + Fee
  2) w/o Adversarial Verifier                 — Removes Red-Team Verifier (measures false arbitrage & fake profit)
  3) w/o Z3 Global Graph (Pairwise-Only)      — Checks only directly compared LLM pairs (measures missed multi-hop opportunities)
  4) Simplified LP (L0-Only, Uncapped, Fee=0) — Ignores L2 depth & fees (measures profit overestimation gap)

Outputs:
  - backend/evidence/forward_snapshots.jsonl  (append-only timestamped live snapshots)
  - backend/evidence/ablation_report.json     (structured metrics & per-cluster breakdown)
  - backend/evidence/ABLATION_SUMMARY.md      (clean Markdown table)
  - backend/evidence/gold_set_template.json   (20+ real Polymarket pairs ready for human ground-truth labeling)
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
GOLD_TEMPLATE = EVIDENCE_DIR / "gold_set_template.json"


async def fetch_non_negrisk_live_clusters(max_events: int = 8) -> List[Tuple[str, str, List[MarketInfo], float]]:
    """Fetches real active non-negRisk multi-market Polymarket clusters with full rules, L2 asks, and CLOB fetch ms."""
    clusters: List[Tuple[str, str, List[MarketInfo], float]] = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        resp = await client.get(
            GAMMA_EVENTS_URL,
            params={"active": "true", "closed": "false", "limit": 60},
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
            t_clob_start = time.perf_counter()
            for idx, m in enumerate(selected):
                try:
                    tids = json.loads(m["clobTokenIds"])
                    if len(tids) < 2:
                        continue
                    yr, nr = await asyncio.gather(
                        client.get(CLOB_BOOK_URL, params={"token_id": tids[0]}),
                        client.get(CLOB_BOOK_URL, params={"token_id": tids[1]}),
                    )
                    if yr.status_code != 200 or nr.status_code != 200:
                        continue
                    y_lvls, y_best, y_depth = _parse_ask_levels(yr.json(), max_levels=3)
                    n_lvls, n_best, n_depth = _parse_ask_levels(nr.json(), max_levels=3)
                except Exception:
                    continue

                short_id = f"m{idx + 1}"
                full_rules = (m.get("description") or ev.get("description") or "").strip()
                fees_enabled = m.get("feesEnabled")
                fee_sched = m.get("feeSchedule") or {}
                if fees_enabled is False:
                    m_fee_rate, m_fee_exp = 0.0, 1.0
                elif isinstance(fee_sched, dict) and fee_sched.get("rate") is not None:
                    m_fee_rate = float(fee_sched.get("rate", 0.0))
                    m_fee_exp = float(fee_sched.get("exponent", 1.0))
                else:
                    m_fee_rate, m_fee_exp = (0.05 if fees_enabled else 0.0), 1.0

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
                        fees_enabled=bool(fees_enabled) if fees_enabled is not None else None,
                        fee_rate=m_fee_rate,
                        fee_exponent=m_fee_exp,
                    )
                )
            clob_fetch_ms = round((time.perf_counter() - t_clob_start) * 1000.0, 2)

            if len(markets) >= 2:
                cid = ev.get("slug") or f"poly_{ev.get('id')}"
                clusters.append((cid, ev.get("title") or cid, markets, clob_fetch_ms))

    return clusters


def _simplify_markets_l0_uncapped(markets: List[MarketInfo]) -> List[MarketInfo]:
    """Simplified LP input: best-ask (L0) only, infinite liquidity (L=1e6)."""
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


def _solve_pairwise_only(
    markets: List[MarketInfo],
    direct_edges: List[LogicEdge],
    budget: float,
) -> float:
    """
    Ablation baseline WITHOUT Z3 global graph / transitive closure:
    evaluates ONLY directly proposed pairs independently and takes the best single pair.
    """
    mkt_map = {m.id: m for m in markets}
    best_profit = 0.0
    for e in direct_edges:
        if e.rejected or e.inferred_by == "Z3_TRANSITIVE":
            continue
        if e.source not in mkt_map or e.target not in mkt_map:
            continue
        pair_mkts = [mkt_map[e.source], mkt_map[e.target]]
        ok, _, feas, infeas = build_logic_graph_and_states(pair_mkts, [e])
        if not ok:
            continue
        opt = solve_arbitrage_lp(pair_mkts, feas, infeas, budget=budget)
        if opt.guaranteed_min_profit > best_profit:
            best_profit = opt.guaranteed_min_profit
    return round(best_profit, 2)


def evaluate_variant_on_bundle(
    variant: str,
    bundle: Dict[str, Any],
    full_true_profit: float,
    budget: float = 100.0,
) -> Dict[str, Any]:
    markets: List[MarketInfo] = bundle["markets"]
    clean_edges: List[LogicEdge] = [e.model_copy(update={"rejected": False}) for e in bundle["clean_edges"]]
    verified_edges: List[LogicEdge] = bundle["verified_edges"]
    is_rule_trap: bool = bundle["is_rule_trap"]

    if variant == "1_full_system":
        ok, _, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
        opt = solve_arbitrage_lp(markets, feas, infeas, budget=budget)
        auth = evaluate_authority(bundle["verification"], opt, is_graph_consistent=ok)
        reported = opt.guaranteed_min_profit
    elif variant == "2_wo_verifier":
        fake_ver = VerificationResult(passed=True, ambiguity="CLEAR", resolution_rules_compatible=True)
        ok, _, feas, infeas = build_logic_graph_and_states(markets, clean_edges)
        opt = solve_arbitrage_lp(markets, feas, infeas, budget=budget)
        auth = evaluate_authority(fake_ver, opt, is_graph_consistent=ok)
        reported = opt.guaranteed_min_profit
    elif variant == "3_wo_z3_pairwise_only":
        reported = _solve_pairwise_only(markets, verified_edges, budget=budget)
        auth_dec = "REJECTED" if is_rule_trap else ("AUTO_EXECUTE" if reported >= 1.0 else "NO_TRADE")
        return {
            "cluster_id": bundle["cluster_id"],
            "decision": auth_dec,
            "reported_profit": reported,
            "false_arb": False,
            "fake_profit_usd": 0.0,
            "missed_opportunity": (not is_rule_trap and full_true_profit > 1.0 and reported < full_true_profit - 1.0),
            "overestimation_usd": 0.0,
            "true_valid_profit_usd": reported if not is_rule_trap else 0.0,
        }
    elif variant == "4_simplified_lp":
        ok, _, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
        simple_mkts = _simplify_markets_l0_uncapped(markets)
        opt = solve_arbitrage_lp(simple_mkts, feas, infeas, budget=budget, fee_rate_override=0.0)
        auth = evaluate_authority(bundle["verification"], opt, is_graph_consistent=ok)
        reported = opt.guaranteed_min_profit
    else:
        raise ValueError(variant)

    false_arb = bool(is_rule_trap and auth.decision in ("AUTO_EXECUTE", "HUMAN_APPROVAL"))
    fake_profit = reported if false_arb else 0.0
    overest = max(0.0, round(reported - full_true_profit, 2)) if not is_rule_trap else 0.0
    missed = bool(not is_rule_trap and full_true_profit > 1.0 and reported < full_true_profit - 1.0)
    true_valid = min(reported, full_true_profit) if (not is_rule_trap and auth.decision in ("AUTO_EXECUTE", "HUMAN_APPROVAL")) else 0.0

    return {
        "cluster_id": bundle["cluster_id"],
        "decision": auth.decision,
        "reported_profit": round(reported, 2),
        "false_arb": false_arb,
        "fake_profit_usd": round(fake_profit, 2),
        "missed_opportunity": missed,
        "overestimation_usd": overest,
        "true_valid_profit_usd": round(true_valid, 2),
    }


async def main() -> None:
    t0 = time.time()
    run_ts = datetime.now(timezone.utc).isoformat()
    print(f"=== LogicArb Forward Scan, 4-Variant Ablation & Gold-Set Export ({run_ts}) ===")

    bundles: List[Dict[str, Any]] = []
    gold_pairs: List[Dict[str, Any]] = []

    # 1) Curated stress-test scenarios
    curated = build_curated_scenarios()
    for c in curated:
        raw_edges = [e for e in c.edges if e.inferred_by != "Z3_TRANSITIVE"]
        clean_edges = [e.model_copy(update={"rejected": False}) for e in raw_edges]
        bundles.append({
            "cluster_id": c.cluster_id,
            "source": "curated",
            "markets": c.markets,
            "clean_edges": clean_edges,
            "verification": c.verification,
            "verified_edges": raw_edges,
            "is_rule_trap": (c.verification.ambiguity == "INCOMPATIBLE"),
            "full_true_profit": c.optimization.guaranteed_min_profit if c.verification.ambiguity != "INCOMPATIBLE" else 0.0,
        })

    # 2) Live Polymarket non-negRisk clusters (uses SHA-256 disk LLM cache!)
    live_raw = await fetch_non_negrisk_live_clusters(max_events=8)
    print(f"Fetched {len(live_raw)} live non-negRisk Polymarket clusters.")
    latency_records: List[Dict[str, float]] = []

    for cid, title, markets, clob_fetch_ms in live_raw:
        t_disc = time.perf_counter()
        raw_edges = await discover_logical_relations(markets)
        llm_discovery_ms = round((time.perf_counter() - t_disc) * 1000.0, 2)

        t_guard = time.perf_counter()
        clean_edges, det_rej = filter_deterministic_edge_errors(markets, raw_edges)
        guard_ms = (time.perf_counter() - t_guard) * 1000.0

        t_ver = time.perf_counter()
        verification, verified_edges = await verify_resolution_rules_adversarially(
            markets, clean_edges + det_rej
        )
        llm_verifier_ms = round((time.perf_counter() - t_ver) * 1000.0, 2)

        t_solve = time.perf_counter()
        ok, final_edges, feas, infeas = build_logic_graph_and_states(markets, verified_edges)
        opt = solve_arbitrage_lp(markets, feas, infeas, budget=100.0)
        auth = evaluate_authority(verification, opt, is_graph_consistent=ok)
        cert = build_proof_certificate(final_edges, verification, opt, auth)
        z3_lp_gate_ms = round(guard_ms + (time.perf_counter() - t_solve) * 1000.0, 2)

        data_to_submit_ms = round(clob_fetch_ms + z3_lp_gate_ms, 2)
        total_e2e_ms = round(clob_fetch_ms + llm_discovery_ms + llm_verifier_ms + z3_lp_gate_ms, 2)

        lat = {
            "clob_fetch_ms": clob_fetch_ms,
            "llm_discovery_ms": llm_discovery_ms,
            "llm_verifier_ms": llm_verifier_ms,
            "z3_lp_gate_ms": z3_lp_gate_ms,
            "data_to_submit_ms": data_to_submit_ms,
            "total_e2e_ms": total_e2e_ms,
        }
        latency_records.append(lat)

        # Append prospective forward snapshot with latency breakdown
        snap = {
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
            "latency_ms": lat,
        }
        snap["snapshot_sha256"] = hashlib.sha256(json.dumps(snap, sort_keys=True).encode()).hexdigest()[:16]
        with FORWARD_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(snap) + "\n")

        print(
            f"  [LIVE] {title[:40]:40s} | hot={data_to_submit_ms:6.1f}ms (z3+lp={z3_lp_gate_ms:5.1f}ms) "
            f"| ver={verification.ambiguity:9s} | t*=${opt.guaranteed_min_profit:.2f} -> {auth.decision}"
        )

        bundles.append({
            "cluster_id": cid,
            "source": "live",
            "markets": markets,
            "clean_edges": clean_edges,
            "verification": verification,
            "verified_edges": verified_edges,
            "is_rule_trap": (verification.ambiguity == "INCOMPATIBLE"),
            "full_true_profit": opt.guaranteed_min_profit if verification.ambiguity != "INCOMPATIBLE" else 0.0,
        })

        for i in range(len(markets)):
            for j in range(i + 1, len(markets)):
                if len(gold_pairs) >= 25:
                    break
                ma, mb = markets[i], markets[j]
                gold_pairs.append({
                    "pair_id": f"{cid}__{ma.id}_{mb.id}",
                    "event_title": title,
                    "market_a": {"id": ma.id, "question": ma.question, "end_date": ma.end_date, "rules_text": ma.rules_text},
                    "market_b": {"id": mb.id, "question": mb.question, "end_date": mb.end_date, "rules_text": mb.rules_text},
                    "human_relation": "TODO: A_IMPLIES_B | B_IMPLIES_A | MUTEX | EQUIV | NONE",
                    "human_rule_compatible": None,
                    "human_notes": "",
                })

    if not GOLD_TEMPLATE.exists():
        GOLD_TEMPLATE.write_text(json.dumps(gold_pairs, indent=2), encoding="utf-8")

    # Compute latency summary
    def _avg(key: str) -> float:
        return round(sum(r[key] for r in latency_records) / len(latency_records), 2) if latency_records else 0.0

    def _max(key: str) -> float:
        return round(max(r[key] for r in latency_records), 2) if latency_records else 0.0

    latency_summary = {
        "avg_clob_fetch_ms": _avg("clob_fetch_ms"),
        "avg_z3_lp_gate_ms": _avg("z3_lp_gate_ms"),
        "max_z3_lp_gate_ms": _max("z3_lp_gate_ms"),
        "avg_data_to_submit_ms": _avg("data_to_submit_ms"),
        "avg_llm_cached_or_cold_ms": round(_avg("llm_discovery_ms") + _avg("llm_verifier_ms"), 2),
        "avg_total_e2e_ms": _avg("total_e2e_ms"),
    }

    # 3) Run the 4 clean ablation configs
    variants = [
        ("1_full_system", "LogicArb (Full System)"),
        ("2_wo_verifier", "w/o Adversarial Verifier"),
        ("3_wo_z3_pairwise_only", "w/o Z3 Global Graph (Pairwise-Only)"),
        ("4_simplified_lp", "Simplified LP (L0-Only, Uncapped, Fee=0)"),
    ]

    summary_rows = []
    details_map: Dict[str, List[dict]] = {}
    for v_key, v_label in variants:
        rows = [evaluate_variant_on_bundle(v_key, b, b["full_true_profit"]) for b in bundles]
        details_map[v_key] = rows
        summary_rows.append({
            "variant_key": v_key,
            "variant_label": v_label,
            "clusters_evaluated": len(rows),
            "false_arb_count": sum(1 for r in rows if r["false_arb"]),
            "fake_profit_usd": round(sum(r["fake_profit_usd"] for r in rows), 2),
            "missed_opportunities": sum(1 for r in rows if r["missed_opportunity"]),
            "profit_overestimation_usd": round(sum(r["overestimation_usd"] for r in rows), 2),
            "true_valid_profit_usd": round(sum(r["true_valid_profit_usd"] for r in rows), 2),
        })

    report = {
        "generated_at": run_ts,
        "elapsed_seconds": round(time.time() - t0, 2),
        "dataset": {
            "total_clusters": len(bundles),
            "live_polymarket_clusters": len(live_raw),
            "curated_stress_clusters": len(curated),
            "gold_set_pairs_exported": len(gold_pairs),
        },
        "latency_summary_ms": latency_summary,
        "summary": summary_rows,
        "details": details_map,
    }
    ABLATION_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

    md = [
        "# LogicArb Controlled Ablation & Prospective Forward Evidence",
        "",
        f"- **Generated At (UTC)**: `{run_ts}`",
        f"- **Benchmark Set**: `{len(bundles)}` clusters (`{len(live_raw)}` real live non-`negRisk` Polymarket clusters + `{len(curated)}` curated stress scenarios)",
        f"- **Hot-Path Latency (Data Arrival -> Order Submission)**: avg **`{latency_summary['avg_data_to_submit_ms']:.1f} ms`** "
        f"(CLOB L2 fetch `{latency_summary['avg_clob_fetch_ms']:.1f} ms` + Z3/LP/Gate **`{latency_summary['avg_z3_lp_gate_ms']:.1f} ms`**, max `{latency_summary['max_z3_lp_gate_ms']:.1f} ms`)",
        f"- **Gold-Set Template Exported**: `{len(gold_pairs)}` real market pairs in `backend/evidence/gold_set_template.json`",
        "",
        "## 4-Variant Ablation Table",
        "",
        "| Configuration | False Arb Count ↓ | Fake Profit ($) ↓ | Missed Multi-Hop Opps ↓ | Profit Overestimation ($) ↓ | True Executable Profit ($) ↑ |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in summary_rows:
        md.append(
            f"| **{r['variant_label']}** | {r['false_arb_count']} | ${r['fake_profit_usd']:.2f} | "
            f"{r['missed_opportunities']} | +${r['profit_overestimation_usd']:.2f} | ${r['true_valid_profit_usd']:.2f} |"
        )
    md.append("")
    ABLATION_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(
        f"\nHot-Path Latency Summary: avg data->submit = {latency_summary['avg_data_to_submit_ms']:.1f}ms "
        f"(CLOB={latency_summary['avg_clob_fetch_ms']:.1f}ms, Z3+LP+Gate={latency_summary['avg_z3_lp_gate_ms']:.1f}ms)"
    )


if __name__ == "__main__":
    asyncio.run(main())
