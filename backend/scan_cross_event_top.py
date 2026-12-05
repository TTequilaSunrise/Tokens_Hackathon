"""
Broad High-Volume Cross-Event Arbitrage Scanner (Top-150 by volume24hr).

Automatically discovers cross-event logical families across Polymarket's highest-volume
active events (crypto, equities, commodities, macro, etc.), verifies matching
resolution sources & nested time windows, batch-fetches live L2 CLOB orderbooks,
and computes exact buy-side share-deduction multi-level profit + annualized ROI.

Usage:
    python3 backend/scan_cross_event_top.py --limit 150 --min-apy 5.0
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from track_top20_books import (
    CLOB_BOOKS_BATCH_URL,
    GAMMA_EVENTS_URL,
    HEADERS,
    compute_lock_days,
    compute_multi_level_basket_arb,
    fetch_books_batch,
    sorted_asks,
)

DEFAULT_OUT = Path(__file__).resolve().parent / "evidence" / "cross_event_top150.json"

MONTH_MAP = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}


def normalize_asset_from_title(title: str) -> Optional[str]:
    """Extracts the underlying asset from price-ladder event titles."""
    t = title.strip()
    m = re.match(r"(?i)^what\s+price\s+will\s+([a-z0-9\s\.\-&]+?)\s+(?:hit|reach)\b", t)
    if m:
        asset = re.sub(r"\s+", " ", m.group(1).strip().lower())
        return asset
    m2 = re.match(r"(?i)^will\s+([a-z0-9\s\.\-&]+?)\s+(?:hit|reach|dip|drop)\s+\$", t)
    if m2:
        asset = re.sub(r"\s+", " ", m2.group(1).strip().lower())
        return asset
    return None


def parse_price_direction_and_value(question: str) -> Optional[Tuple[str, float]]:
    ql = question.lower()
    m = re.search(r"\$([0-9,]+(?:\.[0-9]+)?)(?:\s*([kKmMbB])(?![a-zA-Z]))?", question)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    suf = (m.group(2) or "").lower()
    if suf == "k":
        val *= 1_000.0
    elif suf == "m":
        val *= 1_000_000.0
    elif suf == "b":
        val *= 1_000_000_000.0
    if any(w in ql for w in ("dip", "drop", "below", "under", "fall")):
        return ("LOW", val)
    if any(w in ql for w in ("reach", "hit", "above", "over", "exceed")):
        return ("HIGH", val)
    return None


def parse_iso_dt(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def infer_window_bounds(ev: dict, m: dict) -> Tuple[Optional[datetime], Optional[datetime]]:
    """
    Returns conservative (window_start_utc, window_end_utc) for a market.
    Uses market `createdAt` (or explicit 'between <Date>' in rules) as start,
    and `endDate` as end.
    """
    end_dt = parse_iso_dt(m.get("endDate") or ev.get("endDate") or "")
    start_dt = parse_iso_dt(m.get("createdAt") or ev.get("createdAt") or "")

    desc = (m.get("description") or ev.get("description") or "")
    # If rules explicitly state "between November 24, 2025, 14:00 and ...", parse that start date
    bm = re.search(r"between\s+([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})", desc)
    if bm:
        mon = MONTH_MAP.get(bm.group(1).lower())
        if mon:
            try:
                rule_start = datetime(int(bm.group(3)), mon, int(bm.group(2)), tzinfo=timezone.utc)
                if start_dt is None or rule_start < start_dt:
                    start_dt = rule_start
            except ValueError:
                pass
    return start_dt, end_dt


def is_strict_subwindow(
    start_a: Optional[datetime],
    end_a: Optional[datetime],
    start_b: Optional[datetime],
    end_b: Optional[datetime],
) -> bool:
    """
    True iff time window A is provably contained inside time window B:
      start_a >= start_b - 1h  AND  end_a <= end_b + 1h
      AND window A is strictly shorter than window B (by at least 12 hours).
    """
    if not (start_a and end_a and start_b and end_b):
        return False
    dur_a = (end_a - start_a).total_seconds()
    dur_b = (end_b - start_b).total_seconds()
    if dur_a <= 0 or dur_b <= 0:
        return False
    return (
        start_a.timestamp() >= start_b.timestamp() - 3600
        and end_a.timestamp() <= end_b.timestamp() + 3600
        and dur_b - dur_a >= 12 * 3600
    )


def normalize_oracle(src: str) -> str:
    s = (src or "").strip().lower().rstrip("/")
    return s


def same_candle_rule(desc_a: str, desc_b: str) -> bool:
    """Checks that both markets use the same candle granularity & price field (e.g. 1m High/Low)."""
    da, db = desc_a.lower(), desc_b.lower()
    for token in ("1 minute", "1m", "high", "low", "close"):
        in_a = token in da
        in_b = token in db
        if in_a != in_b:
            return False
    return True


async def fetch_top_events(client: httpx.AsyncClient, limit: int = 150) -> List[dict]:
    events: List[dict] = []
    page_size = 50
    for offset in range(0, limit, page_size):
        batch = min(page_size, limit - offset)
        resp = await client.get(
            GAMMA_EVENTS_URL,
            params={
                "active": "true",
                "closed": "false",
                "limit": batch,
                "offset": offset,
                "order": "volume24hr",
                "ascending": "false",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        if not data:
            break
        events.extend(data)
    return events


async def run_scan(limit: int, min_apy: float, out_path: Path) -> None:
    t0 = time.perf_counter()
    now = datetime.now(timezone.utc)

    async with httpx.AsyncClient(headers=HEADERS, timeout=20.0, limits=httpx.Limits(max_connections=50)) as client:
        events = await fetch_top_events(client, limit=limit)

        # Group cross-event price-ladder families by (asset, normalized_oracle)
        families: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        all_tids: set[str] = set()

        for ev in events:
            title = ev.get("title") or ""
            asset = normalize_asset_from_title(title)
            if not asset:
                continue
            ev_vol = float(ev.get("volume24hr") or 0.0)
            ev_slug = ev.get("slug") or str(ev.get("id"))

            for m in ev.get("markets", []):
                if not (
                    m.get("enableOrderBook")
                    and not m.get("closed", False)
                    and m.get("active", True)
                    and m.get("acceptingOrders", True)
                    and m.get("clobTokenIds")
                ):
                    continue
                pt = parse_price_direction_and_value(m.get("question") or "")
                if not pt:
                    continue
                tids = json.loads(m["clobTokenIds"])
                if len(tids) < 2:
                    continue

                oracle = normalize_oracle(m.get("resolutionSource") or ev.get("resolutionSource") or "")
                if not oracle:
                    continue

                start_dt, end_dt = infer_window_bounds(ev, m)
                sched = m.get("feeSchedule") or {}
                fees_enabled = m.get("feesEnabled")
                rate = 0.0 if fees_enabled is False else float(sched.get("rate") or (0.05 if fees_enabled else 0.0))

                families[(asset, oracle)].append({
                    "event_slug": ev_slug,
                    "event_title": title,
                    "event_vol24": ev_vol,
                    "market_id": m.get("id"),
                    "question": m.get("question") or "",
                    "direction": pt[0],
                    "target_price": pt[1],
                    "yes_tid": tids[0],
                    "no_tid": tids[1],
                    "fee_rate": rate,
                    "oracle": oracle,
                    "start_dt": start_dt,
                    "end_dt": end_dt,
                    "end_date_str": m.get("endDate") or ev.get("endDate") or "",
                    "rules_text": (m.get("description") or ev.get("description") or "").strip(),
                })

        # Keep only families spanning >= 2 distinct event pages
        active_families = {
            k: v for k, v in families.items()
            if len({item["event_slug"] for item in v}) >= 2
        }

        for items in active_families.values():
            for it in items:
                all_tids.add(it["yes_tid"])
                all_tids.add(it["no_tid"])

        print(
            f"Scanned Top {len(events)} highest-volume events -> discovered "
            f"{len(active_families)} cross-event price-ladder families "
            f"({len(all_tids)} token orderbooks):"
        )
        for (asset, oracle), items in sorted(
            active_families.items(),
            key=lambda kv: -max(x["event_vol24"] for x in kv[1]),
        ):
            ev_titles = sorted({x["event_title"] for x in items})
            max_vol = max(x["event_vol24"] for x in items)
            print(f"  - {asset:12s} | max_ev_vol24=${max_vol:10,.0f} | events={len(ev_titles)} | mkts={len(items):2d} | {oracle[:42]}")

        books = await fetch_books_batch(client, sorted(all_tids))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Evaluate all provably valid cross-event implications (A => B)
    candidates: List[Dict[str, Any]] = []
    pairs_checked = 0

    for (asset, oracle), items in active_families.items():
        for a in items:
            for b in items:
                if a["event_slug"] == b["event_slug"]:
                    continue
                if a["direction"] != b["direction"]:
                    continue
                # Threshold monotonicity:
                # HIGH: hitting higher price in narrower window => hitting lower/equal price in wider window
                # LOW:  dipping to lower price in narrower window => dipping to higher/equal price in wider window
                if a["direction"] == "HIGH" and a["target_price"] < b["target_price"]:
                    continue
                if a["direction"] == "LOW" and a["target_price"] > b["target_price"]:
                    continue
                if not is_strict_subwindow(a["start_dt"], a["end_dt"], b["start_dt"], b["end_dt"]):
                    continue
                if not same_candle_rule(a["rules_text"], b["rules_text"]):
                    continue

                pairs_checked += 1
                leg_books = [
                    (sorted_asks(books.get(a["no_tid"]), max_levels=5), a["fee_rate"]),
                    (sorted_asks(books.get(b["yes_tid"]), max_levels=5), b["fee_rate"]),
                ]
                l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
                if l0_raw >= 9.0:
                    continue

                lock_days = compute_lock_days(b["end_date_str"], now)
                ann_roi = ((profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and profit > 0) else 0.0
                # Also compute L0-only annualized ROI so deep-but-thin-L2 doesn't hide L0 edge
                l0_ann_roi = (((1.0 - l0_eff) / l0_eff) * (365.0 / lock_days) * 100.0) if l0_eff < 1.0 else 0.0

                candidates.append({
                    "asset": asset,
                    "oracle": oracle,
                    "direction": a["direction"],
                    "leg_a_event": a["event_title"],
                    "leg_a_question": a["question"],
                    "leg_a_vol24": round(a["event_vol24"], 2),
                    "leg_b_event": b["event_title"],
                    "leg_b_question": b["question"],
                    "leg_b_vol24": round(b["event_vol24"], 2),
                    "fee_rate": max(a["fee_rate"], b["fee_rate"]),
                    "l0_raw_cost": round(l0_raw, 5),
                    "l0_eff_cost": round(l0_eff, 5),
                    "exec_net_shares": round(net_sh, 2),
                    "total_usdc_cost": round(cost, 2),
                    "guaranteed_profit_usdc": round(profit, 4),
                    "lock_days": lock_days,
                    "annualized_roi_pct": round(ann_roi, 2),
                    "l0_annualized_roi_pct": round(l0_ann_roi, 2),
                })

    arbs = sorted(
        [c for c in candidates if c["guaranteed_profit_usdc"] > 0],
        key=lambda x: (-x["annualized_roi_pct"], -x["guaranteed_profit_usdc"]),
    )
    high_apy = [c for c in arbs if c["annualized_roi_pct"] >= min_apy or c["l0_annualized_roi_pct"] >= min_apy]
    near = sorted(
        [c for c in candidates if c["guaranteed_profit_usdc"] == 0 and c["l0_eff_cost"] < 1.015],
        key=lambda x: x["l0_eff_cost"],
    )

    print(
        f"\nEvaluated {pairs_checked} strictly-verified CROSS-EVENT pairs in {elapsed_ms:.0f} ms | "
        f"ARBs={len(arbs)} (APY>={min_apy:.0f}%: {len(high_apy)}) | near(<1.015)={len(near)}\n"
    )

    if arbs:
        print("=== EXECUTABLE CROSS-EVENT ARBITRAGES (Exact Buy-Side Share-Deduction Fee) ===")
        for c in arbs[:15]:
            print(
                f"  [{c['asset'].upper():8s}] profit=${c['guaranteed_profit_usdc']:6.4f} | "
                f"cost=${c['total_usdc_cost']:7.2f} | net_sh={c['exec_net_shares']:6.1f} | "
                f"eff=${c['l0_eff_cost']:.4f} (raw=${c['l0_raw_cost']:.4f}) | "
                f"APY={c['annualized_roi_pct']:5.1f}% (L0:{c['l0_annualized_roi_pct']:5.1f}%, {c['lock_days']}d)\n"
                f"     NO : {c['leg_a_question']}  [{c['leg_a_event']}]\n"
                f"     YES: {c['leg_b_question']}  [{c['leg_b_event']}]"
            )

    if near:
        print("\n=== TIGHTEST CROSS-EVENT NEAR-MISSES (eff < $1.015, Maker-Taker candidates) ===")
        for c in near[:10]:
            print(
                f"  [{c['asset'].upper():8s}] eff=${c['l0_eff_cost']:.4f} (raw=${c['l0_raw_cost']:.4f}) | "
                f"fee={c['fee_rate']:.2f} | {c['lock_days']}d | "
                f"{c['leg_a_question'][:42]} => {c['leg_b_question'][:42]}"
            )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "timestamp": now.isoformat(),
                "events_scanned": len(events),
                "families_found": len(active_families),
                "pairs_checked": pairs_checked,
                "latency_ms": round(elapsed_ms, 1),
                "arbs": arbs,
                "near_misses": near[:30],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Broad Top-N High-Volume Cross-Event Arbitrage Scanner.")
    parser.add_argument("--limit", type=int, default=150, help="Top N active events by volume24hr.")
    parser.add_argument("--min-apy", type=float, default=5.0, help="Minimum annualized ROI highlight threshold.")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT), help="Output JSON report path.")
    args = parser.parse_args()
    asyncio.run(run_scan(args.limit, args.min_apy, Path(args.out)))


if __name__ == "__main__":
    main()
