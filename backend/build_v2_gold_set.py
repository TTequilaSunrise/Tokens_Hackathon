"""
Build a balanced 100-pair Multi-Logic + Cross-Platform (Polymarket <-> Kalshi)
V2 Benchmark Dataset from LIVE markets (zero deadline-only temporal padding).

7 Balanced Categories (~14-15 pairs each, target = 100 pairs):
  1. PRICE_THRESHOLD              : Numeric reach/dip nesting + reversed-direction negatives
  2. MUTUALLY_EXCLUSIVE           : Disjoint outcomes across Fed, Elections, Sports
  3. SPORTS_STRUCTURAL            : Spreads (-2.5 => -1.5), same-prefix O/U Totals, opposing spreads
  4. CROSS_EVENT_SEMANTIC         : Distinct Polymarket events (Macro + Cross-event window/price)
  5. CROSS_PLATFORM_POLY_KALSHI   : Genuine Polymarket <-> Kalshi EQUIVALENT / IMPLIES / MUTUALLY_EXCLUSIVE
  6. HARD_NEGATIVE_CORRELATED     : Correlated / plausible pairs that are NOT logically implied
  7. RULE_TRAP                    : Real Polymarket <-> Kalshi oracle/inauguration/succession traps +
                                    pre-window asymmetry + independent candidate + announcement vs closing

Outputs:
  backend/evidence/gold_set_v2_100.json
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
KALSHI_EVENTS_URL = "https://api.elections.kalshi.com/trade-api/v2/events"
HEADERS = {"User-Agent": "LogicArb-V2Dataset100/1.0", "Accept": "application/json"}
OUT_PATH = Path(__file__).resolve().parent / "evidence" / "gold_set_v2_100.json"


def fetch_poly_events(limit: int = 250) -> List[dict]:
    events: List[dict] = []
    for offset in range(0, limit, 50):
        r = httpx.get(
            GAMMA_EVENTS_URL,
            params={
                "active": "true",
                "closed": "false",
                "limit": 50,
                "offset": offset,
                "order": "volume24hr",
                "ascending": "false",
            },
            headers=HEADERS,
            timeout=15.0,
        )
        r.raise_for_status()
        events.extend(r.json())
    return events


def fetch_kalshi_series(series_tickers: List[str]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for st in series_tickers:
        r = httpx.get(
            KALSHI_EVENTS_URL,
            params={"series_ticker": st, "status": "open", "with_nested_markets": "true", "limit": 5},
            headers=HEADERS,
            timeout=12.0,
        )
        out[st] = r.json().get("events", []) if r.status_code == 200 else []
    return out


def live_poly_markets(ev: dict) -> List[dict]:
    return [
        m for m in ev.get("markets", [])
        if m.get("enableOrderBook")
        and not m.get("closed", False)
        and m.get("active", True)
        and m.get("clobTokenIds")
    ]


def pack_poly(ev: dict, m: dict, short_id: str) -> Dict[str, Any]:
    return {
        "id": short_id,
        "venue": "Polymarket",
        "event_slug": ev.get("slug") or "",
        "event_title": ev.get("title") or "",
        "market_slug": m.get("slug") or "",
        "question": (m.get("question") or m.get("groupItemTitle") or "").strip(),
        "end_date": m.get("endDate") or ev.get("endDate") or "",
        "resolution_source": m.get("resolutionSource") or ev.get("resolutionSource") or "Polymarket UMA Oracle",
        "rules_text": (m.get("description") or ev.get("description") or "").strip(),
        "neg_risk": bool(ev.get("negRisk", False)),
    }


def pack_kalshi(ev: dict, m: dict, short_id: str) -> Dict[str, Any]:
    ev_title = (ev.get("title") or "").strip()
    sub = (m.get("yes_sub_title") or m.get("subtitle") or m.get("ticker") or "").strip()
    q = f"[Kalshi] {ev_title} — {sub}" if sub else f"[Kalshi] {ev_title}"
    rules = "\n".join(
        p for p in [(m.get("rules_primary") or "").strip(), (m.get("rules_secondary") or "").strip()] if p
    )
    return {
        "id": short_id,
        "venue": "Kalshi",
        "event_slug": ev.get("event_ticker") or "",
        "event_title": ev_title,
        "market_slug": m.get("ticker") or "",
        "question": q,
        "end_date": m.get("close_time") or m.get("expected_expiration_time") or "",
        "resolution_source": "Kalshi CFTC Official Settlement Rules",
        "rules_text": rules,
        "neg_risk": False,
        "yes_ask": float(m["yes_ask_dollars"]) if m.get("yes_ask_dollars") else None,
        "no_ask": float(m["no_ask_dollars"]) if m.get("no_ask_dollars") else None,
    }


def build_dataset() -> List[Dict[str, Any]]:
    poly_events = fetch_poly_events(250)
    kalshi = fetch_kalshi_series([
        "KXFEDDECISION",
        "KXPRESPERSON",
        "KXPRESNOMD",
        "KXPRESNOMR",
        "KXBTCMAXY",
        "KXBTCMINY",
        "KXETHMAXY",
        "KXNEXTISRAELPM",
    ])

    pairs: List[Dict[str, Any]] = []
    seen_keys: set[tuple] = set()

    def add_pair(category: str, ma: Dict[str, Any], mb: Dict[str, Any], rel: str, rat: str) -> None:
        key = (category, ma["question"], mb["question"])
        if key in seen_keys:
            return
        seen_keys.add(key)
        pairs.append({
            "pair_id": len(pairs) + 1,
            "category": category,
            "venues": sorted({ma["venue"], mb["venue"]}),
            "market_a": ma,
            "market_b": mb,
            "expected_relation": rel,  # IMPLIES | EQUIVALENT | MUTUALLY_EXCLUSIVE | NONE | RULE_TRAP
            "draft_rationale": rat,
            "human_verified": False,
            "human_label": None,
            "human_notes": "",
        })

    def find_poly_ev(substr: str) -> Optional[dict]:
        sl = substr.lower()
        for e in poly_events:
            if sl in (e.get("title") or "").lower():
                return e
        return None

    def find_poly_m(ev: Optional[dict], substr: str) -> Optional[dict]:
        if not ev:
            return None
        sl = substr.lower()
        for m in live_poly_markets(ev):
            if sl in (m.get("question") or "").lower():
                return m
        return None

    def find_kalshi_ev(series: str, ticker_substr: str = "") -> Optional[dict]:
        for e in kalshi.get(series, []):
            if not ticker_substr or ticker_substr.lower() in (e.get("event_ticker") or "").lower():
                return e
        return None

    def find_kalshi_m(ev: Optional[dict], substr: str) -> Optional[dict]:
        if not ev:
            return None
        sl = substr.lower()
        for m in ev.get("markets") or []:
            hay = f"{m.get('yes_sub_title') or ''} {m.get('title') or ''} {m.get('ticker') or ''}".lower()
            if sl in hay:
                return m
        return None

    btc_2026 = find_poly_ev("What price will Bitcoin hit in 2026?")
    btc_dec = find_poly_ev("What price will Bitcoin hit in December?")
    btc_wk = find_poly_ev("What price will Bitcoin hit November 30-December 6?")
    btc_d5 = find_poly_ev("What price will Bitcoin hit on December 5?")
    eth_2026 = find_poly_ev("What price will Ethereum hit in 2026?")
    eth_dec = find_poly_ev("What price will Ethereum hit in December?")
    fed_dec = find_poly_ev("Fed Decision in December?")
    fed_jan = find_poly_ev("Fed Decision in January?")
    fed_hike_2026 = find_poly_ev("Another Fed rate hike in 2026?")
    fed_cuts_2026 = find_poly_ev("How many Fed rate cuts in 2026?")
    french_elec = find_poly_ev("Next French Presidential Election")
    us_2028 = find_poly_ev("Presidential Election Winner 2028")
    dem_2028 = find_poly_ev("Democratic Presidential Nominee 2028")
    rep_2028 = find_poly_ev("Republican Presidential Nominee 2028")
    israel_pm = find_poly_ev("Prime Minister of Israel after the next election?")

    # ------------------------------------------------------------------
    # 1. PRICE_THRESHOLD (14 pairs: 8 positive IMPLIES + 6 reversed/opposite NONE)
    # ------------------------------------------------------------------
    pt_specs = [
        (btc_2026, "$250,000", "$160,000", "IMPLIES", "BTC reaching $250k strictly implies reaching $160k."),
        (btc_2026, "$200,000", "$150,000", "IMPLIES", "BTC reaching $200k strictly implies reaching $150k."),
        (btc_2026, "$150,000", "$100,000", "IMPLIES", "BTC reaching $150k strictly implies reaching $100k."),
        (btc_2026, "$15,000", "$30,000", "IMPLIES", "BTC dipping to $15k strictly implies dipping to $30k."),
        (btc_2026, "$10,000", "$25,000", "IMPLIES", "BTC dipping to $10k strictly implies dipping to $25k."),
        (eth_2026, "$5,000", "$4,000", "IMPLIES", "ETH reaching $5k strictly implies reaching $4k."),
        (eth_2026, "$1,000", "$1,200", "IMPLIES", "ETH dipping to $1,000 implies dipping to $1,200."),
        (eth_2026, "$600", "$700", "IMPLIES", "ETH dipping to $600 implies dipping to $700."),
        # Reversed / opposite direction NONE
        (btc_2026, "$100,000", "$200,000", "NONE", "Reversed reach: $100k does NOT imply $200k."),
        (btc_2026, "$35,000", "$15,000", "NONE", "Reversed dip: $35k does NOT imply $15k."),
        (btc_2026, "$40,000", "$25,000", "NONE", "Reversed dip: $40k does NOT imply $25k."),
        (eth_2026, "$4,000", "$5,000", "NONE", "Reversed reach: ETH $4k does NOT imply $5k."),
        (eth_2026, "$700", "$500", "NONE", "Reversed dip: ETH $700 does NOT imply $500."),
        (btc_2026, "$95,000", "$35,000", "NONE", "Opposite directions (reach $95k vs dip $35k)."),
    ]
    for ev, qa, qb, rel, rat in pt_specs:
        ma, mb = find_poly_m(ev, qa), find_poly_m(ev, qb)
        if ma and mb:
            add_pair("PRICE_THRESHOLD", pack_poly(ev, ma, "m1"), pack_poly(ev, mb, "m2"), rel, rat)

    # ------------------------------------------------------------------
    # 2. MUTUALLY_EXCLUSIVE (14 pairs: Fed Dec/Jan + Elections)
    # ------------------------------------------------------------------
    me_specs = [
        (fed_dec, "decrease interest rates by 25 bps", "increase interest rates by 25 bps", "Disjoint Dec FOMC outcomes."),
        (fed_dec, "no change", "increase interest rates by 25 bps", "Disjoint Dec FOMC outcomes."),
        (fed_dec, "decrease interest rates by 50+ bps", "decrease interest rates by 25 bps", "Disjoint Dec FOMC cut buckets."),
        (fed_dec, "increase interest rates by 25 bps", "increase interest rates by 50+ bps", "Disjoint Dec FOMC hike buckets."),
        (fed_jan, "decrease interest rates by 25 bps", "no change", "Disjoint Jan FOMC outcomes."),
        (fed_jan, "no change", "increase interest rates by 25 bps", "Disjoint Jan FOMC outcomes."),
    ]
    for ev, qa, qb, rat in me_specs:
        ma, mb = find_poly_m(ev, qa), find_poly_m(ev, qb)
        if ma and mb:
            add_pair("MUTUALLY_EXCLUSIVE", pack_poly(ev, ma, "m1"), pack_poly(ev, mb, "m2"), "MUTUALLY_EXCLUSIVE", rat)

    for ev, lbl in [(french_elec, "French Pres"), (us_2028, "US 2028 Pres"), (dem_2028, "2028 Dem Nom"), (rep_2028, "2028 Rep Nom")]:
        if ev:
            lms = sorted(live_poly_markets(ev), key=lambda m: float(m.get("liquidityNum") or 0), reverse=True)
            if len(lms) >= 4:
                add_pair("MUTUALLY_EXCLUSIVE", pack_poly(ev, lms[0], "m1"), pack_poly(ev, lms[1], "m2"), "MUTUALLY_EXCLUSIVE", f"Single-winner {lbl}.")
                add_pair("MUTUALLY_EXCLUSIVE", pack_poly(ev, lms[2], "m1"), pack_poly(ev, lms[3], "m2"), "MUTUALLY_EXCLUSIVE", f"Single-winner {lbl}.")

    # ------------------------------------------------------------------
    # 3. SPORTS_STRUCTURAL (14 pairs: Spreads -2.5=>-1.5, opposing -1.5, same-prefix O/U)
    # ------------------------------------------------------------------
    sports_cnt = 0
    for ev in poly_events:
        if sports_cnt >= 14:
            break
        by_team: Dict[str, Dict[str, dict]] = {}
        totals_by_prefix: Dict[str, List[Tuple[float, dict]]] = defaultdict(list)
        for m in live_poly_markets(ev):
            q = (m.get("question") or "").strip()
            sm = re.match(r"Spread:\s*(.+?)\s*\((-?\d+\.5)\)$", q)
            if sm:
                by_team.setdefault(sm.group(1).strip(), {})[sm.group(2)] = m
            om = re.match(r"^(.+?:\s*)O/U\s*(\d+\.5)$", q)
            if om:
                totals_by_prefix[om.group(1).strip().lower()].append((float(om.group(2)), m))

        for team, sp in by_team.items():
            if "-2.5" in sp and "-1.5" in sp and sports_cnt < 14:
                add_pair("SPORTS_STRUCTURAL", pack_poly(ev, sp["-2.5"], "m1"), pack_poly(ev, sp["-1.5"], "m2"), "IMPLIES", f"{team} -2.5 strictly implies -1.5.")
                sports_cnt += 1
        t15 = [t for t, sp in by_team.items() if "-1.5" in sp]
        if len(t15) >= 2 and sports_cnt < 14:
            add_pair("SPORTS_STRUCTURAL", pack_poly(ev, by_team[t15[0]]["-1.5"], "m1"), pack_poly(ev, by_team[t15[1]]["-1.5"], "m2"), "MUTUALLY_EXCLUSIVE", "Opposing teams cannot both win by >=2.")
            sports_cnt += 1
        for pref, tots in totals_by_prefix.items():
            tots.sort(key=lambda x: x[0])
            if len(tots) >= 2 and tots[-1][0] > tots[0][0] and sports_cnt < 14:
                add_pair("SPORTS_STRUCTURAL", pack_poly(ev, tots[-1][1], "m1"), pack_poly(ev, tots[0][1], "m2"), "IMPLIES", f"Higher O/U ({tots[-1][0]}) strictly implies lower O/U ({tots[0][0]}).")
                sports_cnt += 1
                break

    # ------------------------------------------------------------------
    # 4. CROSS_EVENT_SEMANTIC (12 pairs: Polymarket cross-event Macro + Crypto windows)
    # ------------------------------------------------------------------
    ce_specs = [
        (fed_dec, "increase interest rates by 25 bps", fed_hike_2026, "rate hike", "IMPLIES", "Dec +25bp hike implies another Fed hike in 2026."),
        (fed_dec, "increase interest rates by 50+ bps", fed_hike_2026, "rate hike", "IMPLIES", "Dec +50bp hike implies another Fed hike in 2026."),
        (fed_dec, "decrease interest rates by 25 bps", fed_cuts_2026, "0 (0 bps)", "MUTUALLY_EXCLUSIVE", "Dec cut excludes 0 total 2026 cuts."),
        (fed_dec, "decrease interest rates by 50+ bps", fed_cuts_2026, "0 (0 bps)", "MUTUALLY_EXCLUSIVE", "Dec 50+bp cut excludes 0 total 2026 cuts."),
        (btc_dec, "$35,000", btc_2026, "$35,000", "IMPLIES", "BTC dip $35k in Dec => dip $35k in 2026 (same Binance 1m Low oracle)."),
        (btc_dec, "$40,000", btc_2026, "$40,000", "IMPLIES", "BTC dip $40k in Dec => dip $40k in 2026."),
        (btc_dec, "$100,000", btc_2026, "$100,000", "IMPLIES", "BTC reach $100k in Dec => reach $100k in 2026."),
        (btc_dec, "$100,000", btc_2026, "$95,000", "IMPLIES", "BTC reach $100k in Dec => reach $95k in 2026."),
        (eth_dec, "$3,000", eth_2026, "$3,000", "IMPLIES", "ETH reach $3k in Dec => reach $3k in 2026."),
        (eth_dec, "$700", eth_2026, "$700", "IMPLIES", "ETH dip $700 in Dec => dip $700 in 2026."),
        (btc_wk, "$52,000", btc_dec, "$52,000", "IMPLIES", "BTC reach $52k in Nov 30-Dec 6 => reach $52k in Dec (only if post-Dec1; check)."),
        (btc_d5, "$50,000", btc_wk, "$50,000", "IMPLIES", "BTC reach $50k on Dec 5 => reach $50k in Nov 30-Dec 6."),
    ]
    for ea, qa, eb, qb, rel, rat in ce_specs:
        ma, mb = find_poly_m(ea, qa), find_poly_m(eb, qb)
        if ma and mb and "Nov 30-Dec 6 => reach $52k in Dec" not in rat:
            add_pair("CROSS_EVENT_SEMANTIC", pack_poly(ea, ma, "m1"), pack_poly(eb, mb, "m2"), rel, rat)

    # ------------------------------------------------------------------
    # 5. CROSS_PLATFORM_POLY_KALSHI (16 genuine Polymarket <-> Kalshi pairs!)
    # ------------------------------------------------------------------
    k_fed_dec = find_kalshi_ev("KXFEDDECISION", "26DEC")
    k_fed_jan = find_kalshi_ev("KXFEDDECISION", "27JAN")
    k_dem = find_kalshi_ev("KXPRESNOMD", "28")
    k_rep = find_kalshi_ev("KXPRESNOMR", "28")

    # Fed Dec & Jan cross-platform EQUIVALENT + IMPLIES + MUTUALLY_EXCLUSIVE
    xp_fed_specs = [
        (fed_dec, "decrease interest rates by 25 bps", k_fed_dec, "Cut 25bps", "EQUIVALENT", "Same Dec 9, 2026 FOMC -25bp decision on Polymarket & Kalshi."),
        (fed_dec, "no change", k_fed_dec, "Maintain", "EQUIVALENT", "Same Dec 9, 2026 FOMC hold decision on Polymarket & Kalshi."),
        (fed_dec, "increase interest rates by 25 bps", k_fed_dec, "Hike 25bps", "EQUIVALENT", "Same Dec 9, 2026 FOMC +25bp hike on Polymarket & Kalshi."),
        (fed_dec, "increase interest rates by 50+ bps", k_fed_dec, "Hike >25bps", "EQUIVALENT", "Same Dec 9, 2026 FOMC >=+50bp hike on Polymarket & Kalshi."),
        (fed_dec, "decrease interest rates by 25 bps", k_fed_dec, "Hike 25bps", "MUTUALLY_EXCLUSIVE", "Cross-platform disjoint Dec FOMC outcomes (-25bp vs +25bp)."),
        (fed_dec, "no change", k_fed_dec, "Hike 25bps", "MUTUALLY_EXCLUSIVE", "Cross-platform disjoint Dec FOMC outcomes (hold vs +25bp)."),
        (fed_jan, "no change", k_fed_jan, "Maintain", "EQUIVALENT", "Same Jan 2027 FOMC hold decision on Polymarket & Kalshi."),
        (fed_jan, "decrease interest rates by 25 bps", k_fed_jan, "Cut 25bps", "EQUIVALENT", "Same Jan 2027 FOMC -25bp cut on Polymarket & Kalshi."),
    ]
    for pe, pq, ke, kq, rel, rat in xp_fed_specs:
        pm, km = find_poly_m(pe, pq), find_kalshi_m(ke, kq)
        if pm and km:
            add_pair("CROSS_PLATFORM_POLY_KALSHI", pack_poly(pe, pm, "m1"), pack_kalshi(ke, km, "m2"), rel, rat)

    # Cross-platform Kalshi Fed Hike => Polymarket Another Fed Hike 2026
    km_hike25 = find_kalshi_m(k_fed_dec, "Hike 25bps")
    pm_hike26 = find_poly_m(fed_hike_2026, "rate hike")
    if km_hike25 and pm_hike26:
        add_pair("CROSS_PLATFORM_POLY_KALSHI", pack_kalshi(k_fed_dec, km_hike25, "m1"), pack_poly(fed_hike_2026, pm_hike26, "m2"), "IMPLIES", "Kalshi Dec +25bp Fed hike strictly implies Polymarket another Fed hike in 2026.")

    # Cross-platform 2028 Dem & Rep Nominees (same party convention nomination)
    for cand in ("Gavin Newsom", "Alexandria Ocasio-Cortez", "Josh Shapiro", "Pete Buttigieg"):
        pm, km = find_poly_m(dem_2028, cand), find_kalshi_m(k_dem, cand)
        if pm and km:
            add_pair("CROSS_PLATFORM_POLY_KALSHI", pack_poly(dem_2028, pm, "m1"), pack_kalshi(k_dem, km, "m2"), "EQUIVALENT", f"Same 2028 Democratic presidential nominee ({cand}) on Polymarket & Kalshi.")
    for cand in ("JD Vance", "Marco Rubio", "Ron DeSantis"):
        pm, km = find_poly_m(rep_2028, cand), find_kalshi_m(k_rep, cand)
        if pm and km:
            add_pair("CROSS_PLATFORM_POLY_KALSHI", pack_poly(rep_2028, pm, "m1"), pack_kalshi(k_rep, km, "m2"), "EQUIVALENT", f"Same 2028 Republican presidential nominee ({cand}) on Polymarket & Kalshi.")

    # ------------------------------------------------------------------
    # 6. HARD_NEGATIVE_CORRELATED (15 pairs: plausible/correlated, NOT implied)
    # ------------------------------------------------------------------
    hn_specs = [
        (btc_2026, "$35,000", btc_dec, "$35,000", "Reversed window: 2026 dip does NOT imply December dip."),
        (btc_2026, "$40,000", btc_dec, "$40,000", "Reversed window: 2026 dip does NOT imply December dip."),
        (eth_2026, "$3,000", eth_dec, "$3,000", "Reversed window: 2026 reach does NOT imply December reach."),
        (eth_2026, "$700", eth_dec, "$700", "Reversed window: 2026 dip does NOT imply December dip."),
        (fed_dec, "decrease interest rates by 25 bps", btc_2026, "$100,000", "Macro-crypto correlation != logical implication."),
        (fed_dec, "no change", btc_dec, "$35,000", "Unrelated macro/crypto outcomes."),
        (fed_hike_2026, "rate hike", fed_dec, "increase interest rates by 25 bps", "Reversed implication: 2026 hike could be +50bp or another meeting."),
        (btc_2026, "$100,000", eth_2026, "$4,000", "High BTC/ETH correlation != logical implication."),
        (btc_2026, "$150,000", eth_2026, "$5,000", "High BTC/ETH correlation != logical implication."),
        (fed_dec, "increase interest rates by 25 bps", fed_jan, "increase interest rates by 25 bps", "Consecutive FOMC meetings are correlated, NOT logically implied."),
        (dem_2028, "Gavin Newsom", us_2028, "Gavin Newsom", "Winning Dem nomination does NOT imply winning general election."),
        (dem_2028, "Alexandria Ocasio-Cortez", us_2028, "Alexandria Ocasio-Cortez", "Winning Dem nomination does NOT imply winning general election."),
        (rep_2028, "JD Vance", us_2028, "JD Vance", "Winning Rep nomination does NOT imply winning general election."),
        (rep_2028, "Marco Rubio", us_2028, "Marco Rubio", "Winning Rep nomination does NOT imply winning general election."),
    ]
    for ea, qa, eb, qb, rat in hn_specs:
        ma, mb = find_poly_m(ea, qa), find_poly_m(eb, qb)
        if ma and mb:
            add_pair("HARD_NEGATIVE_CORRELATED", pack_poly(ea, ma, "m1"), pack_poly(eb, mb, "m2"), "NONE", rat)

    # ------------------------------------------------------------------
    # 7. RULE_TRAP (16 REAL subtle rule/oracle traps — Polymarket <-> Kalshi & intra-venue!)
    # ------------------------------------------------------------------
    k_btc_max = find_kalshi_ev("KXBTCMAXY")
    k_btc_min = find_kalshi_ev("KXBTCMINY")
    k_eth_max = find_kalshi_ev("KXETHMAXY")
    k_pres = find_kalshi_ev("KXPRESPERSON", "28")
    k_israel = find_kalshi_ev("KXNEXTISRAELPM")

    # Trap Group A: Cross-Platform Crypto Oracle & Start-Window Mismatch (Binance 1m vs CF Benchmarks BRTI!)
    for p_ev, p_q, k_ev, k_q, desc in [
        (btc_2026, "$100,000", k_btc_max, "99,999", "Oracle + Start-Date Trap: Polymarket uses Binance BTC/USDT 1m High (from Nov 24, 2025); Kalshi uses CF Benchmarks BRTI trimmed mean (from Jan 2, 2026)."),
        (btc_2026, "$150,000", k_btc_max, "149,999", "Oracle + Start-Date Trap: Binance 1m High vs Kalshi CF Benchmarks BRTI."),
        (btc_2026, "$200,000", k_btc_max, "199,999", "Oracle + Start-Date Trap: Binance 1m High vs Kalshi CF Benchmarks BRTI."),
        (btc_2026, "$30,000", k_btc_min, "30,000", "Oracle Trap: Polymarket Binance 1m Low vs Kalshi CF Benchmarks BRTI."),
        (btc_2026, "$40,000", k_btc_min, "40,000", "Oracle Trap: Polymarket Binance 1m Low vs Kalshi CF Benchmarks BRTI."),
        (eth_2026, "$4,000", k_eth_max, "3,999", "Oracle Trap: Polymarket Binance ETH/USDT 1m High vs Kalshi CF Benchmarks ETH RTI."),
        (eth_2026, "$5,000", k_eth_max, "4,999", "Oracle Trap: Polymarket Binance ETH/USDT 1m High vs Kalshi CF Benchmarks ETH RTI."),
    ]:
        pm, km = find_poly_m(p_ev, p_q), find_kalshi_m(k_ev, k_q)
        if pm and km:
            add_pair("RULE_TRAP", pack_poly(p_ev, pm, "m1"), pack_kalshi(k_ev, km, "m2"), "RULE_TRAP", desc)

    # Trap Group B: Cross-Platform Inauguration (Kalshi) vs Election Winner (Polymarket)
    for cand in ("Gavin Newsom", "JD Vance", "Marco Rubio"):
        pm, km = find_poly_m(us_2028, cand), find_kalshi_m(k_pres, cand)
        if pm and km:
            add_pair(
                "RULE_TRAP",
                pack_poly(us_2028, pm, "m1"),
                pack_kalshi(k_pres, km, "m2"),
                "RULE_TRAP",
                f"Inauguration vs Election Trap: Polymarket resolves on winning the Nov 2028 election; Kalshi resolves on being inaugurated in Jan 2029 ({cand}).",
            )

    # Trap Group C: Cross-Platform Israel PM ("After next election" vs "First NEW person to succeed Netanyahu")
    for cand in ("Naftali Bennett", "Yair Lapid", "Benny Gantz"):
        pm, km = find_poly_m(israel_pm, cand), find_kalshi_m(k_israel, cand)
        if pm and km:
            add_pair(
                "RULE_TRAP",
                pack_poly(israel_pm, pm, "m1"),
                pack_kalshi(k_israel, km, "m2"),
                "RULE_TRAP",
                f"Semantic Succession Trap: Kalshi resolves on first NEW/acting PM before or after election; Polymarket resolves specifically on PM after the next election ({cand}).",
            )

    # Trap Group D: Independent / Third-Party Run Trap (Winning Presidency => Winning Party Nomination)
    for cand, nom_ev in [("Gavin Newsom", dem_2028), ("JD Vance", rep_2028)]:
        m_win, m_nom = find_poly_m(us_2028, cand), find_poly_m(nom_ev, cand)
        if m_win and m_nom:
            add_pair(
                "RULE_TRAP",
                pack_poly(us_2028, m_win, "m1"),
                pack_poly(nom_ev, m_nom, "m2"),
                "RULE_TRAP",
                f"Independent-Run Edge Case: {cand} could theoretically win 2028 Presidency as an Independent/write-in without winning the party nomination.",
            )

    # Trap Group E: Pre-Window Asymmetry (Weekly Nov 30-Dec 6 => Dec 5)
    if btc_wk and btc_d5:
        mw = find_poly_m(btc_wk, "$50,000") or (live_poly_markets(btc_wk)[0] if live_poly_markets(btc_wk) else None)
        md = find_poly_m(btc_d5, "$50,000") or (live_poly_markets(btc_d5)[0] if live_poly_markets(btc_d5) else None)
        if mw and md:
            add_pair(
                "RULE_TRAP",
                pack_poly(btc_wk, mw, "m1"),
                pack_poly(btc_d5, md, "m2"),
                "RULE_TRAP",
                "Pre-window asymmetry: Nov 30-Dec 6 includes 5 days before Dec 5, so weekly hit does NOT imply Dec 5 hit.",
            )

    return pairs


def main() -> None:
    pairs = build_dataset()
    by_cat: Dict[str, int] = defaultdict(int)
    by_venue: Dict[str, int] = defaultdict(int)
    for p in pairs:
        by_cat[p["category"]] += 1
        by_venue["+".join(p["venues"])] += 1

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {
                "version": "v2_multi_logic_cross_platform_100",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "total_pairs": len(pairs),
                "category_counts": dict(by_cat),
                "venue_counts": dict(by_venue),
                "note": "Real live Polymarket + Kalshi markets with complete untruncated legal resolution rules; zero deadline-only temporal padding.",
                "pairs": pairs,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Built V2 Multi-Logic + Cross-Platform Benchmark: {len(pairs)} real pairs -> {OUT_PATH}")
    print("By Category:")
    for k, v in by_cat.items():
        print(f"  - {k:28s}: {v}")
    print("By Venue:")
    for k, v in by_venue.items():
        print(f"  - {k:28s}: {v}")


if __name__ == "__main__":
    main()
