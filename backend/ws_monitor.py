"""
Real-Time Polymarket CLOB WebSocket L2 Orderbook & Arbitrage Microstructure Monitor.

Subscribes to wss://ws-subscriptions-clob.polymarket.com/ws/market for high-volume
cross-event and intra-event logical pairs/baskets, maintains exact in-memory L2 ask
orderbooks from incremental `book` and `price_change` events, evaluates multi-level
arbitrage with exact Polymarket buy-side share-deduction fee math in <1 ms per tick,
and logs every arbitrage episode's OPEN, PEAK, and CLOSE (duration_ms) for empirical
microstructure research.

Usage:
    # Quick 15-second live verification test:
    python3 backend/ws_monitor.py --duration-sec 15

    # Long-running background research recorder (e.g., continuous):
    python3 backend/ws_monitor.py --duration-sec 0
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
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


@dataclass
class ArbRule:
    rule_id: str
    rule_type: str  # CROSS_EVENT_PRICE | CROSS_EVENT_MACRO | NEGRISK_EXHAUSTIVE | SPORTS_SPREAD
    description: str
    legs: List[LegSpec]
    end_date_str: str
    max_ev_vol24: float


@dataclass
class ActiveEpisode:
    rule_id: str
    opened_mono: float
    opened_iso: str
    initial_profit: float
    initial_apy: float
    initial_eff_cost: float
    peak_profit: float
    peak_apy: float
    peak_net_shares: float
    peak_cost: float
    updates: int = 1


class InMemoryOrderbooks:
    """Exact in-memory L2 ask books updated from Polymarket CLOB WS events."""

    def __init__(self) -> None:
        # token_id -> {price_float: size_float}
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


def _market_fee_rate(m: dict) -> float:
    sched = m.get("feeSchedule") or {}
    fees_enabled = m.get("feesEnabled")
    if fees_enabled is False:
        return 0.0
    if isinstance(sched, dict) and sched.get("rate") is not None:
        return float(sched["rate"])
    return 0.05 if fees_enabled else 0.0


def _live_markets(ev: dict) -> List[dict]:
    return [
        m for m in ev.get("markets", [])
        if m.get("enableOrderBook")
        and not m.get("closed", False)
        and m.get("active", True)
        and m.get("acceptingOrders", True)
        and m.get("clobTokenIds")
    ]


async def discover_monitored_rules(event_limit: int = 200) -> Tuple[List[ArbRule], List[str]]:
    """
    Builds the verified structural arbitrage rule universe from Polymarket's
    highest-volume active events:
      1. Cross-Event Price-Ladder Nesting (same asset + same oracle + strict sub-window)
      2. High-Volume Exhaustive negRisk Baskets (<= 10 legs, e.g. Fed Decision, 3-way sports)
      3. High-Volume Sports Spread Nesting (-2.5 => -1.5)
      4. Cross-Event Macro Implications (Fed Dec hike => Another Fed hike in 2026)
    """
    async with httpx.AsyncClient(headers=HEADERS, timeout=20.0) as client:
        events = await fetch_top_events(client, limit=event_limit)

    rules: List[ArbRule] = []
    seen_ids: Set[str] = set()

    def add_rule(r: ArbRule) -> None:
        if r.rule_id not in seen_ids:
            seen_ids.add(r.rule_id)
            rules.append(r)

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
                "event_slug": ev_slug,
                "event_title": title,
                "event_vol24": ev_vol,
                "question": m.get("question") or "",
                "direction": pt[0],
                "target_price": pt[1],
                "yes_tid": tids[0],
                "no_tid": tids[1],
                "fee_rate": _market_fee_rate(m),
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
                        LegSpec(a["no_tid"], "BUY_NO", a["question"], a["event_title"], a["fee_rate"]),
                        LegSpec(b["yes_tid"], "BUY_YES", b["question"], b["event_title"], b["fee_rate"]),
                    ],
                    end_date_str=b["end_date_str"],
                    max_ev_vol24=max(a["event_vol24"], b["event_vol24"]),
                ))

    # 2. High-Volume Exhaustive negRisk Baskets (top 40 events, 2 <= legs <= 10)
    for ev in events[:40]:
        if not ev.get("negRisk"):
            continue
        lms = _live_markets(ev)
        if not (2 <= len(lms) <= 10):
            continue
        legs = []
        for m in lms:
            tids = json.loads(m["clobTokenIds"])
            if len(tids) >= 2:
                legs.append(LegSpec(tids[0], "BUY_YES", m.get("question") or "", ev.get("title") or "", _market_fee_rate(m)))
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

    # 3. High-Volume Sports Spread Nesting (-2.5 => -1.5) in top 60 events
    for ev in events[:60]:
        if "more markets" not in (ev.get("title") or "").lower():
            continue
        by_team: Dict[str, Dict[str, dict]] = {}
        for m in _live_markets(ev):
            sm = re.match(r"Spread:\s*(.+?)\s*\((-?\d+\.5)\)", m.get("question") or "")
            if sm:
                by_team.setdefault(sm.group(1).strip(), {})[sm.group(2)] = m
        for team, sp in by_team.items():
            if "-2.5" in sp and "-1.5" in sp:
                t_a = json.loads(sp["-2.5"]["clobTokenIds"])
                t_b = json.loads(sp["-1.5"]["clobTokenIds"])
                if len(t_a) >= 2 and len(t_b) >= 2:
                    slug = ev.get("slug") or str(ev.get("id"))
                    add_rule(ArbRule(
                        rule_id=f"SPREAD::{slug}::{team}",
                        rule_type="SPORTS_SPREAD",
                        description=f"[SPREAD] {team} (-2.5) => (-1.5) | {ev.get('title')}",
                        legs=[
                            LegSpec(t_a[1], "BUY_NO", sp["-2.5"].get("question") or "", ev.get("title") or "", _market_fee_rate(sp["-2.5"])),
                            LegSpec(t_b[0], "BUY_YES", sp["-1.5"].get("question") or "", ev.get("title") or "", _market_fee_rate(sp["-1.5"])),
                        ],
                        end_date_str=ev.get("endDate") or "",
                        max_ev_vol24=float(ev.get("volume24hr") or 0.0),
                    ))

    # 4. Macro Cross-Event: Fed Dec Hike => Another Fed rate hike in 2026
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
                            legs=[
                                LegSpec(t_a[1], "BUY_NO", m.get("question") or "", fed_dec.get("title") or "", _market_fee_rate(m)),
                                LegSpec(t_b[0], "BUY_YES", hike_m.get("question") or "", fed_hike.get("title") or "", _market_fee_rate(hike_m)),
                            ],
                            end_date_str=hike_m.get("endDate") or fed_hike.get("endDate") or "",
                            max_ev_vol24=float(fed_dec.get("volume24hr") or 0.0),
                        ))

    all_tokens = sorted({leg.token_id for r in rules for leg in r.legs})
    return rules, all_tokens


class WebSocketArbMonitor:
    def __init__(self, rules: List[ArbRule], log_path: Path, heartbeat_sec: float = 60.0) -> None:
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

        self.msg_count = 0
        self.price_change_count = 0
        self.episodes_opened = 0
        self.episodes_closed = 0
        self.started_mono = time.monotonic()

    def _append_log(self, payload: dict) -> None:
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def evaluate_rule(self, rule_id: str, now_dt: datetime, now_mono: float) -> None:
        rule = self.rules[rule_id]
        leg_books = [(self.books.get_top5(leg.token_id), leg.fee_rate) for leg in rule.legs]
        if any(not lvls for lvls, _ in leg_books):
            return

        l0_raw, l0_eff, net_sh, cost, profit = compute_multi_level_basket_arb(leg_books)
        lock_days = compute_lock_days(rule.end_date_str, now_dt)
        apy = ((profit / cost) * (365.0 / lock_days) * 100.0) if (cost > 0 and profit > 0) else 0.0
        is_arb = profit >= 0.005  # >= 0.5 cent executable profit to filter floating-point dust

        ep = self.active.get(rule_id)
        if is_arb and ep is None:
            self.episodes_opened += 1
            ep = ActiveEpisode(
                rule_id=rule_id,
                opened_mono=now_mono,
                opened_iso=now_dt.isoformat(),
                initial_profit=profit,
                initial_apy=apy,
                initial_eff_cost=l0_eff,
                peak_profit=profit,
                peak_apy=apy,
                peak_net_shares=net_sh,
                peak_cost=cost,
            )
            self.active[rule_id] = ep
            auto_cand = (profit >= 1.0 and len(rule.legs) <= 2 and apy >= 10.0)
            event_rec = {
                "event": "ARB_OPEN",
                "timestamp": now_dt.isoformat(),
                "rule_id": rule_id,
                "rule_type": rule.rule_type,
                "description": rule.description,
                "legs_count": len(rule.legs),
                "l0_raw_cost": round(l0_raw, 5),
                "l0_eff_cost": round(l0_eff, 5),
                "exec_net_shares": round(net_sh, 2),
                "total_usdc_cost": round(cost, 2),
                "profit_usdc": round(profit, 4),
                "lock_days": lock_days,
                "annualized_roi_pct": round(apy, 2),
                "auto_execute_candidate": auto_cand,
                "leg_l2_top3": [
                    {"side": leg.side_label, "fee": leg.fee_rate, "asks": self.books.get_top5(leg.token_id)[:3]}
                    for leg in rule.legs
                ],
            }
            self._append_log(event_rec)
            tag = "AUTO-CAND" if auto_cand else "ARB_OPEN "
            print(
                f"[{now_dt.strftime('%H:%M:%S.%f')[:-3]}Z] {tag} | profit=${profit:.4f} | "
                f"eff=${l0_eff:.4f} (raw=${l0_raw:.4f}) | net_sh={net_sh:.1f} | "
                f"APY={apy:.1f}% ({lock_days}d) | {rule.description[:68]}",
                flush=True,
            )

        elif is_arb and ep is not None:
            ep.updates += 1
            if profit > ep.peak_profit:
                ep.peak_profit = profit
                ep.peak_net_shares = net_sh
                ep.peak_cost = cost
            if apy > ep.peak_apy:
                ep.peak_apy = apy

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
                "initial_profit_usdc": round(ep.initial_profit, 4),
                "peak_profit_usdc": round(ep.peak_profit, 4),
                "peak_apy_pct": round(ep.peak_apy, 2),
                "peak_net_shares": round(ep.peak_net_shares, 2),
                "closing_l0_eff_cost": round(l0_eff, 5),
            }
            self._append_log(close_rec)
            print(
                f"[{now_dt.strftime('%H:%M:%S.%f')[:-3]}Z] ARB_CLOSE | dur={dur_ms:,.0f}ms | "
                f"peak=${ep.peak_profit:.4f} ({ep.peak_apy:.1f}% APY) | now_eff=${l0_eff:.4f} | {rule.description[:58]}",
                flush=True,
            )

    def log_heartbeat(self) -> None:
        now_dt = datetime.now(timezone.utc)
        elapsed = max(0.001, time.monotonic() - self.started_mono)
        # Find tightest current non-arb near-miss
        best_near: Optional[Tuple[float, str]] = None
        for rid, rule in self.rules.items():
            if rid in self.active:
                continue
            leg_books = [(self.books.get_top5(leg.token_id), leg.fee_rate) for leg in rule.legs]
            if any(not lvls for lvls, _ in leg_books):
                continue
            _, l0_eff, _, _, _ = compute_multi_level_basket_arb(leg_books)
            if best_near is None or l0_eff < best_near[0]:
                best_near = (l0_eff, rule.description[:60])

        hb = {
            "event": "HEARTBEAT",
            "timestamp": now_dt.isoformat(),
            "uptime_sec": round(elapsed, 1),
            "ws_messages": self.msg_count,
            "price_changes": self.price_change_count,
            "msgs_per_sec": round(self.msg_count / elapsed, 2),
            "rules_monitored": len(self.rules),
            "active_arbs": len(self.active),
            "episodes_opened": self.episodes_opened,
            "episodes_closed": self.episodes_closed,
            "tightest_near_miss_eff": round(best_near[0], 5) if best_near else None,
            "tightest_near_miss_desc": best_near[1] if best_near else None,
        }
        self._append_log(hb)
        print(
            f"[{now_dt.strftime('%H:%M:%S')}Z] HEARTBEAT | up={elapsed:.0f}s | msgs={self.msg_count} "
            f"({hb['msgs_per_sec']}/s) | active_arbs={len(self.active)} | opened={self.episodes_opened} "
            f"closed={self.episodes_closed} | best_near=${hb['tightest_near_miss_eff']}",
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


async def run_ws_monitor(event_limit: int, duration_sec: float, heartbeat_sec: float, log_path: Path) -> None:
    rules, tokens = await discover_monitored_rules(event_limit=event_limit)
    by_type: Dict[str, int] = defaultdict(int)
    for r in rules:
        by_type[r.rule_type] += 1

    print(
        f"[WS Monitor] Discovered {len(rules)} verified structural rules across {len(tokens)} live CLOB tokens "
        f"(breakdown: {dict(by_type)})",
        flush=True,
    )
    monitor = WebSocketArbMonitor(rules, log_path=log_path, heartbeat_sec=heartbeat_sec)
    deadline_mono = (time.monotonic() + duration_sec) if duration_sec > 0 else None
    reconnect_delay = 2.0

    while True:
        if deadline_mono and time.monotonic() >= deadline_mono:
            break
        try:
            async with websockets.connect(WS_URL, ping_interval=None, max_size=20_000_000) as ws:
                reconnect_delay = 2.0
                # Subscribe in chunks of 200 tokens to stay well within WS frame limits
                for i in range(0, len(tokens), 200):
                    await ws.send(json.dumps({"assets_ids": tokens[i : i + 200], "type": "market"}))
                print(f"[WS Monitor] Connected & subscribed to {len(tokens)} tokens on {WS_URL}", flush=True)

                last_ping = time.monotonic()
                last_hb = time.monotonic()

                while True:
                    now_m = time.monotonic()
                    if deadline_mono and now_m >= deadline_mono:
                        break
                    if now_m - last_ping >= 10.0:
                        await ws.send("PING")
                        last_ping = now_m
                    if now_m - last_hb >= heartbeat_sec:
                        monitor.log_heartbeat()
                        last_hb = now_m

                    timeout = 1.0
                    if deadline_mono:
                        timeout = min(timeout, max(0.05, deadline_mono - now_m))
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        monitor.handle_ws_message(msg)
                    except asyncio.TimeoutError:
                        continue
        except Exception as exc:
            print(f"[WS Monitor] Connection dropped ({type(exc).__name__}: {exc}), reconnecting in {reconnect_delay}s...", flush=True)
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(30.0, reconnect_delay * 2.0)

    monitor.log_heartbeat()
    print(f"[WS Monitor] Finished cleanly. Log saved to {log_path}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Polymarket CLOB WebSocket Real-Time Arbitrage Monitor.")
    parser.add_argument("--event-limit", type=int, default=200, help="Top N highest-volume Gamma events to index.")
    parser.add_argument("--duration-sec", type=float, default=20.0, help="Run duration in seconds (0 = run forever).")
    parser.add_argument("--heartbeat-sec", type=float, default=60.0, help="Heartbeat log interval in seconds.")
    parser.add_argument("--log", type=str, default=str(DEFAULT_LOG_PATH), help="Output JSONL microstructure log path.")
    args = parser.parse_args()
    asyncio.run(run_ws_monitor(args.event_limit, args.duration_sec, args.heartbeat_sec, Path(args.log)))


if __name__ == "__main__":
    main()
