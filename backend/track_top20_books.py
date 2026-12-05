"""
Real-time Top-20 Highest-Volume Polymarket L2 Orderbook Tracker.

Uses Polymarket Gamma API (ordered by volume24hr DESC) + batch CLOB POST /books
to monitor structural arbitrage opportunities (Exhaustive negRisk baskets, Numeric
Threshold Nesting, and Temporal Nesting) with exact Polymarket buy-side
share-deduction fee accounting and multi-level orderbook depth sizing.

Usage:
    python3 backend/track_top20_books.py --ticks 3 --interval 5
    python3 backend/track_top20_books.py --ticks 0 --interval 10   # continuous daemon
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOKS_BATCH_URL = "https://clob.polymarket.com/books"
HEADERS = {"User-Agent": "LogicArb-Top20Tracker/1.0", "Accept": "application/json"}
DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "evidence" / "top20_volume_tracker.jsonl"


def exact_buy_eff_price(price: float, fee_rate: float) -> float:
    """
    Exact Polymarket BUY-side effective USDC cost per 1 NET share received.
    On BUY orders, Polymarket charges fee in shares:
        net_shares = gross_shares * (1 - feeRate * (1 - p))
        eff_price_per_net_share = p / (1 - feeRate * (1 - p))
    """
    if fee_rate <= 0.0 or price <= 0.0 or price >= 1.0:
        return price
    denom = 1.0 - fee_rate * (1.0 - price)
    return price / denom if denom > 0 else 1.0


def exact_buy_net_capacity(gross_size: float, price: float, fee_rate: float) -> float:
    """Net shares received if buying the entire gross_size at `price`."""
    if fee_rate <= 0.0 or price <= 0.0 or price >= 1.0:
        return gross_size
    return gross_size * (1.0 - fee_rate * (1.0 - price))


def parse_price_target(question: str) -> Optional[Tuple[str, float]]:
    ql = question.lower()
    m = re.search(r"\$([0-9,]+(?:\.[0-9]+)?)\s*([kKmM])?", question)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    suffix = (m.group(2) or "").lower()
    if suffix == "k":
        val *= 1_000.0
    elif suffix == "m":
        val *= 1_000_000.0
    if any(w in ql for w in ("dip", "drop", "below", "under", "fall")):
        return ("LOW", val)
    if any(w in ql for w in ("reach", "hit", "above", "over", "exceed")):
        return ("HIGH", val)
    return None


def parse_deadline_in_question(question: str) -> Optional[datetime]:
    m = re.search(r"by\s+([A-Z][a-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?", question)
    if not m:
        return None
    mon, day, yr = m.group(1), int(m.group(2)), int(m.group(3) or 2026)
    for fmt in ("%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(f"{mon} {day} {yr}", fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def compute_lock_days(end_date_str: str, now: datetime) -> int:
    if not end_date_str:
        return 30
    try:
        dt = datetime.fromisoformat(end_date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(1, int((dt - now).total_seconds() // 86400) + 1)
    except Exception:
        return 30


def sorted_asks(book: Optional[dict], max_levels: int = 5) -> List[Tuple[float, float]]:
    if not book or not book.get("asks"):
        return []
    out: List[Tuple[float, float]] = []
    for lvl in sorted(book["asks"], key=lambda x: float(x["price"]))[:max_levels]:
        p = float(lvl["price"])
        s = float(lvl["size"])
        if 0.0 < p < 1.0 and s > 0.0:
            out.append((p, s))
    return out


def compute_multi_level_basket_arb(
    leg_books: List[Tuple[List[Tuple[float, float]], float]],
) -> Tuple[float, float, float, float, float]:
    """
    Walks multi-level L2 ask books across k legs simultaneously to compute exact
    executable net shares, total USDC cost, and guaranteed worst-case profit
    (where 1 net share of the basket pays $1.00).

    Args:
        leg_books: list of (asks_levels, fee_rate) for each leg in the basket.

    Returns:
        (l0_raw_sum, l0_eff_sum, exec_net_shares, total_usdc_cost, total_profit)
    """
    if not leg_books or any(not lvls for lvls, _ in leg_books):
        return (9.99, 9.99, 0.0, 0.0, 0.0)

    l0_raw = sum(lvls[0][0] for lvls, _ in leg_books)
    l0_eff = sum(exact_buy_eff_price(lvls[0][0], rate) for lvls, rate in leg_books)

    # Multi-level greedy walk across all legs while marginal basket eff_cost < $1.00
    ptrs = [0] * len(leg_books)
    rem_net = [
        exact_buy_net_capacity(lvls[0][1], lvls[0][0], rate)
        for lvls, rate in leg_books
    ]
    total_net_shares = 0.0
    total_cost = 0.0

    while True:
        # Check current marginal effective cost across all legs
        marg_eff = 0.0
        for idx, (lvls, rate) in enumerate(leg_books):
            if ptrs[idx] >= len(lvls):
                return (l0_raw, l0_eff, total_net_shares, total_cost, total_net_shares - total_cost)
            p_i = lvls[ptrs[idx]][0]
            marg_eff += exact_buy_eff_price(p_i, rate)

        if marg_eff >= 1.0 - 1e-9:
            break

        step_net = min(rem_net)
        if step_net <= 1e-9:
            break

        total_net_shares += step_net
        total_cost += step_net * marg_eff

        for idx, (lvls, rate) in enumerate(leg_books):
            rem_net[idx] -= step_net
            if rem_net[idx] <= 1e-9:
                ptrs[idx] += 1
                if ptrs[idx] < len(lvls):
                    p_next, s_next = lvls[ptrs[idx]]
                    rem_net[idx] = exact_buy_net_capacity(s_next, p_next, rate)

    profit = max(0.0, total_net_shares - total_cost)
    return (l0_raw, l0_eff, total_net_shares, total_cost, profit)


async def fetch_top_events_metadata(
    client: httpx.AsyncClient,
    top_n: int = 20,
    gamma_limit: int = 60,
) -> List[Dict[str, Any]]:
    resp = await client.get(
        GAMMA_EVENTS_URL,
        params={
            "active": "true",
            "closed": "false",
            "limit": gamma_limit,
            "order": "volume24hr",
            "ascending": "false",
        },
    )
    resp.raise_for_status()
    events = resp.json()

    selected_events: List[Dict[str, Any]] = []
    for ev in events:
        live = [
            m for m in ev.get("markets", [])
            if m.get("enableOrderBook")
            and not m.get("closed", False)
            and m.get("active", True)
            and m.get("acceptingOrders", True)
            and m.get("clobTokenIds")
        ]
        if len(live) < 2:
            continue

        # For events with <= 24 markets, track ALL live markets (so negRisk baskets & full ladders are complete).
        # For giant 50+ market sports props events, take top 12 by liquidity.
        live.sort(key=lambda m: float(m.get("liquidityNum") or 0.0), reverse=True)
        chosen = live if len(live) <= 24 else live[:12]

        parsed_markets = []
        for m in chosen:
            tids = json.loads(m["clobTokenIds"])
            if len(tids) < 2:
                continue
            sched = m.get("feeSchedule") or {}
            fees_enabled = m.get("feesEnabled")
            if fees_enabled is False:
                rate = 0.0
            elif isinstance(sched, dict) and sched.get("rate") is not None:
                rate = float(sched["rate"])
            else:
                rate = 0.05 if fees_enabled else 0.0

            parsed_markets.append({
                "id": m.get("id"),
                "question": m.get("question") or "",
                "yes_tid": tids[0],
                "no_tid": tids[1],
                "fee_rate": rate,
                "end_date": m.get("endDate") or ev.get("endDate") or "",
            })

        if len(parsed_markets) >= 2:
            selected_events.append({
                "slug": ev.get("slug") or str(ev.get("id")),
                "title": ev.get("title") or "",
                "volume24hr": float(ev.get("volume24hr") or 0.0),
                "neg_risk": bool(ev.get("negRisk", False)),
                "end_date": ev.get("endDate") or "",
                "total_live_markets": len(live),
                "markets": parsed_markets,
            })

        if len(selected_events) >= top_n:
            break

    return selected_events


async def fetch_books_batch(
    client: httpx.AsyncClient,
    token_ids: List[str],
) -> Dict[str, dict]:
    books: Dict[str, dict] = {}
    tasks = []
    for i in range(0, len(token_ids), 100):
        chunk = [{"token_id": tid} for tid in token_ids[i : i + 100]]
        tasks.append(client.post(CLOB_BOOKS_BATCH_URL, json=chunk))
    responses = await asyncio.gather(*tasks, return_exceptions=True)
    for r in responses:
        if isinstance(r, httpx.Response) and r.status_code == 200:
            for b in r.json():
                books[b["asset_id"]] = b
    return books


def evaluate_events(
    events: List[Dict[str, Any]],
    books: Dict[str, dict],
    now: datetime,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []

    for ev in events:
        markets = ev["markets"]
        lock_days = compute_lock_days(ev["end_date"], now)

        # 1) Complete Exhaustive negRisk basket (Buy ALL YES)
        if ev["neg_risk"] and len(markets) == ev["total_live_markets"] and len(markets) >= 2:
            leg_books = [(sorted_asks(books.get(m["yes_tid"])), m["fee_rate"]) for m in markets]
            l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
            if l0_raw < 9.0:
                ann_roi = ((profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and profit > 0) else 0.0
                results.append({
                    "pair_key": f"{ev['slug']}::NEGRISK_ALL_YES",
                    "event_slug": ev["slug"],
                    "event_title": ev["title"],
                    "volume24hr": round(ev["volume24hr"], 2),
                    "strategy": f"NEGRISK-ALL-YES ({len(markets)} legs)",
                    "fee_rate": markets[0]["fee_rate"],
                    "l0_raw_cost": round(l0_raw, 5),
                    "l0_eff_cost": round(l0_eff, 5),
                    "exec_net_shares": round(net_sh, 2),
                    "total_usdc_cost": round(cost, 2),
                    "guaranteed_profit_usdc": round(profit, 4),
                    "lock_days": lock_days,
                    "annualized_roi_pct": round(ann_roi, 2),
                })

        # 2) Numeric Price Threshold Nesting (HIGH and LOW ladders)
        highs, lows = [], []
        for m in markets:
            pt = parse_price_target(m["question"])
            if pt:
                (highs if pt[0] == "HIGH" else lows).append((pt[1], m))

        highs.sort(key=lambda x: x[0])
        for i in range(len(highs)):
            for j in range(i + 1, len(highs)):
                v_lo, m_lo = highs[i]
                v_hi, m_hi = highs[j]
                leg_books = [
                    (sorted_asks(books.get(m_hi["no_tid"])), m_hi["fee_rate"]),
                    (sorted_asks(books.get(m_lo["yes_tid"])), m_lo["fee_rate"]),
                ]
                l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
                if l0_raw < 9.0:
                    ann_roi = ((profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and profit > 0) else 0.0
                    results.append({
                        "pair_key": f"{ev['slug']}::HIGH_{v_hi:g}_TO_{v_lo:g}",
                        "event_slug": ev["slug"],
                        "event_title": ev["title"],
                        "volume24hr": round(ev["volume24hr"], 2),
                        "strategy": f"HIGH ${v_hi:g}=>${v_lo:g}",
                        "fee_rate": max(m_hi["fee_rate"], m_lo["fee_rate"]),
                        "l0_raw_cost": round(l0_raw, 5),
                        "l0_eff_cost": round(l0_eff, 5),
                        "exec_net_shares": round(net_sh, 2),
                        "total_usdc_cost": round(cost, 2),
                        "guaranteed_profit_usdc": round(profit, 4),
                        "lock_days": lock_days,
                        "annualized_roi_pct": round(ann_roi, 2),
                    })

        lows.sort(key=lambda x: x[0])
        for i in range(len(lows)):
            for j in range(i + 1, len(lows)):
                v_lo, m_lo = lows[i]
                v_hi, m_hi = lows[j]
                leg_books = [
                    (sorted_asks(books.get(m_lo["no_tid"])), m_lo["fee_rate"]),
                    (sorted_asks(books.get(m_hi["yes_tid"])), m_hi["fee_rate"]),
                ]
                l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
                if l0_raw < 9.0:
                    ann_roi = ((profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and profit > 0) else 0.0
                    results.append({
                        "pair_key": f"{ev['slug']}::LOW_{v_lo:g}_TO_{v_hi:g}",
                        "event_slug": ev["slug"],
                        "event_title": ev["title"],
                        "volume24hr": round(ev["volume24hr"], 2),
                        "strategy": f"LOW ${v_lo:g}=>${v_hi:g}",
                        "fee_rate": max(m_lo["fee_rate"], m_hi["fee_rate"]),
                        "l0_raw_cost": round(l0_raw, 5),
                        "l0_eff_cost": round(l0_eff, 5),
                        "exec_net_shares": round(net_sh, 2),
                        "total_usdc_cost": round(cost, 2),
                        "guaranteed_profit_usdc": round(profit, 4),
                        "lock_days": lock_days,
                        "annualized_roi_pct": round(ann_roi, 2),
                    })

        # 3) Temporal Nesting (by date1 => by date2)
        dated = []
        for m in markets:
            dt = parse_deadline_in_question(m["question"])
            if dt:
                dated.append((dt, m))
        dated.sort(key=lambda x: x[0])
        for i in range(len(dated)):
            for j in range(i + 1, len(dated)):
                if dated[i][0] < dated[j][0]:
                    d1, m1 = dated[i]
                    d2, m2 = dated[j]
                    pair_lock = compute_lock_days(m2["end_date"], now)
                    leg_books = [
                        (sorted_asks(books.get(m1["no_tid"])), m1["fee_rate"]),
                        (sorted_asks(books.get(m2["yes_tid"])), m2["fee_rate"]),
                    ]
                    l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
                    if l0_raw < 9.0:
                        ann_roi = ((profit / cost) * (365.0 / pair_lock) * 100.0) if (cost > 0 and profit > 0) else 0.0
                        results.append({
                            "pair_key": f"{ev['slug']}::TIME_{d1.strftime('%Y%m%d')}_TO_{d2.strftime('%Y%m%d')}",
                            "event_slug": ev["slug"],
                            "event_title": ev["title"],
                            "volume24hr": round(ev["volume24hr"], 2),
                            "strategy": f"TIME {d1.strftime('%m/%d')}=>{d2.strftime('%m/%d')}",
                            "fee_rate": max(m1["fee_rate"], m2["fee_rate"]),
                            "l0_raw_cost": round(l0_raw, 5),
                            "l0_eff_cost": round(l0_eff, 5),
                            "exec_net_shares": round(net_sh, 2),
                            "total_usdc_cost": round(cost, 2),
                            "guaranteed_profit_usdc": round(profit, 4),
                            "lock_days": pair_lock,
                            "annualized_roi_pct": round(ann_roi, 2),
                        })

    results.sort(key=lambda x: (-x["guaranteed_profit_usdc"], x["l0_eff_cost"]))
    return results


async def run_tracker(top_n: int, ticks: int, interval_sec: float, log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    active_cross_start: Dict[str, float] = {}

    async with httpx.AsyncClient(headers=HEADERS, timeout=15.0, limits=httpx.Limits(max_connections=40)) as client:
        events = await fetch_top_events_metadata(client, top_n=top_n)
        token_ids = sorted({
            tid
            for ev in events
            for m in ev["markets"]
            for tid in (m["yes_tid"], m["no_tid"])
        })
        print(
            f"[Top-{len(events)} Tracker] Monitoring {len(token_ids)} live L2 orderbooks "
            f"(24h vol range: ${events[-1]['volume24hr']:,.0f} – ${events[0]['volume24hr']:,.0f})"
        )

        tick = 0
        while ticks == 0 or tick < ticks:
            tick += 1
            t0 = time.perf_counter()
            now = datetime.now(timezone.utc)
            books = await fetch_books_batch(client, token_ids)
            evaluated = evaluate_events(events, books, now)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            arbs = [r for r in evaluated if r["guaranteed_profit_usdc"] > 0]
            near = [r for r in evaluated if r["guaranteed_profit_usdc"] == 0 and r["l0_eff_cost"] < 1.02]

            # Track cross persistence duration
            now_mono = time.monotonic()
            current_arb_keys = {r["pair_key"] for r in arbs}
            for r in arbs:
                k = r["pair_key"]
                if k not in active_cross_start:
                    active_cross_start[k] = now_mono
                r["cross_duration_sec"] = round(now_mono - active_cross_start[k], 1)
            for k in list(active_cross_start.keys()):
                if k not in current_arb_keys:
                    del active_cross_start[k]

            total_exec_profit = round(sum(r["guaranteed_profit_usdc"] for r in arbs), 4)
            record = {
                "timestamp": now.isoformat(),
                "tick": tick,
                "events_monitored": len(events),
                "orderbooks_fetched": len(books),
                "pairs_evaluated": len(evaluated),
                "latency_ms": latency_ms,
                "executable_arb_count": len(arbs),
                "near_miss_lt_102_count": len(near),
                "total_executable_profit_usdc": total_exec_profit,
                "top_arbs": arbs[:10],
                "top_near_misses": near[:5],
            }
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

            print(
                f"\n[Tick {tick} @ {now.strftime('%H:%M:%S')} UTC] "
                f"books={len(books)}/{len(token_ids)} | latency={latency_ms:.0f}ms | "
                f"ARBs={len(arbs)} (sum=${total_exec_profit:.4f}) | near(<1.02)={len(near)}"
            )
            for r in arbs[:6]:
                print(
                    f"  ARB | profit=${r['guaranteed_profit_usdc']:.4f} | net_sh={r['exec_net_shares']:6.1f} | "
                    f"cost=${r['total_usdc_cost']:7.2f} | eff=${r['l0_eff_cost']:.4f} | "
                    f"ann={r['annualized_roi_pct']:5.1f}% ({r['lock_days']}d) | "
                    f"dur={r['cross_duration_sec']:4.1f}s | {r['strategy']:24s} | {r['event_title'][:38]}"
                )

            if ticks == 0 or tick < ticks:
                await asyncio.sleep(interval_sec)


def main() -> None:
    parser = argparse.ArgumentParser(description="Track Top-20 highest-volume Polymarket L2 orderbooks.")
    parser.add_argument("--top-n", type=int, default=20, help="Number of highest-volume multi-market events.")
    parser.add_argument("--ticks", type=int, default=3, help="Number of polling ticks (0 = continuous).")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds between ticks.")
    parser.add_argument("--log", type=str, default=str(DEFAULT_LOG_PATH), help="Output JSONL log path.")
    args = parser.parse_args()
    asyncio.run(run_tracker(args.top_n, args.ticks, args.interval, Path(args.log)))


if __name__ == "__main__":
    main()
