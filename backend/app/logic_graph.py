"""Deterministic Z3 logic graph: consistency checking, transitive closure, and feasible world states."""

from __future__ import annotations

from itertools import product
from typing import Dict, List, Tuple

from z3 import And, Bool, Implies, Not, Or, Solver, unsat

from .schemas import LogicEdge, MarketInfo


def _add_edge_constraint(solver: Solver, vars_map: Dict[str, Bool], edge: LogicEdge) -> None:
    if edge.source not in vars_map or edge.target not in vars_map:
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
    Validates logical consistency with Z3, derives implicit transitive IMPLIES edges,
    and partitions all 2^n binary assignments into (feasible_states, infeasible_states).

    Returns:
        (is_consistent, augmented_edges, feasible_states, infeasible_states)
    """
    market_ids = [m.id for m in markets]
    vars_map = {mid: Bool(mid) for mid in market_ids}

    base_solver = Solver()
    for edge in edges:
        _add_edge_constraint(base_solver, vars_map, edge)

    if base_solver.check() == unsat:
        return False, list(edges), [], []

    # Derive implicit transitive IMPLIES edges not already explicitly present
    existing_pairs = {
        (e.source, e.target)
        for e in edges
        if e.relation in ("IMPLIES", "EQUIVALENT")
    }
    augmented_edges = list(edges)

    for src in market_ids:
        for dst in market_ids:
            if src == dst or (src, dst) in existing_pairs:
                continue
            # Check if constraints entail (src => dst), i.e., (src AND NOT dst) is unsat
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

    # Enumerate feasible vs. logically impossible world states (for n <= 8)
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
        # Fallback for larger graphs: iteratively extract models via blocking clauses
        enum_solver = Solver()
        for edge in edges:
            _add_edge_constraint(enum_solver, vars_map, edge)
        while enum_solver.check() != unsat and len(feasible_states) < 256:
            model = enum_solver.model()
            assignment = {mid: bool(model.evaluate(vars_map[mid], model_completion=True)) for mid in market_ids}
            feasible_states.append(assignment)
            enum_solver.add(Or([vars_map[mid] != assignment[mid] for mid in market_ids]))

    return True, augmented_edges, feasible_states, infeasible_states
