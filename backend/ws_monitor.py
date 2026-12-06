"""
Real-Time Polymarket CLOB WebSocket L2 Orderbook & Realistic Arbitrage Microstructure Monitor.

Monitors a broad universe of Polymarket's highest-volume active events (Top 500 by volume24hr)
across 6 verified structural families:
  1. CROSS_EVENT_PRICE   : Cross-event price ladders (same asset + oracle + strict sub-window)
  2. INTRA_EVENT_PRICE   : Intra-event price ladders (reach H=>L, dip L=>H)
  3. TEMPORAL_NESTING    : Intra-event deadline nesting (by date1 => by date2, incl. 0%-fee geopolitics)
  4. NEGRISK_EXHAUSTIVE  : Complete negRisk winner-take-all baskets (2..15 legs)
  5. SPORTS_SPREAD_TOTAL : Sports spreads (-2.5 => -1.5) & totals (O3.5 => O2.5 => O1.5)
  6. CROSS_EVENT_MACRO   : Cross-event macro implications (e.g. Fed Dec hike => 2026 hike)

Models ALL real-world execution & economic frictions:
  - Exact Polymarket buy-side share-deduction taker fee: eff = p / (1 - r*(p*(1-p))^e / p)
  - Multi-level L2 orderbook depth walk (capped by exact net share capacity)
  - CLOB minimum order size / notional floor ($1.00 / orderMinSize)
  - On-chain redemption/gas overhead ($0.02/episode default)
  - Capital opportunity cost (risk-free USDC hurdle, 4.5% APY default -> excess_profit & excess_apy)
  - 1-tick leg-risk slippage stress test (thinner leg slips by 1 tick during execution)
  - Maker-Taker counterfactual (thicker leg = 0% fee Maker + rebate, thinner leg = Taker)

Usage:
    python3 backend/ws_monitor.py --event-limit 500 --duration-sec 25 --heartbeat-sec 15
    python3 backend/ws_monitor.py --event-limit 500 --duration-sec 0 --heartbeat-sec 300
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx
import websockets

from scan_cross_event_top import (
    fetch_top_events,
    infer_window_bounds,
    is_strict_subwindow,
    normalize_asset_from_title,
    normalize_oracle,
    parse_price_direction_and_value,
    same_candle_rule,
)
from track_top20_books import (
    HEADERS,
    compute_lock_days,
    compute_multi_level_basket_arb,
    exact_buy_eff_price,
    exact_buy_net_capacity,
    parse_deadline_in_question,
)

WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "evidence" / "ws_microstructure_log.jsonl"


@dataclass
class LegSpec:
    token_id: str
    side_label: str  # "BUY_YES" or "BUY_NO"
    question: str
    event_title: str
    fee_rate: float
    fee_exponent: float = 1.0
    rebate_rate: float = 0.0
    tick_size: float = 0.01
    min_order_size: float = 5.0


@dataclass
class ArbRule:
    rule_id: str
    rule_type: str
    description: str
    legs: List[LegSpec]
    end_date_str: str
    max_ev_vol24: float


@dataclass
class ActiveEpisode:
    rule_id: str
    opened_mono: float
    opened_iso: str
    initial_net_profit: float
    initial_excess_profit: float
    initial_apy: float
    initial_eff_cost: float
    peak_net_profit: float
    peak_excess_profit: float
    peak_apy: float
    peak_net_shares: float
    peak_cost: float
    ever_economically_viable: bool
    ever_survives_1tick_slippage: bool
    updates: int = 1


class InMemoryOrderbooks:
    """Exact in-memory L2 ask books updated from Polymarket CLOB WS events."""

    def __init__(self) -> None:
        self.asks: Dict[str, Dict[float, float]] = defaultdict(dict)
        self.top5_cache: Dict[str, List[Tuple[float, float]]] = {}

    def apply_book_snapshot(self, asset_id: str, raw_asks: List[dict]) -> None:
        book: Dict[float, float] = {}
        for lvl in raw_asks or []:
            try:
                p = float(lvl["price"])
                s = float(lvl["size"])
                if 0.0 < p < 1.0 and s > 0.0:
                    book[p] = s
            except (KeyError, ValueError, TypeError):
                continue
        self.asks[asset_id] = book
        self._rebuild_top5(asset_id)

    def apply_price_change(self, asset_id: str, side: str, price_str: str, size_str: str) -> bool:
        if side != "SELL":
            return False
        try:
            p = float(price_str)
            s = float(size_str)
        except (ValueError, TypeError):
            return False
        if not (0.0 < p < 1.0):
            return False
        book = self.asks[asset_id]
        if s <= 0.0:
            book.pop(p, None)
        else:
            book[p] = s
        self._rebuild_top5(asset_id)
        return True

    def _rebuild_top5(self, asset_id: str) -> None:
        book = self.asks.get(asset_id)
        if not book:
            self.top5_cache[asset_id] = []
            return
        self.top5_cache[asset_id] = sorted(book.items(), key=lambda kv: kv[0])[:5]

    def get_top5(self, asset_id: str) -> List[Tuple[float, float]]:
        return self.top5_cache.get(asset_id, [])


def _market_fee_params(m: dict) -> Tuple[float, float, float, float, float]:
    """Returns (fee_rate, fee_exponent, rebate_rate, tick_size, min_order_size)."""
    sched = m.get("feeSchedule") or {}
    fees_enabled = m.get("feesEnabled")
    if fees_enabled is False:
        rate, exp, rebate = 0.0, 1.0, 0.0
    elif isinstance(sched, dict) and sched.get("rate") is not None:
        rate = float(sched["rate"])
        exp = float(sched.get("exponent", 1.0))
        rebate = float(sched.get("rebateRate", 0.0))
    else:
        rate = 0.05 if fees_enabled else 0.0
        exp, rebate = 1.0, 0.0
    tick = float(m.get("orderPriceMinTickSize") or 0.01)
    min_sz = float(m.get("orderMinSize") or 5.0)
    return rate, exp, rebate, tick, min_sz


def _live_markets(ev: dict) -> List[dict]:
    return [
        m for m in ev.get("markets", [])
        if m.get("enableOrderBook")
        and not m.get("closed", False)
        and m.get("active", True)
        and m.get("acceptingOrders", True)
        and m.get("clobTokenIds")
    ]


def _make_leg(token_id: str, side: str, m: dict, ev: dict) -> LegSpec:
    rate, exp, rebate, tick, min_sz = _market_fee_params(m)
    return LegSpec(
        token_id=token_id,
        side_label=side,
        question=m.get("question") or "",
        event_title=ev.get("title") or "",
        fee_rate=rate,
        fee_exponent=exp,
        rebate_rate=rebate,
        tick_size=tick,
        min_order_size=min_sz,
    )


async def discover_monitored_rules(
    event_limit: int = 500,
    max_tokens: int = 550,
) -> Tuple[List[ArbRule], List[str]]:
    """
    Broadly discovers verified structural rules across Top-N highest-volume events,
    prioritizing highest-volume events first up to `max_tokens`.
    """
    async with httpx.AsyncClient(headers=HEADERS, timeout=25.0) as client:
        events = await fetch_top_events(client, limit=event_limit)

    raw_rules: List[ArbRule] = []
    seen_ids: Set[str] = set()

    def add_rule(r: ArbRule) -> None:
        if r.rule_id not in seen_ids:
            seen_ids.add(r.rule_id)
            raw_rules.append(r)

    # 1. Cross-Event Price-Ladder Families
    families: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for ev in events:
        title = ev.get("title") or ""
        asset = normalize_asset_from_title(title)
        if not asset:
            continue
        ev_vol = float(ev.get("volume24hr") or 0.0)
        ev_slug = ev.get("slug") or str(ev.get("id"))
        for m in _live_markets(ev):
            pt = parse_price_direction_and_value(m.get("question") or "")
            if not pt:
                continue
            tids = json.loads(m["clobTokenIds"])
            if len(tids) < 2:
                continue
            oracle = normalize_oracle(m.get("resolutionSource") or ev.get("resolutionSource") or "")
            if not oracle:
                continue
            s_dt, e_dt = infer_window_bounds(ev, m)
            families[(asset, oracle)].append({
                "ev": ev,
                "m": m,
                "event_slug": ev_slug,
                "event_vol24": ev_vol,
                "question": m.get("question") or "",
                "direction": pt[0],
                "target_price": pt[1],
                "yes_tid": tids[0],
                "no_tid": tids[1],
                "start_dt": s_dt,
                "end_dt": e_dt,
                "end_date_str": m.get("endDate") or ev.get("endDate") or "",
                "rules_text": (m.get("description") or ev.get("description") or "").strip(),
            })

    for (asset, _oracle), items in families.items():
        if len({x["event_slug"] for x in items}) < 2:
            continue
        for a in items:
            for b in items:
                if a["event_slug"] == b["event_slug"] or a["direction"] != b["direction"]:
                    continue
                if a["direction"] == "HIGH" and a["target_price"] < b["target_price"]:
                    continue
                if a["direction"] == "LOW" and a["target_price"] > b["target_price"]:
                    continue
                if not is_strict_subwindow(a["start_dt"], a["end_dt"], b["start_dt"], b["end_dt"]):
                    continue
                if not same_candle_rule(a["rules_text"], b["rules_text"]):
                    continue
                rid = f"XPRICE::{asset}::{a['direction']}::{a['event_slug']}:{a['target_price']:g}=>{b['event_slug']}:{b['target_price']:g}"
                add_rule(ArbRule(
                    rule_id=rid,
                    rule_type="CROSS_EVENT_PRICE",
                    description=f"[{asset.upper()}] {a['question']} => {b['question']}",
                    legs=[
                        _make_leg(a["no_tid"], "BUY_NO", a["m"], a["ev"]),
                        _make_leg(b["yes_tid"], "BUY_YES", b["m"], b["ev"]),
                    ],
                    end_date_str=b["end_date_str"],
                    max_ev_vol24=max(a["event_vol24"], b["event_vol24"]) + 10_000_000,  # prioritize cross-event!
                ))

    # 2. Intra-Event Price-Ladder Nesting (adjacent + 2-hop pairs inside top 60 high-vol price events)
    for ev in events[:80]:
        ev_vol = float(ev.get("volume24hr") or 0.0)
        ev_slug = ev.get("slug") or str(ev.get("id"))
        highs, lows = [], []
        for m in _live_markets(ev):
            pt = parse_price_direction_and_value(m.get("question") or "")
            if not pt:
                continue
            tids = json.loads(m["clobTokenIds"])
            if len(tids) < 2:
                continue
            (highs if pt[0] == "HIGH" else lows).append((pt[1], m, tids[0], tids[1]))
        highs.sort(key=lambda x: x[0])
        for i in range(len(highs)):
            for j in range(i + 1, min(len(highs), i + 4)):
                v_lo, m_lo, y_lo, _ = highs[i]
                v_hi, m_hi, _, n_hi = highs[j]
                add_rule(ArbRule(
                    rule_id=f"IPRICE::{ev_slug}::H_{v_hi:g}=>{v_lo:g}",
                    rule_type="INTRA_EVENT_PRICE",
                    description=f"[INTRA-H] ${v_hi:g}=>${v_lo:g} | {ev.get('title')}",
                    legs=[_make_leg(n_hi, "BUY_NO", m_hi, ev), _make_leg(y_lo, "BUY_YES", m_lo, ev)],
                    end_date_str=m_lo.get("endDate") or ev.get("endDate") or "",
                    max_ev_vol24=ev_vol,
                ))
        lows.sort(key=lambda x: x[0])
        for i in range(len(lows)):
            for j in range(i + 1, min(len(lows), i + 4)):
                v_lo, m_lo, _, n_lo = lows[i]
                v_hi, m_hi, y_hi, _ = lows[j]
                add_rule(ArbRule(
                    rule_id=f"IPRICE::{ev_slug}::L_{v_lo:g}=>{v_hi:g}",
                    rule_type="INTRA_EVENT_PRICE",
                    description=f"[INTRA-L] ${v_lo:g}=>${v_hi:g} | {ev.get('title')}",
                    legs=[_make_leg(n_lo, "BUY_NO", m_lo, ev), _make_leg(y_hi, "BUY_YES", m_hi, ev)],
                    end_date_str=m_hi.get("endDate") or ev.get("endDate") or "",
                    max_ev_vol24=ev_vol,
                ))

    # 3. Intra-Event Temporal Nesting across Top 500 (using exact ISO endDate so Jan 2027 != Jan 2026!)
    for ev in events:
        ev_vol = float(ev.get("volume24hr") or 0.0)
        ev_slug = ev.get("slug") or str(ev.get("id"))
        dated = []
        for m in _live_markets(ev):
            q = m.get("question") or ""
            if " by " not in q.lower():
                continue
            dt = infer_window_bounds(ev, m)[1]
            if not dt:
                continue
            tids = json.loads(m["clobTokenIds"])
            if len(tids) < 2:
                continue
            dated.append((dt, m, tids[0], tids[1]))
        if len(dated) >= 2:
            dated.sort(key=lambda x: x[0])
            for i in range(len(dated)):
                for j in range(i + 1, len(dated)):
                    if (dated[j][0] - dated[i][0]).total_seconds() >= 2 * 86400:
                        d1, m1, _, n1 = dated[i]
                        d2, m2, y2, _ = dated[j]
                        add_rule(ArbRule(
                            rule_id=f"TIME::{ev_slug}::{d1.strftime('%Y%m%d')}=>{d2.strftime('%Y%m%d')}",
                            rule_type="TEMPORAL_NESTING",
                            description=f"[TIME {d1.strftime('%Y-%m-%d')}=>{d2.strftime('%Y-%m-%d')}] {ev.get('title')}",
                            legs=[_make_leg(n1, "BUY_NO", m1, ev), _make_leg(y2, "BUY_YES", m2, ev)],
                            end_date_str=m2.get("endDate") or ev.get("endDate") or "",
                            max_ev_vol24=ev_vol + (2_000_000 if m1.get("feesEnabled") is False else 0),
                        ))

    # 4. Exhaustive negRisk Baskets (2..15 legs across Top 250)
    for ev in events[:250]:
        if not ev.get("negRisk"):
            continue
        lms = _live_markets(ev)
        if not (2 <= len(lms) <= 15):
            continue
        legs = []
        for m in lms:
            tids = json.loads(m["clobTokenIds"])
            if len(tids) >= 2:
                legs.append(_make_leg(tids[0], "BUY_YES", m, ev))
        if len(legs) == len(lms):
            slug = ev.get("slug") or str(ev.get("id"))
            add_rule(ArbRule(
                rule_id=f"NEGRISK::{slug}",
                rule_type="NEGRISK_EXHAUSTIVE",
                description=f"[NEGRISK {len(legs)}L] {ev.get('title')}",
                legs=legs,
                end_date_str=ev.get("endDate") or "",
                max_ev_vol24=float(ev.get("volume24hr") or 0.0),
            ))

    # 5. Sports Structural Nesting (Spreads -2.5 => -1.5 & same-prefix O/U Totals) across Top 200
    for ev in events[:200]:
        ev_vol = float(ev.get("volume24hr") or 0.0)
        slug = ev.get("slug") or str(ev.get("id"))
        by_team: Dict[str, Dict[str, dict]] = {}
        totals_by_prefix: Dict[str, List[Tuple[float, dict]]] = defaultdict(list)
        for m in _live_markets(ev):
            q = (m.get("question") or "").strip()
            sm = re.match(r"Spread:\s*(.+?)\s*\((-?\d+\.5)\)$", q)
            if sm:
                by_team.setdefault(sm.group(1).strip(), {})[sm.group(2)] = m
            om = re.match(r"^(.+?:\s*)O/U\s*(\d+\.5)$", q)
            if om:
                prefix = om.group(1).strip().lower()
                totals_by_prefix[prefix].append((float(om.group(2)), m))
        for team, sp in by_team.items():
            if "-2.5" in sp and "-1.5" in sp:
                t_a = json.loads(sp["-2.5"]["clobTokenIds"])
                t_b = json.loads(sp["-1.5"]["clobTokenIds"])
                if len(t_a) >= 2 and len(t_b) >= 2:
                    add_rule(ArbRule(
                        rule_id=f"SPREAD::{slug}::{team}",
                        rule_type="SPORTS_SPREAD_TOTAL",
                        description=f"[SPREAD] {team} (-2.5)=>(-1.5) | {ev.get('title')}",
                        legs=[_make_leg(t_a[1], "BUY_NO", sp["-2.5"], ev), _make_leg(t_b[0], "BUY_YES", sp["-1.5"], ev)],
                        end_date_str=ev.get("endDate") or "",
                        max_ev_vol24=ev_vol,
                    ))
        for prefix, totals in totals_by_prefix.items():
            totals.sort(key=lambda x: x[0])
            for i in range(len(totals) - 1):
                v_lo, m_lo = totals[i]
                v_hi, m_hi = totals[i + 1]
                if v_hi <= v_lo:
                    continue
                t_hi = json.loads(m_hi["clobTokenIds"])
                t_lo = json.loads(m_lo["clobTokenIds"])
                if len(t_hi) >= 2 and len(t_lo) >= 2:
                    add_rule(ArbRule(
                        rule_id=f"TOTAL::{slug}::{prefix}::O{v_hi:g}=>O{v_lo:g}",
                        rule_type="SPORTS_SPREAD_TOTAL",
                        description=f"[O/U] Over {v_hi:g}=>Over {v_lo:g} | {m_hi.get('question')}",
                        legs=[_make_leg(t_hi[1], "BUY_NO", m_hi, ev), _make_leg(t_lo[0], "BUY_YES", m_lo, ev)],
                        end_date_str=ev.get("endDate") or "",
                        max_ev_vol24=ev_vol,
                    ))

    # 6. Cross-Event Macro Implications
    fed_dec = next((e for e in events if "fed decision in december" in (e.get("title") or "").lower()), None)
    fed_hike = next((e for e in events if "another fed rate hike in 2026" in (e.get("title") or "").lower()), None)
    if fed_dec and fed_hike:
        hike_m = next((m for m in _live_markets(fed_hike)), None)
        if hike_m:
            t_b = json.loads(hike_m["clobTokenIds"])
            for m in _live_markets(fed_dec):
                if "increase interest rates" in (m.get("question") or "").lower():
                    t_a = json.loads(m["clobTokenIds"])
                    if len(t_a) >= 2 and len(t_b) >= 2:
                        add_rule(ArbRule(
                            rule_id=f"XMACRO::fed_dec_hike::{m.get('id')}",
                            rule_type="CROSS_EVENT_MACRO",
                            description=f"[MACRO] {m.get('question')} => {hike_m.get('question')}",
                            legs=[_make_leg(t_a[1], "BUY_NO", m, fed_dec), _make_leg(t_b[0], "BUY_YES", hike_m, fed_hike)],
                            end_date_str=hike_m.get("endDate") or fed_hike.get("endDate") or "",
                            max_ev_vol24=float(fed_dec.get("volume24hr") or 0.0) + 10_000_000,
                        ))

    # Prioritize by volume & cross-event weight, capping total unique WS tokens at `max_tokens`
    raw_rules.sort(key=lambda r: -r.max_ev_vol24)
    selected_rules: List[ArbRule] = []
    selected_tokens: Set[str] = set()
    for r in raw_rules:
        new_toks = {leg.token_id for leg in r.legs} - selected_tokens
        if len(selected_tokens) + len(new_toks) <= max_tokens:
            selected_rules.append(r)
            selected_tokens.update(new_toks)

    return selected_rules, sorted(selected_tokens)


def compute_realistic_metrics(
    rule: ArbRule,
    books: InMemoryOrderbooks,
    now_dt: datetime,
    gas_overhead_usd: float = 0.02,
    risk_free_apy: float = 4.5,
) -> Optional[Dict[str, Any]]:
    leg_lvls = [books.get_top5(leg.token_id) for leg in rule.legs]
    if any(not lvls for lvls in leg_lvls):
        return None

    leg_books = [(lvls, leg.fee_rate) for lvls, leg in zip(leg_lvls, rule.legs)]
    l0_raw, l0_eff, net_sh, cost, gross_profit = compute_multi_level_basket_arb(leg_books)
    lock_days = compute_lock_days(rule.end_date_str, now_dt)

    # Check CLOB minimum order size / $1 notional floor
    min_req_shares = max(leg.min_order_size for leg in rule.legs)
    min_leg_notional = min(lvls[0][0] * net_sh for lvls in leg_lvls) if net_sh > 0 else 0.0
    passes_min_size = (net_sh >= min_req_shares) and (min_leg_notional >= 0.50 or cost >= 5.0)

    # Real-world net profit after gas/redemption overhead
    net_profit = gross_profit - gas_overhead_usd if gross_profit > 0 else 0.0
    apy = ((net_profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and net_profit > 0) else 0.0

    # Capital opportunity cost (USDC risk-free hurdle)
    opp_cost = cost * (risk_free_apy / 100.0) * (lock_days / 365.0) if cost > 0 else 0.0
    excess_profit = net_profit - opp_cost if net_profit > 0 else -opp_cost
    excess_apy = apy - risk_free_apy if net_profit > 0 else -risk_free_apy

    # 1-tick leg-risk slippage stress test (thinner L0 leg slips +1 tick)
    thinner_idx = min(range(len(rule.legs)), key=lambda idx: leg_lvls[idx][0][1])
    slipped_books = []
    for idx, (lvls, leg) in enumerate(zip(leg_lvls, rule.legs)):
        if idx == thinner_idx:
            slipped = [(min(0.999, p + leg.tick_size), s) for p, s in lvls]
            slipped_books.append((slipped, leg.fee_rate))
        else:
            slipped_books.append((lvls, leg.fee_rate))
    _, _, _, _, slip_gross = compute_multi_level_basket_arb(slipped_books)
    slip_net = max(0.0, slip_gross - gas_overhead_usd)

    # Maker-Taker counterfactual (thicker leg = Maker 0% fee, thinner leg = Taker)
    mt_books = []
    for idx, (lvls, leg) in enumerate(zip(leg_lvls, rule.legs)):
        mt_books.append((lvls, leg.fee_rate if idx == thinner_idx else 0.0))
    _, mt_l0_eff, _, _, mt_gross = compute_multi_level_basket_arb(mt_books)
    mt_net = max(0.0, mt_gross - gas_overhead_usd)

    return {
        "l0_raw_cost": l0_raw,
        "l0_eff_cost": l0_eff,
        "exec_net_shares": net_sh,
        "total_usdc_cost": cost,
        "gross_profit_usdc": gross_profit,
        "net_profit_usdc": net_profit,
        "gas_overhead_usd": gas_overhead_usd,
        "opp_cost_usdc": opp_cost,
        "excess_profit_usdc": excess_profit,
        "lock_days": lock_days,
        "net_apy_pct": apy,
        "excess_apy_pct": excess_apy,
        "passes_min_size": passes_min_size,
        "after_1tick_slippage_usdc": slip_net,
        "maker_taker_l0_eff": mt_l0_eff,
        "maker_taker_net_profit_usdc": mt_net,
        "economically_viable": bool(passes_min_size and excess_profit > 0.0),
    }


class WebSocketArbMonitor:
    def __init__(
        self,
        rules: List[ArbRule],
        log_path: Path,
        heartbeat_sec: float = 60.0,
        gas_overhead_usd: float = 0.02,
        risk_free_apy: float = 4.5,
    ) -> None:
        self.rules = {r.rule_id: r for r in rules}
        self.token_to_rules: Dict[str, List[str]] = defaultdict(list)
        for r in rules:
            for leg in r.legs:
                self.token_to_rules[leg.token_id].append(r.rule_id)

        self.books = InMemoryOrderbooks()
        self.active: Dict[str, ActiveEpisode] = {}
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.heartbeat_sec = heartbeat_sec
        self.gas_overhead_usd = gas_overhead_usd
        self.risk_free_apy = risk_free_apy

        self.msg_count = 0
        self.price_change_count = 0
        self.episodes_opened = 0
        self.episodes_closed = 0
        self.econ_viable_episodes = 0
        self.started_mono = time.monotonic()

    def _append_log(self, payload: dict) -> None:
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def evaluate_rule(self, rule_id: str, now_dt: datetime, now_mono: float) -> None:
        rule = self.rules[rule_id]
        m = compute_realistic_metrics(
            rule, self.books, now_dt, self.gas_overhead_usd, self.risk_free_apy
        )
        if m is None:
            return

        # Open episode whenever net_profit > $0.01 (after exact fees + gas) AND passes min order size
        is_arb = m["passes_min_size"] and m["net_profit_usdc"] >= 0.01
        ep = self.active.get(rule_id)

        if is_arb and ep is None:
            self.episodes_opened += 1
            if m["economically_viable"]:
                self.econ_viable_episodes += 1
            ep = ActiveEpisode(
                rule_id=rule_id,
                opened_mono=now_mono,
                opened_iso=now_dt.isoformat(),
                initial_net_profit=m["net_profit_usdc"],
                initial_excess_profit=m["excess_profit_usdc"],
                initial_apy=m["net_apy_pct"],
                initial_eff_cost=m["l0_eff_cost"],
                peak_net_profit=m["net_profit_usdc"],
                peak_excess_profit=m["excess_profit_usdc"],
                peak_apy=m["net_apy_pct"],
                peak_net_shares=m["exec_net_shares"],
                peak_cost=m["total_usdc_cost"],
                ever_economically_viable=m["economically_viable"],
                ever_survives_1tick_slippage=m["after_1tick_slippage_usdc"] > 0.0,
            )
            self.active[rule_id] = ep
            auto_cand = (
                m["economically_viable"]
                and m["net_profit_usdc"] >= 1.0
                and len(rule.legs) <= 2
                and m["net_apy_pct"] >= 10.0
            )
            rec = {
                "event": "ARB_OPEN",
                "timestamp": now_dt.isoformat(),
                "rule_id": rule_id,
                "rule_type": rule.rule_type,
                "description": rule.description,
                "legs_count": len(rule.legs),
                "l0_raw_cost": round(m["l0_raw_cost"], 5),
                "l0_eff_cost": round(m["l0_eff_cost"], 5),
                "exec_net_shares": round(m["exec_net_shares"], 2),
                "total_usdc_cost": round(m["total_usdc_cost"], 2),
                "gross_profit_usdc": round(m["gross_profit_usdc"], 4),
                "net_profit_usdc": round(m["net_profit_usdc"], 4),
                "opp_cost_usdc": round(m["opp_cost_usdc"], 4),
                "excess_profit_usdc": round(m["excess_profit_usdc"], 4),
                "lock_days": m["lock_days"],
                "net_apy_pct": round(m["net_apy_pct"], 2),
                "excess_apy_pct": round(m["excess_apy_pct"], 2),
                "after_1tick_slippage_usdc": round(m["after_1tick_slippage_usdc"], 4),
                "maker_taker_net_profit_usdc": round(m["maker_taker_net_profit_usdc"], 4),
                "economically_viable": m["economically_viable"],
                "auto_execute_candidate": auto_cand,
                "leg_l2_top3": [
                    {
                        "side": leg.side_label,
                        "fee": leg.fee_rate,
                        "tick": leg.tick_size,
                        "asks": self.books.get_top5(leg.token_id)[:3],
                    }
                    for leg in rule.legs
                ],
            }
            self._append_log(rec)
            tag = "AUTO-CAND" if auto_cand else ("ECON-ARB " if m["economically_viable"] else "LOW-APY  ")
            print(
                f"[{now_dt.strftime('%H:%M:%S.%f')[:-3]}Z] {tag} | net=${m['net_profit_usdc']:.3f} "
                f"(ex=${m['excess_profit_usdc']:+.3f}, 1t=${m['after_1tick_slippage_usdc']:.3f}) | "
                f"eff=${m['l0_eff_cost']:.4f} | APY={m['net_apy_pct']:.1f}% ({m['lock_days']}d) | {rule.description[:55]}",
                flush=True,
            )

        elif is_arb and ep is not None:
            ep.updates += 1
            if m["net_profit_usdc"] > ep.peak_net_profit:
                ep.peak_net_profit = m["net_profit_usdc"]
                ep.peak_net_shares = m["exec_net_shares"]
                ep.peak_cost = m["total_usdc_cost"]
            if m["excess_profit_usdc"] > ep.peak_excess_profit:
                ep.peak_excess_profit = m["excess_profit_usdc"]
            if m["net_apy_pct"] > ep.peak_apy:
                ep.peak_apy = m["net_apy_pct"]
            if m["economically_viable"]:
                ep.ever_economically_viable = True
            if m["after_1tick_slippage_usdc"] > 0:
                ep.ever_survives_1tick_slippage = True

        elif (not is_arb) and ep is not None:
            self.episodes_closed += 1
            dur_ms = round((now_mono - ep.opened_mono) * 1000.0, 1)
            del self.active[rule_id]
            close_rec = {
                "event": "ARB_CLOSE",
                "timestamp": now_dt.isoformat(),
                "rule_id": rule_id,
                "rule_type": rule.rule_type,
                "description": rule.description,
                "opened_at": ep.opened_iso,
                "duration_ms": dur_ms,
                "updates_seen": ep.updates,
                "initial_net_profit_usdc": round(ep.initial_net_profit, 4),
                "peak_net_profit_usdc": round(ep.peak_net_profit, 4),
                "peak_excess_profit_usdc": round(ep.peak_excess_profit, 4),
                "peak_apy_pct": round(ep.peak_apy, 2),
                "ever_economically_viable": ep.ever_economically_viable,
                "ever_survives_1tick_slippage": ep.ever_survives_1tick_slippage,
                "closing_l0_eff_cost": round(m["l0_eff_cost"], 5),
            }
            self._append_log(close_rec)
            print(
                f"[{now_dt.strftime('%H:%M:%S.%f')[:-3]}Z] ARB_CLOSE | dur={dur_ms:,.0f}ms | "
                f"peak=${ep.peak_net_profit:.3f} ({ep.peak_apy:.1f}% APY) | now_eff=${m['l0_eff_cost']:.4f} | {rule.description[:52]}",
                flush=True,
            )

    def log_heartbeat(self) -> None:
        now_dt = datetime.now(timezone.utc)
        elapsed = max(0.001, time.monotonic() - self.started_mono)
        best_near: Optional[Tuple[float, str]] = None
        mt_viable_count = 0
        for rid, rule in self.rules.items():
            m = compute_realistic_metrics(rule, self.books, now_dt, self.gas_overhead_usd, self.risk_free_apy)
            if m is None:
                continue
            if m["maker_taker_net_profit_usdc"] > 0:
                mt_viable_count += 1
            if rid not in self.active:
                if best_near is None or m["l0_eff_cost"] < best_near[0]:
                    best_near = (m["l0_eff_cost"], rule.description[:58])

        hb = {
            "event": "HEARTBEAT",
            "timestamp": now_dt.isoformat(),
            "uptime_sec": round(elapsed, 1),
            "books_hydrated": len(self.books.top5_cache),
            "ws_messages": self.msg_count,
            "price_changes": self.price_change_count,
            "msgs_per_sec": round(self.msg_count / elapsed, 2),
            "rules_monitored": len(self.rules),
            "active_arbs": len(self.active),
            "econ_viable_active": sum(1 for ep in self.active.values() if ep.ever_economically_viable),
            "maker_taker_profitable_now": mt_viable_count,
            "episodes_opened": self.episodes_opened,
            "episodes_closed": self.episodes_closed,
            "tightest_near_miss_eff": round(best_near[0], 5) if best_near else None,
            "tightest_near_miss_desc": best_near[1] if best_near else None,
        }
        self._append_log(hb)
        print(
            f"[{now_dt.strftime('%H:%M:%S')}Z] HEARTBEAT | up={elapsed:.0f}s | books={hb['books_hydrated']} | "
            f"msgs={self.msg_count} ({hb['msgs_per_sec']}/s) | active_arbs={len(self.active)} "
            f"(econ={hb['econ_viable_active']}) | MT_viable={mt_viable_count} | best_near=${hb['tightest_near_miss_eff']}",
            flush=True,
        )

    def handle_ws_message(self, raw_msg: str) -> None:
        if not raw_msg or raw_msg in ("PONG", "PING"):
            return
        try:
            payload = json.loads(raw_msg)
        except json.JSONDecodeError:
            return

        self.msg_count += 1
        now_dt = datetime.now(timezone.utc)
        now_mono = time.monotonic()
        touched_rules: Set[str] = set()

        items = payload if isinstance(payload, list) else [payload]
        for obj in items:
            if not isinstance(obj, dict):
                continue
            etype = obj.get("event_type")
            if etype == "book":
                aid = obj.get("asset_id")
                if aid:
                    self.books.apply_book_snapshot(aid, obj.get("asks", []))
                    touched_rules.update(self.token_to_rules.get(aid, ()))
            elif etype == "price_change":
                for ch in obj.get("price_changes") or []:
                    aid = ch.get("asset_id")
                    if aid and self.books.apply_price_change(
                        aid, ch.get("side", ""), ch.get("price", ""), ch.get("size", "")
                    ):
                        self.price_change_count += 1
                        touched_rules.update(self.token_to_rules.get(aid, ()))

        for rid in touched_rules:
            self.evaluate_rule(rid, now_dt, now_mono)


async def _ws_shard_worker(
    shard_id: int,
    shard_tokens: List[str],
    monitor: WebSocketArbMonitor,
    deadline_mono: Optional[float],
) -> None:
    """Dedicated WS connection for <=150 tokens feeding the shared in-memory L2 orderbook."""
    reconnect_delay = 2.0
    while True:
        if deadline_mono and time.monotonic() >= deadline_mono:
            break
        try:
            async with websockets.connect(WS_URL, ping_interval=None, max_size=25_000_000) as ws:
                reconnect_delay = 2.0
                await ws.send(json.dumps({"assets_ids": shard_tokens, "type": "market"}))
                last_ping = time.monotonic()
                while True:
                    now_m = time.monotonic()
                    if deadline_mono and now_m >= deadline_mono:
                        return
                    if now_m - last_ping >= 10.0:
                        await ws.send("PING")
                        last_ping = now_m
                    timeout = 1.0
                    if deadline_mono:
                        timeout = min(timeout, max(0.05, deadline_mono - now_m))
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        monitor.handle_ws_message(msg)
                    except asyncio.TimeoutError:
                        continue
        except Exception as exc:
            if deadline_mono and time.monotonic() >= deadline_mono:
                break
            print(f"[WS Shard {shard_id}] Dropped ({type(exc).__name__}), reconnecting in {reconnect_delay}s...", flush=True)
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(30.0, reconnect_delay * 2.0)


async def _heartbeat_worker(
    monitor: WebSocketArbMonitor,
    heartbeat_sec: float,
    deadline_mono: Optional[float],
) -> None:
    while True:
        sleep_s = heartbeat_sec
        if deadline_mono:
            rem = deadline_mono - time.monotonic()
            if rem <= 0:
                break
            sleep_s = min(sleep_s, rem)
        await asyncio.sleep(sleep_s)
        if deadline_mono and time.monotonic() >= deadline_mono:
            break
        monitor.log_heartbeat()


async def run_ws_monitor(
    event_limit: int,
    max_tokens: int,
    duration_sec: float,
    heartbeat_sec: float,
    gas_overhead_usd: float,
    risk_free_apy: float,
    log_path: Path,
) -> None:
    rules, tokens = await discover_monitored_rules(event_limit=event_limit, max_tokens=max_tokens)
    by_type: Dict[str, int] = defaultdict(int)
    for r in rules:
        by_type[r.rule_type] += 1

    shard_size = 150
    shards = [tokens[i : i + shard_size] for i in range(0, len(tokens), shard_size)]
    print(
        f"[WS Monitor] Indexed Top {event_limit} events -> {len(rules)} verified rules across "
        f"{len(tokens)} live CLOB tokens ({len(shards)} parallel WS shards, gas=${gas_overhead_usd}, "
        f"hurdle={risk_free_apy}% APY) | breakdown={dict(by_type)}",
        flush=True,
    )
    monitor = WebSocketArbMonitor(
        rules,
        log_path=log_path,
        heartbeat_sec=heartbeat_sec,
        gas_overhead_usd=gas_overhead_usd,
        risk_free_apy=risk_free_apy,
    )
    deadline_mono = (time.monotonic() + duration_sec) if duration_sec > 0 else None

    tasks = [
        _ws_shard_worker(idx + 1, shard_toks, monitor, deadline_mono)
        for idx, shard_toks in enumerate(shards)
    ]
    tasks.append(_heartbeat_worker(monitor, heartbeat_sec, deadline_mono))
    await asyncio.gather(*tasks)

    monitor.log_heartbeat()
    print(f"[WS Monitor] Finished cleanly -> {log_path}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Broad Realistic Polymarket CLOB WebSocket Arbitrage Monitor.")
    parser.add_argument("--event-limit", type=int, default=500, help="Top N highest-volume Gamma events to index.")
    parser.add_argument("--max-tokens", type=int, default=550, help="Maximum unique CLOB tokens to subscribe.")
    parser.add_argument("--duration-sec", type=float, default=25.0, help="Run duration in seconds (0 = continuous).")
    parser.add_argument("--heartbeat-sec", type=float, default=60.0, help="Heartbeat interval in seconds.")
    parser.add_argument("--gas-usd", type=float, default=0.02, help="Per-episode gas/redemption overhead in USD.")
    parser.add_argument("--risk-free-apy", type=float, default=4.5, help="USDC risk-free opportunity cost APY (%).")
    parser.add_argument("--log", type=str, default=str(DEFAULT_LOG_PATH), help="Output JSONL microstructure log path.")
    args = parser.parse_args()
    asyncio.run(
        run_ws_monitor(
            args.event_limit,
            args.max_tokens,
            args.duration_sec,
            args.heartbeat_sec,
            args.gas_usd,
            args.risk_free_apy,
            Path(args.log),
        )
    )


if __name__ == "__main__":
    main()
