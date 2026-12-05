"""Exact per-orderbook-level Linear Programming arbitrage optimizer using official Polymarket fee formula."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np
from scipy.optimize import linprog

from .schemas import MarketInfo, OptimizationResult, OrderbookLevel, OrderLeg, WorldStateOutcome


def polymarket_taker_fee_per_share(price: float, fee_rate: float, exponent: float = 1.0) -> float:
    """
    Official Polymarket taker fee formula (docs.polymarket.com/trading/fees):
        fee_per_share = round(feeRate * (p * (1 - p))^exponent, 5)
    """
    if fee_rate <= 0.0 or price <= 0.0 or price >= 1.0:
        return 0.0
    return round(fee_rate * ((price * (1.0 - price)) ** exponent), 5)


def _compute_capital_lock_days(
    markets: List[MarketInfo],
    now: Optional[datetime] = None,
) -> Optional[int]:
    """Returns days until the latest market end_date (capital lockup horizon)."""
    ref_now = now or datetime.now(timezone.utc)
    max_days: Optional[int] = None
    for m in markets:
        if not m.end_date:
            continue
        try:
            dt_str = m.end_date.replace("Z", "+00:00")
            dt = datetime.fromisoformat(dt_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            days = max(1, int((dt - ref_now).total_seconds() // 86400))
            if max_days is None or days > max_days:
                max_days = days
        except Exception:
            continue
    return max_days


def solve_arbitrage_lp(
    markets: List[MarketInfo],
    feasible_states: List[Dict[str, bool]],
    infeasible_states: List[Dict[str, bool]],
    budget: float = 100.0,
    fee_rate_override: Optional[float] = None,
    unverified_headline_profit: Optional[float] = None,
    fixed_unit_spread_profit: Optional[float] = None,
    now: Optional[datetime] = None,
) -> OptimizationResult:
    """
    Exact multi-level orderbook LP using Polymarket's official price-dependent taker fee:
        eff_price_{i,l} = p_{i,l} + rate_i * (p_{i,l} * (1 - p_{i,l}))^exponent_i
        max_{x, t} t
        s.t.  sum_{i,l} (s_{j,i} - eff_price_{i,l}) * x_{i,l} >= t   for all feasible states j
              sum_{i,l} eff_price_{i,l} * x_{i,l} <= budget
              0 <= x_{i,l} <= L_{i,l}
              t >= 0
    """
    lock_days = _compute_capital_lock_days(markets, now=now)
    effective_report_rate = (
        fee_rate_override
        if fee_rate_override is not None
        else (max((0.0 if m.fees_enabled is False else m.fee_rate) for m in markets) if markets else 0.0)
    )

    if not markets or not feasible_states:
        return OptimizationResult(
            budget=round(budget, 2),
            fee_rate=round(effective_report_rate, 4),
            guaranteed_min_profit=0.0,
            unverified_headline_profit=unverified_headline_profit,
            fixed_unit_spread_profit=fixed_unit_spread_profit,
            roi_pct=0.0,
            capital_lock_days=lock_days,
            annualized_roi_pct=None,
            total_cost=0.0,
            feasible_state_count=len(feasible_states),
            eliminated_state_count=len(infeasible_states),
            legs=[],
            world_states=[],
        )

    contracts = []
    for m in markets:
        m_rate = (
            fee_rate_override
            if fee_rate_override is not None
            else (0.0 if m.fees_enabled is False else m.fee_rate)
        )
        m_exp = m.fee_exponent

        yes_levels = m.yes_asks if m.yes_asks else [OrderbookLevel(price=m.yes_ask, size=m.yes_liquidity)]
        no_levels = m.no_asks if m.no_asks else [OrderbookLevel(price=m.no_ask, size=m.no_liquidity)]

        for lvl_idx, lvl in enumerate(yes_levels):
            fee_ps = polymarket_taker_fee_per_share(lvl.price, m_rate, m_exp)
            contracts.append({
                "market_id": m.id,
                "question": m.question,
                "side": "BUY_YES",
                "level_index": lvl_idx,
                "raw_price": lvl.price,
                "eff_price": min(1.0, lvl.price + fee_ps),
                "liquidity": max(0.0, lvl.size),
            })
        for lvl_idx, lvl in enumerate(no_levels):
            fee_ps = polymarket_taker_fee_per_share(lvl.price, m_rate, m_exp)
            contracts.append({
                "market_id": m.id,
                "question": m.question,
                "side": "BUY_NO",
                "level_index": lvl_idx,
                "raw_price": lvl.price,
                "eff_price": min(1.0, lvl.price + fee_ps),
                "liquidity": max(0.0, lvl.size),
            })

    num_vars = len(contracts) + 1
    c = np.zeros(num_vars, dtype=float)
    c[-1] = -1.0

    rows = []
    rhs = []
    for state in feasible_states:
        row = np.zeros(num_vars, dtype=float)
        for idx, ct in enumerate(contracts):
            event_true = state[ct["market_id"]]
            payout = 1.0 if ((ct["side"] == "BUY_YES" and event_true) or (ct["side"] == "BUY_NO" and not event_true)) else 0.0
            row[idx] = ct["eff_price"] - payout
        row[-1] = 1.0
        rows.append(row)
        rhs.append(0.0)

    budget_row = np.zeros(num_vars, dtype=float)
    for idx, ct in enumerate(contracts):
        budget_row[idx] = ct["eff_price"]
    rows.append(budget_row)
    rhs.append(budget)

    A_ub = np.vstack(rows)
    b_ub = np.array(rhs, dtype=float)
    bounds = [(0.0, ct["liquidity"]) for ct in contracts] + [(0.0, None)]

    res = linprog(c, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")

    if not res.success or res.x is None:
        x_opt = np.zeros(len(contracts), dtype=float)
        t_opt = 0.0
    else:
        x_opt = res.x[:-1]
        t_opt = max(0.0, float(res.x[-1]))

    if t_opt <= 1e-6:
        x_opt = np.zeros(len(contracts), dtype=float)
        t_opt = 0.0

    legs: List[OrderLeg] = []
    total_cost = 0.0
    for idx, ct in enumerate(contracts):
        shares = float(x_opt[idx])
        if shares > 1e-4:
            cost = shares * ct["eff_price"]
            total_cost += cost
            legs.append(
                OrderLeg(
                    market_id=ct["market_id"],
                    question=ct["question"],
                    side=ct["side"],
                    level_index=ct["level_index"],
                    price=round(ct["raw_price"], 4),
                    effective_price=round(ct["eff_price"], 5),
                    shares=round(shares, 2),
                    cost=round(cost, 2),
                    liquidity_cap=round(ct["liquidity"], 2),
                    liquidity_capped=(ct["liquidity"] > 0 and shares >= ct["liquidity"] * 0.99),
                )
            )

    world_outcomes: List[WorldStateOutcome] = []
    for state in feasible_states:
        payout = 0.0
        for idx, ct in enumerate(contracts):
            shares = float(x_opt[idx])
            if shares <= 1e-4:
                continue
            event_true = state[ct["market_id"]]
            if (ct["side"] == "BUY_YES" and event_true) or (ct["side"] == "BUY_NO" and not event_true):
                payout += shares
        net = payout - total_cost
        world_outcomes.append(
            WorldStateOutcome(
                state=state,
                feasible=True,
                payout=round(payout, 2),
                net_profit=round(net, 2),
            )
        )

    for state in infeasible_states:
        world_outcomes.append(
            WorldStateOutcome(
                state=state,
                feasible=False,
                payout=0.0,
                net_profit=None,
            )
        )

    roi_pct = (t_opt / total_cost * 100.0) if total_cost > 1e-6 else 0.0
    ann_roi = round(roi_pct * (365.0 / lock_days), 2) if (lock_days and lock_days >= 7 and roi_pct > 0) else None

    return OptimizationResult(
        budget=round(budget, 2),
        fee_rate=round(effective_report_rate, 4),
        guaranteed_min_profit=round(t_opt, 2),
        unverified_headline_profit=round(unverified_headline_profit, 2) if unverified_headline_profit is not None else None,
        fixed_unit_spread_profit=round(fixed_unit_spread_profit, 2) if fixed_unit_spread_profit is not None else None,
        roi_pct=round(roi_pct, 2),
        capital_lock_days=lock_days,
        annualized_roi_pct=ann_roi,
        total_cost=round(total_cost, 2),
        feasible_state_count=len(feasible_states),
        eliminated_state_count=len(infeasible_states),
        legs=legs,
        world_states=world_outcomes,
    )
