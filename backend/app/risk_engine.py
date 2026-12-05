"""Graduated Authority Risk Engine, ProofCertificate builder, and SHA-256 verifiable Audit Ledger."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from .schemas import (
    AuthorityDecision,
    LogicEdge,
    OptimizationResult,
    OpportunityCluster,
    PaperTradeRecord,
    ProofCertificate,
    VerificationResult,
)

AUDIT_LOG_PATH = Path(__file__).resolve().parents[1] / "audit_log.jsonl"
PROFIT_EPSILON = 1e-4


def evaluate_authority(
    verification: VerificationResult,
    optimization: OptimizationResult,
    is_graph_consistent: bool = True,
    min_auto_profit_usd: float = 1.0,
    simulated_multi_leg_flag: bool = False,
) -> AuthorityDecision:
    """
    Deterministic 3-tier Graduated Authority Gate:
      - HIGH / REJECTED: Z3 UNSAT contradiction or Adversarial Verifier found INCOMPATIBLE rules.
      - LOW / NO_TRADE: Verified rules, but LP optimum t* = 0 (t* < epsilon; market is arbitrage-free).
      - MEDIUM / HUMAN_APPROVAL: t* > 0, but AMBIGUOUS rules, >=3 distinct market legs (Leg Risk),
        liquidity-capped depth, or profit below auto floor.
      - LOW / AUTO_EXECUTE: CLEAR rules, t* >= min_auto_profit_usd, <=2 distinct market legs, ample depth.
    """
    flags: List[str] = []

    if not is_graph_consistent:
        flags.append("Z3_LOGIC_CONTRADICTION")
        return AuthorityDecision(
            risk_tier="HIGH",
            decision="REJECTED",
            reason="Z3 solver detected contradictory logical constraints (UNSAT) in the event graph.",
            flags=flags,
        )

    if verification.ambiguity == "INCOMPATIBLE" or not verification.resolution_rules_compatible:
        flags.append("RESOLUTION_RULE_INCOMPATIBLE")
        detail = verification.counterexample or "Adversarial Verifier found incompatible resolution rules."
        return AuthorityDecision(
            risk_tier="HIGH",
            decision="REJECTED",
            reason=f"Blocked by Adversarial Verifier (broken edge removed & LP re-solved to t*=$0.00): {detail}",
            flags=flags,
        )

    if optimization.guaranteed_min_profit < PROFIT_EPSILON or not optimization.legs:
        flags.append("ARBITRAGE_FREE_T_STAR_ZERO")
        return AuthorityDecision(
            risk_tier="LOW",
            decision="NO_TRADE",
            reason="Market is logically consistent after CLOB ask prices and fees (LP optimum t* = $0.00).",
            flags=flags,
        )

    distinct_market_legs = len({(leg.market_id, leg.side) for leg in optimization.legs})
    any_capped = any(leg.liquidity_capped for leg in optimization.legs)

    if verification.ambiguity == "AMBIGUOUS":
        flags.append("RESOLUTION_RULE_AMBIGUOUS")
    if distinct_market_legs >= 3 or simulated_multi_leg_flag:
        leg_cnt = max(distinct_market_legs, 3) if simulated_multi_leg_flag else distinct_market_legs
        flags.append(f"MULTI_LEG_RISK ({leg_cnt} legs)")
    if any_capped:
        flags.append("CLOB_LIQUIDITY_CAPPED")
    if optimization.guaranteed_min_profit < min_auto_profit_usd:
        flags.append("BELOW_AUTO_PROFIT_FLOOR")

    if flags:
        return AuthorityDecision(
            risk_tier="MEDIUM",
            decision="HUMAN_APPROVAL",
            reason=(
                f"Verified worst-case profit +${optimization.guaranteed_min_profit:.2f} "
                f"({optimization.roi_pct:.2f}% ROI), escalated for human approval due to: {', '.join(flags)}."
            ),
            flags=flags,
        )

    return AuthorityDecision(
        risk_tier="LOW",
        decision="AUTO_EXECUTE",
        reason=(
            f"Proof-Carrying Trade verified under CLEAR rules: guaranteed worst-case profit "
            f"+${optimization.guaranteed_min_profit:.2f} ({optimization.roi_pct:.2f}% ROI) across all "
            f"{optimization.feasible_state_count} feasible world states ({distinct_market_legs} legs, sufficient CLOB depth)."
        ),
        flags=["PROOF_CARRYING_AUTO_EXECUTE"],
    )


def build_proof_certificate(
    edges: List[LogicEdge],
    verification: VerificationResult,
    optimization: OptimizationResult,
    authority: AuthorityDecision,
) -> ProofCertificate:
    """Constructs the machine-verifiable ProofCertificate attached to every agent decision."""
    constraints = [
        f"{e.source} {e.relation} {e.target} [{e.inferred_by}{', REJECTED' if e.rejected else ''}]"
        for e in edges
    ]
    assumptions = [
        f"Rule Ambiguity Status: {verification.ambiguity}",
        f"Checked Dimensions: {', '.join(verification.checked_dimensions)}",
        f"Polymarket Taker Fee Formula: rate={optimization.fee_rate:.2f} × p(1-p)",
        "Worst-case guarantee is conditional on verified resolution rules & simultaneous leg fills.",
    ]
    if optimization.capital_lock_days:
        ann_str = (
            f" (est. {optimization.annualized_roi_pct:.1f}% annualized ROI)"
            if optimization.annualized_roi_pct is not None
            else ""
        )
        assumptions.append(f"Capital Lock Horizon: ~{optimization.capital_lock_days} days{ann_str}")

    payload_for_hash = {
        "constraints": constraints,
        "ambiguity": verification.ambiguity,
        "feasible_states": optimization.feasible_state_count,
        "worst_case_profit": optimization.guaranteed_min_profit,
        "decision": authority.decision,
    }
    cert_hash = hashlib.sha256(
        json.dumps(payload_for_hash, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]

    return ProofCertificate(
        logical_constraints=constraints,
        verified_assumptions=assumptions,
        feasible_world_states_count=optimization.feasible_state_count,
        eliminated_world_states_count=optimization.eliminated_state_count,
        worst_case_profit=optimization.guaranteed_min_profit,
        execution_risks=authority.flags,
        authority_decision=authority.decision,
        certificate_hash=f"sha256:{cert_hash}",
    )


class PaperTradingLedger:
    """In-memory + JSONL SHA-256 hash-chained verifiable audit ledger."""

    def __init__(self, log_path: Path = AUDIT_LOG_PATH) -> None:
        self._log_path = log_path
        self._records: List[PaperTradeRecord] = []
        self._last_hash: str = "GENESIS"

    def record_cluster_action(
        self,
        cluster: OpportunityCluster,
        approved_by: str = "AGENT_AUTO",
        override_decision: str | None = None,
    ) -> PaperTradeRecord:
        if override_decision:
            decision = override_decision
        else:
            decision = cluster.authority.decision

        if decision == "REJECTED" and approved_by == "AGENT_AUTO":
            actor = "SYSTEM_BLOCK"
        else:
            actor = approved_by

        trade_id = f"LA-{uuid.uuid4().hex[:8].upper()}"
        ts = datetime.now(timezone.utc).isoformat()
        prev_hash = self._last_hash

        hash_input = json.dumps(
            {
                "prev_hash": prev_hash,
                "trade_id": trade_id,
                "timestamp": ts,
                "cluster_id": cluster.cluster_id,
                "decision": decision,
                "profit": cluster.optimization.guaranteed_min_profit,
                "cert_hash": cluster.proof_certificate.certificate_hash,
            },
            sort_keys=True,
        ).encode("utf-8")
        entry_hash = hashlib.sha256(hash_input).hexdigest()[:16]
        self._last_hash = entry_hash

        rec = PaperTradeRecord(
            trade_id=trade_id,
            timestamp=ts,
            cluster_id=cluster.cluster_id,
            title=cluster.title,
            source="sandbox" if cluster.cluster_id == "interactive_sandbox" else cluster.source,
            decision=decision,
            risk_tier=cluster.authority.risk_tier,
            guaranteed_min_profit=cluster.optimization.guaranteed_min_profit,
            total_cost=cluster.optimization.total_cost,
            legs=cluster.optimization.legs,
            reason=cluster.authority.reason,
            approved_by=actor,  # type: ignore[arg-type]
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self._records.insert(0, rec)
        try:
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(rec.model_dump_json() + "\n")
        except Exception:
            pass
        return rec

    def list_records(self, limit: int = 50, source: str | None = None) -> List[PaperTradeRecord]:
        items = self._records if not source else [r for r in self._records if r.source == source]
        return items[:limit]
