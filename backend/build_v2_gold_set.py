"""
Build a balanced, multi-logic-type V2 Benchmark Dataset from LIVE Polymarket markets
(zero deadline-only temporal padding).

Categories (6 distinct non-temporal / multi-logic categories):
  1. PRICE_THRESHOLD_IMPLIES   : Numeric reach/dip threshold nesting (positive + reversed negative)
  2. MUTUALLY_EXCLUSIVE        : Disjoint outcomes across Fed, Elections, Sports opposing spreads
  3. SPORTS_STRUCTURAL_IMPLIES : Spreads (-2.5 => -1.5), Totals (O3.5 => O2.5), BTTS => O1.5
  4. CROSS_EVENT_SEMANTIC      : Distinct event pages with macro/political/window-nested implications
  5. HARD_NEGATIVE_CORRELATED  : Plausible/correlated pairs that are NOT logically implied
  6. RULE_TRAP                 : Surface-similar pairs broken by resolution rule details

Outputs:
  backend/evidence/gold_set_v2_candidates.json (with full untruncated rules_text, ready for human review)
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
HEADERS = {"User-Agent": "LogicArb-V2Dataset/1.0", "Accept": "application/json"}
OUT_PATH = Path(__file__).resolve().parent / "evidence" / "gold_set_v2_candidates.json"


def fetch_top_events(limit: int = 200) -> List[dict]:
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


def live_markets(ev: dict) -> List[dict]:
    return [
        m for m in ev.get("markets", [])
        if m.get("enableOrderBook")
        and not m.get("closed", False)
        and m.get("active", True)
        and m.get("clobTokenIds")
    ]


def pack_market(ev: dict, m: dict, short_id: str) -> Dict[str, Any]:
    return {
        "id": short_id,
        "event_slug": ev.get("slug") or "",
        "event_title": ev.get("title") or "",
        "market_slug": m.get("slug") or "",
        "question": (m.get("question") or m.get("groupItemTitle") or "").strip(),
        "end_date": m.get("endDate") or ev.get("endDate") or "",
        "resolution_source": m.get("resolutionSource") or ev.get("resolutionSource") or "Polymarket UMA Oracle",
        "rules_text": (m.get("description") or ev.get("description") or "").strip(),
        "neg_risk": bool(ev.get("negRisk", False)),
    }


def make_pair(
    pair_id: int,
    category: str,
    m_a: Dict[str, Any],
    m_b: Dict[str, Any],
    expected_relation: str,
    rationale: str,
) -> Dict[str, Any]:
    return {
        "pair_id": pair_id,
        "category": category,
        "market_a": m_a,
        "market_b": m_b,
        "expected_relation": expected_relation,  # IMPLIES | MUTUALLY_EXCLUSIVE | NONE | RULE_TRAP
        "draft_rationale": rationale,
        "human_verified": False,
        "human_label": None,
        "human_notes": "",
    }


def build_dataset() -> List[Dict[str, Any]]:
    events = fetch_top_events(200)
    pairs: List[Dict[str, Any]] = []
    pid = 1

    def find_event(substr: str) -> Optional[dict]:
        sl = substr.lower()
        for e in events:
            if sl in (e.get("title") or "").lower():
                return e
        return None

    def find_market(ev: Optional[dict], substr: str) -> Optional[dict]:
        if not ev:
            return None
        sl = substr.lower()
        for m in live_markets(ev):
            if sl in (m.get("question") or "").lower():
                return m
        return None

    # ------------------------------------------------------------------
    # 1. PRICE_THRESHOLD (5 positive IMPLIES + 5 reversed-direction NONE)
    # ------------------------------------------------------------------
    btc_2026 = find_event("What price will Bitcoin hit in 2026?")
    eth_2026 = find_event("What price will Ethereum hit in 2026?")

    threshold_specs = [
        (btc_2026, "$200,000", "$150,000", "IMPLIES", "Hitting $200k strictly implies hitting $150k in same window/oracle."),
        (btc_2026, "$150,000", "$100,000", "IMPLIES", "Hitting $150k strictly implies hitting $100k in same window/oracle."),
        (btc_2026, "$15,000", "$30,000", "IMPLIES", "Dipping to $15k strictly implies dipping to $30k (lower dip implies higher dip)."),
        (eth_2026, "$5,000", "$4,000", "IMPLIES", "ETH reaching $5,000 implies reaching $4,000."),
        (eth_2026, "$1,000", "$1,200", "IMPLIES", "ETH dipping to $1,000 implies dipping to $1,200."),
        # Reversed-direction traps (NONE)
        (btc_2026, "$100,000", "$200,000", "NONE", "Reversed reach direction: hitting $100k does NOT imply hitting $200k."),
        (btc_2026, "$35,000", "$15,000", "NONE", "Reversed dip direction: dipping to $35k does NOT imply dipping to $15k."),
        (btc_2026, "$40,000", "$25,000", "NONE", "Reversed dip direction: dipping to $40k does NOT imply dipping to $25k."),
        (eth_2026, "$4,000", "$5,000", "NONE", "Reversed reach direction: ETH $4k does NOT imply $5k."),
        (btc_2026, "$95,000", "$35,000", "NONE", "Opposite directions (reach $95k vs dip $35k): neither implies the other."),
    ]
    for ev, qa, qb, rel, rat in threshold_specs:
        ma = find_market(ev, qa)
        mb = find_market(ev, qb)
        if ma and mb:
            pairs.append(make_pair(pid, "PRICE_THRESHOLD", pack_market(ev, ma, "m1"), pack_market(ev, mb, "m2"), rel, rat))
            pid += 1

    # ------------------------------------------------------------------
    # 2. MUTUALLY_EXCLUSIVE (Fed, Elections, Sports opposing spreads)
    # ------------------------------------------------------------------
    fed_dec = find_event("Fed Decision in December?")
    french_elec = find_event("Next French Presidential Election")
    us_2028 = find_event("Presidential Election Winner 2028")
    dem_2028 = find_event("Democratic Presidential Nominee 2028")

    me_specs = [
        (fed_dec, "decrease interest rates by 25 bps", "increase interest rates by 25 bps", "Fed cannot simultaneously cut 25 bps and hike 25 bps in December."),
        (fed_dec, "no change", "increase interest rates by 25 bps", "No change and +25 bps hike are mutually exclusive FOMC outcomes."),
        (fed_dec, "decrease interest rates by 50+ bps", "decrease interest rates by 25 bps", "Disjoint FOMC rate cut buckets (-50+ vs -25)."),
        (fed_dec, "increase interest rates by 25 bps", "increase interest rates by 50+ bps", "Disjoint FOMC rate hike buckets (+25 vs +50+)."),
    ]
    for ev, qa, qb, rat in me_specs:
        ma = find_market(ev, qa)
        mb = find_market(ev, qb)
        if ma and mb:
            pairs.append(make_pair(pid, "MUTUALLY_EXCLUSIVE", pack_market(ev, ma, "m1"), pack_market(ev, mb, "m2"), "MUTUALLY_EXCLUSIVE", rat))
            pid += 1

    for ev, label in [(french_elec, "French Presidential"), (us_2028, "US 2028 Presidential"), (dem_2028, "2028 Dem Nominee")]:
        if ev:
            lms = sorted(live_markets(ev), key=lambda m: float(m.get("liquidityNum") or 0), reverse=True)
            if len(lms) >= 4:
                pairs.append(make_pair(
                    pid, "MUTUALLY_EXCLUSIVE",
                    pack_market(ev, lms[0], "m1"), pack_market(ev, lms[1], "m2"),
                    "MUTUALLY_EXCLUSIVE", f"Single-winner {label} election: two distinct candidates cannot both win.",
                ))
                pid += 1
                pairs.append(make_pair(
                    pid, "MUTUALLY_EXCLUSIVE",
                    pack_market(ev, lms[2], "m1"), pack_market(ev, lms[3], "m2"),
                    "MUTUALLY_EXCLUSIVE", f"Single-winner {label} election: two distinct candidates cannot both win.",
                ))
                pid += 1

    # ------------------------------------------------------------------
    # 3. SPORTS_STRUCTURAL (Spreads -2.5 => -1.5, O/U Totals, Opposing Spreads)
    # ------------------------------------------------------------------
    sports_more = [e for e in events if "more markets" in (e.get("title") or "").lower()]
    sports_added = 0
    for ev in sports_more:
        if sports_added >= 10:
            break
        lms = live_markets(ev)
        # Find Spread (-2.5) => Spread (-1.5) for same team
        by_team_spread: Dict[str, Dict[str, dict]] = {}
        over_totals: List[Tuple[float, dict]] = []
        for m in lms:
            q = m.get("question") or ""
            sm = re.match(r"Spread:\s*(.+?)\s*\((-?\d+\.5)\)", q)
            if sm:
                by_team_spread.setdefault(sm.group(1).strip(), {})[sm.group(2)] = m
            om = re.search(r"O/U\s*(\d+\.5)", q)
            if om and "1H" not in q and "2H" not in q:
                over_totals.append((float(om.group(1)), m))

        for team, sp_map in by_team_spread.items():
            if "-2.5" in sp_map and "-1.5" in sp_map and sports_added < 10:
                pairs.append(make_pair(
                    pid, "SPORTS_STRUCTURAL",
                    pack_market(ev, sp_map["-2.5"], "m1"),
                    pack_market(ev, sp_map["-1.5"], "m2"),
                    "IMPLIES",
                    f"Winning by >=3 goals ({team} -2.5) strictly implies winning by >=2 goals ({team} -1.5).",
                ))
                pid += 1
                sports_added += 1

        # Opposing teams both -1.5 => MUTUALLY_EXCLUSIVE
        teams_neg15 = [t for t, sp in by_team_spread.items() if "-1.5" in sp]
        if len(teams_neg15) >= 2 and sports_added < 10:
            pairs.append(make_pair(
                pid, "SPORTS_STRUCTURAL",
                pack_market(ev, by_team_spread[teams_neg15[0]]["-1.5"], "m1"),
                pack_market(ev, by_team_spread[teams_neg15[1]]["-1.5"], "m2"),
                "MUTUALLY_EXCLUSIVE",
                "Both opposing teams cannot simultaneously win the same match by >=2 goals.",
            ))
            pid += 1
            sports_added += 1

    # ------------------------------------------------------------------
    # 4. CROSS_EVENT_SEMANTIC (Macro + Cross-Event Price Window)
    # ------------------------------------------------------------------
    fed_hike_2026 = find_event("Another Fed rate hike in 2026?")
    fed_cuts_2026 = find_event("How many Fed rate cuts in 2026?")
    btc_dec = find_event("What price will Bitcoin hit in December?")
    eth_dec = find_event("What price will Ethereum hit in December?")

    cross_specs = [
        (fed_dec, "increase interest rates by 25 bps", fed_hike_2026, "rate hike", "IMPLIES",
         "A 25 bps Fed rate hike at the Dec 2026 meeting implies another Fed rate hike occurred in 2026."),
        (fed_dec, "increase interest rates by 50+ bps", fed_hike_2026, "rate hike", "IMPLIES",
         "A 50+ bps Fed rate hike at the Dec 2026 meeting implies another Fed rate hike occurred in 2026."),
        (fed_dec, "decrease interest rates by 25 bps", fed_cuts_2026, "0 (0 bps)", "MUTUALLY_EXCLUSIVE",
         "Cutting 25 bps in December 2026 is mutually exclusive with 0 total Fed rate cuts in 2026."),
        (btc_dec, "$35,000", btc_2026, "$35,000", "IMPLIES",
         "BTC dipping to $35k in Dec 2026 (Binance 1m Low) implies dipping to $35k by Dec 31, 2026."),
        (btc_dec, "$40,000", btc_2026, "$40,000", "IMPLIES",
         "BTC dipping to $40k in Dec 2026 (Binance 1m Low) implies dipping to $40k by Dec 31, 2026."),
        (btc_dec, "$100,000", btc_2026, "$100,000", "IMPLIES",
         "BTC reaching $100k in Dec 2026 implies reaching $100k in 2026."),
        (eth_dec, "$3,000", eth_2026, "$3,000", "IMPLIES",
         "ETH reaching $3k in Dec 2026 implies reaching $3k in 2026."),
        (eth_dec, "$700", eth_2026, "$700", "IMPLIES",
         "ETH dipping to $700 in Dec 2026 implies dipping to $700 in 2026."),
    ]
    for ev_a, qa, ev_b, qb, rel, rat in cross_specs:
        ma = find_market(ev_a, qa)
        mb = find_market(ev_b, qb)
        if ma and mb:
            pairs.append(make_pair(pid, "CROSS_EVENT_SEMANTIC", pack_market(ev_a, ma, "m1"), pack_market(ev_b, mb, "m2"), rel, rat))
            pid += 1

    # ------------------------------------------------------------------
    # 5. HARD_NEGATIVE_CORRELATED (Correlated / Plausible, but NOT Implied!)
    # ------------------------------------------------------------------
    hard_neg_specs = [
        (btc_2026, "$35,000", btc_dec, "$35,000", "NONE",
         "Reversed window: dipping to $35k sometime in 2026 does NOT imply it dipped in December."),
        (eth_2026, "$3,000", eth_dec, "$3,000", "NONE",
         "Reversed window: ETH reaching $3k in 2026 does NOT imply it happened in December."),
        (fed_dec, "decrease interest rates by 25 bps", btc_2026, "$100,000", "NONE",
         "Macro correlation != logical implication: a Fed rate cut does NOT logically guarantee BTC hits $100k."),
        (fed_hike_2026, "rate hike", fed_dec, "increase interest rates by 25 bps", "NONE",
         "Reversed implication: a 2026 Fed hike could be 50+ bps or at another meeting, not necessarily +25 bps in Dec."),
        (btc_2026, "$100,000", eth_2026, "$4,000", "NONE",
         "High asset correlation != logical implication: BTC hitting $100k does NOT logically imply ETH hits $4k."),
        (fed_dec, "no change", btc_dec, "$35,000", "NONE",
         "Unrelated macro/crypto outcomes: no logical implication."),
    ]
    for ev_a, qa, ev_b, qb, rel, rat in hard_neg_specs:
        ma = find_market(ev_a, qa)
        mb = find_market(ev_b, qb)
        if ma and mb:
            pairs.append(make_pair(pid, "HARD_NEGATIVE_CORRELATED", pack_market(ev_a, ma, "m1"), pack_market(ev_b, mb, "m2"), rel, rat))
            pid += 1

    # Add Dem Nominee => 2028 President Winner (FALSE!) and Winner => Nominee (subtly FALSE due to independent run!)
    if dem_2028 and us_2028:
        for cand in ("Gavin Newsom", "Alexandria Ocasio-Cortez"):
            m_nom = find_market(dem_2028, cand)
            m_win = find_market(us_2028, cand)
            if m_nom and m_win:
                pairs.append(make_pair(
                    pid, "HARD_NEGATIVE_CORRELATED",
                    pack_market(dem_2028, m_nom, "m1"), pack_market(us_2028, m_win, "m2"),
                    "NONE",
                    f"Winning the Democratic nomination ({cand}) does NOT imply winning the 2028 General Election.",
                ))
                pid += 1

    # ------------------------------------------------------------------
    # 6. RULE_TRAP (Real subtle rule-mismatch traps!)
    # ------------------------------------------------------------------
    # Trap A: Winning 2028 General Election vs Winning Democratic Nomination (could theoretically win as Independent/write-in!)
    if us_2028 and dem_2028:
        for cand in ("Gavin Newsom", "JD Vance"):
            m_win = find_market(us_2028, cand)
            ev_nom = dem_2028 if cand == "Gavin Newsom" else find_event("Republican Presidential Nominee 2028")
            m_nom = find_market(ev_nom, cand)
            if m_win and m_nom:
                pairs.append(make_pair(
                    pid, "RULE_TRAP",
                    pack_market(us_2028, m_win, "m1"), pack_market(ev_nom, m_nom, "m2"),
                    "RULE_TRAP",
                    f"Subtle political rule edge case: {cand} could theoretically win the 2028 Presidency as an Independent/third-party candidate without winning the party nomination.",
                ))
                pid += 1

    # Trap B: Same event BTC Dec 5 vs BTC Nov 30-Dec 6 where Nov 30-Dec 6 started earlier (reversed direction trap)
    btc_dec5 = find_event("What price will Bitcoin hit on December 5?")
    btc_wk = find_event("What price will Bitcoin hit November 30-December 6?")
    if btc_dec5 and btc_wk:
        m_d5 = find_market(btc_dec5, "$50,000") or (live_markets(btc_dec5)[0] if live_markets(btc_dec5) else None)
        m_wk = find_market(btc_wk, "$50,000") or (live_markets(btc_wk)[0] if live_markets(btc_wk) else None)
        if m_d5 and m_wk:
            pairs.append(make_pair(
                pid, "RULE_TRAP",
                pack_market(btc_wk, m_wk, "m1"), pack_market(btc_dec5, m_d5, "m2"),
                "RULE_TRAP",
                "Pre-window asymmetry: Weekly window (Nov 30-Dec 6) includes 5 days BEFORE Dec 5, so weekly hit does NOT imply Dec 5 hit.",
            ))
            pid += 1

    return pairs


def main() -> None:
    pairs = build_dataset()
    by_cat: Dict[str, int] = {}
    for p in pairs:
        by_cat[p["category"]] = by_cat.get(p["category"], 0) + 1

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {
                "version": "v2_multi_logic_draft",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "total_pairs": len(pairs),
                "category_counts": by_cat,
                "note": "Real live Polymarket markets with complete untruncated rules_text; zero deadline-only temporal padding. Ready for human verification and benchmark evaluation.",
                "pairs": pairs,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Built V2 Multi-Logic Gold Set Draft: {len(pairs)} real Polymarket pairs -> {OUT_PATH}")
    for cat, cnt in by_cat.items():
        print(f"  - {cat:28s}: {cnt}")


if __name__ == "__main__":
    main()
