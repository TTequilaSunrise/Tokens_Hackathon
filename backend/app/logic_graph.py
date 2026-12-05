"""Deterministic Z3 logic graph: temporal sanity guardrails, consistency check, transitive closure, and world states."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from itertools import product
from typing import Dict, List, Optional, Tuple

from z3 import And, Bool, Implies, Not, Or, Solver, unsat

from .schemas import LogicEdge, MarketInfo

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}


def extract_market_deadline(m: MarketInfo) -> Optional[datetime]:
    """Deterministically extracts deadline date from question text ('by Month DD, YYYY') or end_date."""
    q = m.question or ""
    match = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+(\d{1,2}),?\s+(20\d{2})\b",
        q,
        flags=re.IGNORECASE,
    )
    if match:
        mon = _MONTHS[match.group(1).lower()]
        day = int(match.group(2))
        yr = int(match.group(3))
        try:
            return datetime(yr, mon, day, tzinfo=timezone.utc)
        except ValueError:
            pass

    if m.end_date:
        try:
            dt = datetime.fromisoformat(m.end_date.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _parse_iso_end_date(m: MarketInfo) -> Optional[datetime]:
    if not m.end_date:
        return None
    try:
        dt = datetime.fromisoformat(m.end_date.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def filter_deterministic_edge_errors(
    markets: List[MarketInfo],
    edges: List[LogicEdge],
) -> Tuple[List[LogicEdge], List[LogicEdge]]:
    """
    Deterministic sanity guardrail before Z3:
      - For IMPLIES edges between deadline-nested markets, if source_deadline is strictly later
        than target_deadline (beyond UTC/ET midnight tolerance), reject the hallucinated edge!
      - If both markets share the same ISO end_date (within 24h), never treat them as reversed.
      - Returns (accepted_edges, rejected_edges).
    """
    mkt_map = {m.id: m for m in markets}
    deadlines = {m.id: extract_market_deadline(m) for m in markets}
    raw_ends = {m.id: _parse_iso_end_date(m) for m in markets}

    accepted: List[LogicEdge] = []
    rejected: List[LogicEdge] = []

    for e in edges:
        if e.rejected:
            rejected.append(e)
            continue

        if e.relation == "IMPLIES" and e.source in mkt_map and e.target in mkt_map:
            re_src = raw_ends.get(e.source)
            re_dst = raw_ends.get(e.target)
            same_iso_end = (
                re_src is not None
                and re_dst is not None
                and abs((re_src - re_dst).total_seconds()) <= 86400
            )
            d_src = deadlines.get(e.source)
            d_dst = deadlines.get(e.target)
            if (
                not same_iso_end
                and d_src
                and d_dst
                and (d_src - d_dst).total_seconds() > 36 * 3600
            ):
                bad = e.model_copy(
                    update={
                        "rejected": True,
                        "reasoning": (
                            f"[DETERMINISTIC TEMPORAL GUARDRAIL BLOCKED] Later deadline "
                            f"({d_src.date()}) CANNOT imply earlier deadline ({d_dst.date()}). "
                            f"Original LLM claim: {e.reasoning}"
                        ),
                    }
                )
                rejected.append(bad)
                continue

        accepted.append(e)

    return accepted, rejected


def _add_edge_constraint(solver: Solver, vars_map: Dict[str, Bool], edge: LogicEdge) -> None:
    if edge.rejected or edge.source not in vars_map or edge.target not in vars_map:
        return
    a = vars_map[edge.source]
    b = vars_map[edge.target]

    if edge.relation == "IMPLIES":
        solver.add(Implies(a, b))
    elif edge.relation == "EQUIVALENT":
        solver.add(a == b)
    elif edge.relation == "MUTUALLY_EXCLUSIVE":
        solver.add(Not(And(a, b)))
    elif edge.relation == "COLLECTIVELY_EXHAUSTIVE":
        solver.add(Or(a, b))
    elif edge.relation == "COMPLEMENTARY":
        solver.add(a != b)


def build_logic_graph_and_states(
    markets: List[MarketInfo],
    edges: List[LogicEdge],
) -> Tuple[bool, List[LogicEdge], List[Dict[str, bool]], List[Dict[str, bool]]]:
    """
    Applies deterministic temporal guardrails, validates consistency with Z3,
    derives implicit transitive IMPLIES edges via UNSAT check (Constraints & A & ~C),
    and enumerates feasible vs. logically impossible world states.
    """
    active_edges, rejected_edges = filter_deterministic_edge_errors(markets, edges)

    market_ids = [m.id for m in markets]
    vars_map = {mid: Bool(mid) for mid in market_ids}

    base_solver = Solver()
    for edge in active_edges:
        _add_edge_constraint(base_solver, vars_map, edge)

    if base_solver.check() == unsat:
        return False, active_edges + rejected_edges, [], []

    existing_pairs = {
        (e.source, e.target)
        for e in active_edges
        if e.relation in ("IMPLIES", "EQUIVALENT")
    }
    augmented_edges = list(active_edges)

    for src in market_ids:
        for dst in market_ids:
            if src == dst or (src, dst) in existing_pairs:
                continue
            base_solver.push()
            base_solver.add(And(vars_map[src], Not(vars_map[dst])))
            entailed = base_solver.check() == unsat
            base_solver.pop()
            if entailed:
                augmented_edges.append(
                    LogicEdge(
                        source=src,
                        target=dst,
                        relation="IMPLIES",
                        inferred_by="Z3_TRANSITIVE",
                        confidence=1.0,
                        reasoning=f"Formally entailed by Z3 transitive closure ({src} => {dst}).",
                    )
                )
                existing_pairs.add((src, dst))

    feasible_states: List[Dict[str, bool]] = []
    infeasible_states: List[Dict[str, bool]] = []

    if len(market_ids) <= 8:
        for bits in product([True, False], repeat=len(market_ids)):
            assignment = dict(zip(market_ids, bits))
            base_solver.push()
            for mid, val in assignment.items():
                base_solver.add(vars_map[mid] if val else Not(vars_map[mid]))
            is_sat = base_solver.check() != unsat
            base_solver.pop()
            if is_sat:
                feasible_states.append(assignment)
            else:
                infeasible_states.append(assignment)
    else:
        enum_solver = Solver()
        for edge in active_edges:
            _add_edge_constraint(enum_solver, vars_map, edge)
        while enum_solver.check() != unsat and len(feasible_states) < 256:
            model = enum_solver.model()
            assignment = {mid: bool(model.evaluate(vars_map[mid], model_completion=True)) for mid in market_ids}
            feasible_states.append(assignment)
            enum_solver.add(Or([vars_map[mid] != assignment[mid] for mid in market_ids]))

    return True, augmented_edges + rejected_edges, feasible_states, infeasible_states
