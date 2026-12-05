"""Live Polymarket Gamma & CLOB Orderbook client (full rules_text + exact multi-level asks)."""

from __future__ import annotations

import json
from typing import List, Tuple

import httpx

from .schemas import MarketInfo, OrderbookLevel

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"
HEADERS = {"User-Agent": "LogicArb/1.0", "Accept": "application/json"}


def _parse_ask_levels(book: dict, max_levels: int = 3) -> Tuple[List[OrderbookLevel], float, float]:
    """
    Extracts exact per-level (price, size) entries from the CLOB ask book for
    piecewise-linear LP sizing (no VWAP approximation error).
    Returns: (levels, best_ask_price, total_depth_shares)
    """
    raw_asks = book.get("asks", []) or []
    if not raw_asks:
        return [], 0.99, 0.0

    sorted_asks = sorted(raw_asks, key=lambda lvl: float(lvl["price"]))[:max_levels]
    levels: List[OrderbookLevel] = []
    for lvl in sorted_asks:
        p = round(float(lvl["price"]), 4)
        s = round(float(lvl["size"]), 2)
        if s > 0 and 0.0 < p < 1.0:
            levels.append(OrderbookLevel(price=p, size=s))

    if not levels:
        return [], 0.99, 0.0

    best_ask = levels[0].price
    total_depth = round(sum(l.size for l in levels), 2)
    return levels, best_ask, total_depth


async def fetch_live_event_clusters(
    max_events: int = 2,
    max_markets_per_event: int = 4,
    gamma_limit: int = 25,
) -> List[Tuple[str, str, List[MarketInfo]]]:
    """
    Fetches active multi-market events from Polymarket Gamma API with FULL
    untruncated resolution rules and exact multi-level YES/NO CLOB ask books.
    """
    clusters: List[Tuple[str, str, List[MarketInfo]]] = []

    async with httpx.AsyncClient(headers=HEADERS, timeout=10.0) as client:
        resp = await client.get(
            GAMMA_EVENTS_URL,
            params={"active": "true", "closed": "false", "limit": gamma_limit},
        )
        resp.raise_for_status()
        events = resp.json()

        for ev in events:
            if len(clusters) >= max_events:
                break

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
            selected = live_raw[:max_markets_per_event]

            markets: List[MarketInfo] = []
            ev_neg_risk = bool(ev.get("negRisk", False))

            for idx, m in enumerate(selected):
                try:
                    token_ids = json.loads(m["clobTokenIds"])
                    if len(token_ids) < 2:
                        continue
                    yes_resp = await client.get(CLOB_BOOK_URL, params={"token_id": token_ids[0]})
                    no_resp = await client.get(CLOB_BOOK_URL, params={"token_id": token_ids[1]})
                    if yes_resp.status_code != 200 or no_resp.status_code != 200:
                        continue
                    yes_levels, yes_best, yes_depth = _parse_ask_levels(yes_resp.json(), max_levels=10)
                    no_levels, no_best, no_depth = _parse_ask_levels(no_resp.json(), max_levels=10)
                except Exception:
                    continue

                short_id = f"m{idx + 1}"
                # Keep COMPLETE resolution description without truncation!
                full_rules = (m.get("description") or ev.get("description") or "").strip()
                fees_enabled = m.get("feesEnabled")
                fee_sched = m.get("feeSchedule") or {}
                if fees_enabled is False:
                    m_fee_rate = 0.0
                    m_fee_exp = 1.0
                elif isinstance(fee_sched, dict) and fee_sched.get("rate") is not None:
                    m_fee_rate = float(fee_sched.get("rate", 0.0))
                    m_fee_exp = float(fee_sched.get("exponent", 1.0))
                else:
                    # Conservative fallback if feeSchedule omitted on fee-enabled market
                    m_fee_rate = 0.05 if fees_enabled else 0.0
                    m_fee_exp = 1.0

                markets.append(
                    MarketInfo(
                        id=short_id,
                        question=m.get("question") or m.get("groupItemTitle") or short_id,
                        yes_ask=yes_best,
                        no_ask=no_best,
                        yes_liquidity=yes_depth,
                        no_liquidity=no_depth,
                        yes_asks=yes_levels,
                        no_asks=no_levels,
                        resolution_source=m.get("resolutionSource") or ev.get("resolutionSource") or "Polymarket UMA Oracle",
                        end_date=m.get("endDate") or ev.get("endDate") or "",
                        rules_text=full_rules,
                        slug=m.get("slug") or "",
                        neg_risk=ev_neg_risk,
                        fees_enabled=bool(fees_enabled) if fees_enabled is not None else None,
                        fee_rate=m_fee_rate,
                        fee_exponent=m_fee_exp,
                    )
                )

            if len(markets) >= 2:
                cluster_id = ev.get("slug") or f"poly_event_{ev.get('id')}"
                clusters.append((cluster_id, ev.get("title") or cluster_id, markets))

    return clusters


async def fetch_cross_event_semantic_clusters() -> List[Tuple[str, str, List[MarketInfo]]]:
    """
    Retrieves live cross-event semantic clusters by linking contracts across distinct
    Polymarket event pages (e.g., 2028 Presidential Winner x 2028 Winning Party)
    for non-temporal IMPLIES + MUTUALLY_EXCLUSIVE discovery.
    """
    clusters: List[Tuple[str, str, List[MarketInfo]]] = []
    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0) as client:
        events = []
        for offset in (0, 50, 100, 150):
            resp = await client.get(
                GAMMA_EVENTS_URL,
                params={"active": "true", "closed": "false", "limit": 50, "offset": offset},
            )
            if resp.status_code == 200:
                events.extend(resp.json())

        def find_market(ev_substr: str, q_substr: str):
            for ev in events:
                if ev_substr.lower() in (ev.get("title") or "").lower():
                    for m in ev.get("markets", []):
                        if (
                            not m.get("closed", False)
                            and m.get("enableOrderBook")
                            and m.get("clobTokenIds")
                            and q_substr.lower() in (m.get("question") or "").lower()
                        ):
                            return ev, m
            return None, None

        async def enrich(mid: str, ev: dict, m: dict) -> MarketInfo | None:
            try:
                tids = json.loads(m["clobTokenIds"])
                if len(tids) < 2:
                    return None
                yr = await client.get(CLOB_BOOK_URL, params={"token_id": tids[0]})
                nr = await client.get(CLOB_BOOK_URL, params={"token_id": tids[1]})
                if yr.status_code != 200 or nr.status_code != 200:
                    return None
                y_lvls, y_best, y_depth = _parse_ask_levels(yr.json(), max_levels=10)
                n_lvls, n_best, n_depth = _parse_ask_levels(nr.json(), max_levels=10)
                fees_enabled = m.get("feesEnabled")
                fee_sched = m.get("feeSchedule") or {}
                if fees_enabled is False:
                    m_fee_rate, m_fee_exp = 0.0, 1.0
                elif isinstance(fee_sched, dict) and fee_sched.get("rate") is not None:
                    m_fee_rate = float(fee_sched.get("rate", 0.0))
                    m_fee_exp = float(fee_sched.get("exponent", 1.0))
                else:
                    m_fee_rate, m_fee_exp = (0.05 if fees_enabled else 0.0), 1.0

                return MarketInfo(
                    id=mid,
                    question=m.get("question") or mid,
                    yes_ask=y_best,
                    no_ask=n_best,
                    yes_liquidity=y_depth,
                    no_liquidity=n_depth,
                    yes_asks=y_lvls,
                    no_asks=n_lvls,
                    resolution_source=m.get("resolutionSource") or ev.get("resolutionSource") or "Polymarket UMA Oracle",
                    end_date=m.get("endDate") or ev.get("endDate") or "",
                    rules_text=(m.get("description") or ev.get("description") or "").strip(),
                    slug=m.get("slug") or "",
                    neg_risk=False,
                    fees_enabled=bool(fees_enabled) if fees_enabled is not None else None,
                    fee_rate=m_fee_rate,
                    fee_exponent=m_fee_exp,
                )
            except Exception:
                return None

        # Cross-Event Cluster: 2028 Presidential Candidate Winner x Winning Party
        targets = [
            find_market("Presidential Election Winner 2028", "Gavin Newsom"),
            find_market("Which party wins 2028", "Democrats"),
            find_market("Presidential Election Winner 2028", "JD Vance"),
            find_market("Which party wins 2028", "Republicans"),
        ]
        mkts: List[MarketInfo] = []
        for idx, (ev, m) in enumerate(targets, 1):
            if ev and m:
                enriched = await enrich(f"m{idx}", ev, m)
                if enriched:
                    mkts.append(enriched)
        if len(mkts) >= 2:
            clusters.append(
                (
                    "cross_event_2028_candidate_party",
                    "Cross-Event: 2028 US Presidential Candidate × Party",
                    mkts,
                )
            )

    return clusters

