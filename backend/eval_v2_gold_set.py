#!/usr/bin/env python3
"""
Evaluates LogicArb's Discovery + Deterministic Guardrail + Adversarial Verifier
on the 46-pair V2 Multi-Logic Benchmark (non-temporal categories).

Outputs:
  - backend/evidence/gold_set_v2_eval.json
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents import discover_logical_relations, verify_resolution_rules_adversarially  # noqa: E402
from app.logic_graph import filter_deterministic_edge_errors  # noqa: E402
from app.schemas import MarketInfo  # noqa: E402

EVIDENCE_DIR = BACKEND_DIR / "evidence"
INPUT_PATH = EVIDENCE_DIR / "gold_set_v2_candidates.json"
OUT_PATH = EVIDENCE_DIR / "gold_set_v2_eval.json"


def to_market_info(raw: Dict[str, Any], short_id: str) -> MarketInfo:
    return MarketInfo(
        id=short_id,
        question=raw["question"],
        yes_ask=0.5,
        no_ask=0.5,
        yes_liquidity=100.0,
        no_liquidity=100.0,
        end_date=raw.get("end_date") or "",
        resolution_source=raw.get("resolution_source") or "Polymarket UMA Oracle",
        rules_text=raw.get("rules_text") or "",
        slug=raw.get("market_slug") or "",
        neg_risk=bool(raw.get("neg_risk", False)),
    )


def extract_directed_prediction(edges: list) -> str:
    """
    Maps verified surviving LogicEdge list on (m1, m2) to the predicted relation for the
    ordered query (m1 -> m2):
      - "IMPLIES"            if m1 -> m2 IMPLIES or EQUIVALENT
      - "MUTUALLY_EXCLUSIVE" if MUTUALLY_EXCLUSIVE between m1 and m2
      - "NONE"               otherwise (note: reverse edge m2 -> m1 alone counts as NONE for m1 -> m2!)
    """
    has_m1_to_m2 = False
    has_me = False
    for e in edges:
        if not getattr(e, "verified", True):
            continue
        if e.relation == "MUTUALLY_EXCLUSIVE" and {e.source, e.target} == {"m1", "m2"}:
            has_me = True
        elif e.relation == "EQUIVALENT" and {e.source, e.target} == {"m1", "m2"}:
            has_m1_to_m2 = True
        elif e.relation == "IMPLIES" and e.source == "m1" and e.target == "m2":
            has_m1_to_m2 = True
    if has_m1_to_m2:
        return "IMPLIES"
    if has_me:
        return "MUTUALLY_EXCLUSIVE"
    return "NONE"


async def eval_one(pair: Dict[str, Any], sem: asyncio.Semaphore) -> Dict[str, Any]:
    async with sem:
        m1 = to_market_info(pair["market_a"], "m1")
        m2 = to_market_info(pair["market_b"], "m2")
        markets = [m1, m2]

        t0 = time.perf_counter()
        raw_edges = await discover_logical_relations(markets)
        filtered_edges, det_drops = filter_deterministic_edge_errors(markets, raw_edges)
        if filtered_edges:
            verification, verified_edges = await verify_resolution_rules_adversarially(markets, filtered_edges)
        else:
            verification, verified_edges = None, []
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        pred = extract_directed_prediction(verified_edges)
        expected = pair["expected_relation"]
        # For RULE_TRAP, ground truth is that NO m1->m2 edge should survive!
        expected_norm = "NONE" if expected == "RULE_TRAP" else expected
        correct = pred == expected_norm

        return {
            "pair_id": pair["pair_id"],
            "category": pair["category"],
            "q_a": m1.question,
            "q_b": m2.question,
            "expected": expected,
            "expected_norm": expected_norm,
            "predicted": pred,
            "correct": correct,
            "raw_edges": [f"{e.source}->{e.target}:{e.relation}" for e in raw_edges],
            "det_drops": [f"{e.source}->{e.target}:{e.relation}" for e in det_drops],
            "surviving_edges": [
                f"{e.source}->{e.target}:{e.relation}"
                for e in verified_edges
                if getattr(e, "verified", True)
            ],
            "verifier_ambiguity": verification.ambiguity if verification else "NONE",
            "verifier_counterexample": verification.counterexample if verification else "",
            "latency_ms": elapsed_ms,
        }


async def main() -> None:
    data = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
    pairs = data["pairs"]
    sem = asyncio.Semaphore(1)

    t0 = time.perf_counter()
    results = []
    for idx, p in enumerate(pairs, 1):
        for attempt in range(5):
            try:
                res = await eval_one(p, sem)
                break
            except Exception as exc:
                if "429" in str(exc) and attempt < 4:
                    wait_s = 15 * (attempt + 1)
                    print(f"  [pair {idx}/{len(pairs)}] 429 rate limit, sleeping {wait_s}s...", flush=True)
                    await asyncio.sleep(wait_s)
                else:
                    raise
        results.append(res)
        if res["latency_ms"] > 250.0 and idx < len(pairs):
            await asyncio.sleep(4.5)
    total_sec = round(time.perf_counter() - t0, 2)

    # Compute overall & per-category stats
    by_cat: Dict[str, Dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0, "fp": 0, "fn": 0, "wrong_type": 0})
    tp = fp = fn = tn = 0

    for r in results:
        c = by_cat[r["category"]]
        c["total"] += 1
        exp = r["expected_norm"]
        pred = r["predicted"]
        if r["correct"]:
            c["correct"] += 1
            if exp == "NONE":
                tn += 1
            else:
                tp += 1
        else:
            if exp == "NONE" and pred != "NONE":
                c["fp"] += 1
                fp += 1
            elif exp != "NONE" and pred == "NONE":
                c["fn"] += 1
                fn += 1
            else:
                c["wrong_type"] += 1
                fp += 1
                fn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    acc = sum(1 for r in results if r["correct"]) / len(results)

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_pairs": len(results),
        "elapsed_sec": total_sec,
        "accuracy_pct": round(acc * 100, 1),
        "precision_pct": round(precision * 100, 1),
        "recall_pct": round(recall * 100, 1),
        "f1_pct": round(f1 * 100, 1),
        "counts": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "per_category": {
            cat: {
                **stats,
                "accuracy_pct": round(stats["correct"] / stats["total"] * 100, 1),
            }
            for cat, stats in by_cat.items()
        },
        "errors": [r for r in results if not r["correct"]],
        "all_results": results,
    }
    OUT_PATH.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"=== V2 Multi-Logic Eval ({len(results)} non-temporal pairs, {total_sec}s) ===\n"
        f"Overall: Accuracy={summary['accuracy_pct']}% | Precision={summary['precision_pct']}% | "
        f"Recall={summary['recall_pct']}% | F1={summary['f1_pct']}% (TP={tp}, FP={fp}, FN={fn}, TN={tn})\n"
    )
    print("Per-Category Breakdown:")
    for cat, st in summary["per_category"].items():
        print(
            f"  {cat:26s} | {st['correct']:2d}/{st['total']:2d} ({st['accuracy_pct']:5.1f}%) | "
            f"FP={st['fp']} FN={st['fn']} wrong_type={st['wrong_type']}"
        )

    errs = summary["errors"]
    print(f"\nErrors ({len(errs)} total):")
    for e in errs:
        print(
            f"  [#{e['pair_id']:2d} {e['category']}] exp={e['expected']} pred={e['predicted']} | "
            f"raw={e['raw_edges']} surv={e['surviving_edges']}\n"
            f"      A: {e['q_a']}\n"
            f"      B: {e['q_b']}"
        )


if __name__ == "__main__":
    asyncio.run(main())
