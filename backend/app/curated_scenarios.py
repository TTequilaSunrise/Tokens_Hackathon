"""Curated 3-Act showcase scenarios running through REAL Z3, per-level SciPy LP, and Risk Engine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List

from .logic_graph import build_logic_graph_and_states
from .optimizer import solve_arbitrage_lp
from .risk_engine import build_proof_certificate, evaluate_authority
from .schemas import (
    LogicEdge,
    MarketInfo,
    OpportunityCluster,
    OrderbookLevel,
    VerificationResult,
)


def build_curated_scenarios() -> List[OpportunityCluster]:
    """
    Returns 3 rigorously verified showcase scenarios:
      - Act I  (LOW / AUTO_EXECUTE): Cross-cluster transitive closure links Mar (m1) and Dec (m3)
        which LLM never directly compared, then per-level LP builds a 2-leg optimal spread (+14.94% ROI).
      - Act II (HIGH / REJECTED): Discovery falsely proposes Announcement (m1) => Closing (m2).
        Adversarial Verifier finds concrete counterexample (m1=True, m2=False), physically deletes
        the broken edge, and re-solves LP showing headline +$16.28 collapsing to $0.00!
      - Act III (MEDIUM / HUMAN_APPROVAL): Mutual exclusion arbitrage where thin multi-level CLOB
        depth caps order size at 45 shares -> escalated for human approval.
    """
    now = datetime.now(timezone.utc).isoformat()
    clusters: List[OpportunityCluster] = []

    # ------------------------------------------------------------------
    # Act I: Cross-Pair Transitive Closure + Multi-Level CLOB -> AUTO_EXECUTE (2 legs)
    # ------------------------------------------------------------------
    s1_markets = [
        MarketInfo(
            id="m1",
            question="Kraken completes IPO by March 31, 2027?",
            yes_ask=0.56,
            no_ask=0.45,
            yes_liquidity=500.0,
            no_liquidity=450.0,
            yes_asks=[OrderbookLevel(price=0.56, size=200.0), OrderbookLevel(price=0.58, size=300.0)],
            no_asks=[OrderbookLevel(price=0.45, size=200.0), OrderbookLevel(price=0.48, size=250.0)],
            resolution_source="SEC EDGAR Form S-1 & NYSE/Nasdaq official trading debut",
            end_date="2027-03-31T23:59:59Z",
            rules_text="Resolves YES if Kraken shares begin public trading on NYSE or Nasdaq on or before March 31, 2027 23:59 UTC, per official SEC Form S-1 and exchange listing notices.",
        ),
        MarketInfo(
            id="m2",
            question="Kraken completes IPO by June 30, 2027?",
            yes_ask=0.49,
            no_ask=0.53,
            yes_liquidity=500.0,
            no_liquidity=500.0,
            yes_asks=[OrderbookLevel(price=0.49, size=250.0), OrderbookLevel(price=0.51, size=250.0)],
            no_asks=[OrderbookLevel(price=0.53, size=250.0), OrderbookLevel(price=0.55, size=250.0)],
            resolution_source="SEC EDGAR Form S-1 & NYSE/Nasdaq official trading debut",
            end_date="2027-06-30T23:59:59Z",
            rules_text="Resolves YES if Kraken shares begin public trading on NYSE or Nasdaq on or before June 30, 2027 23:59 UTC, per official SEC Form S-1 and exchange listing notices.",
        ),
        MarketInfo(
            id="m3",
            question="Kraken completes IPO by December 31, 2027?",
            yes_ask=0.40,
            no_ask=0.62,
            yes_liquidity=600.0,
            no_liquidity=500.0,
            yes_asks=[OrderbookLevel(price=0.40, size=250.0), OrderbookLevel(price=0.43, size=350.0)],
            no_asks=[OrderbookLevel(price=0.62, size=250.0), OrderbookLevel(price=0.64, size=250.0)],
            resolution_source="SEC EDGAR Form S-1 & NYSE/Nasdaq official trading debut",
            end_date="2027-12-31T23:59:59Z",
            rules_text="Resolves YES if Kraken shares begin public trading on NYSE or Nasdaq on or before December 31, 2027 23:59 UTC, per official SEC Form S-1 and exchange listing notices.",
        ),
    ]
    # Discovery only compared adjacent pairs (m1,m2) and (m2,m3); Z3 connects never-compared (m1,m3)!
    s1_edges = [
        LogicEdge(
            source="m1",
            target="m2",
            relation="IMPLIES",
            inferred_by="LLM_DISCOVERY",
            confidence=0.99,
            reasoning="March 31, 2027 strictly precedes June 30, 2027 under identical SEC/exchange criteria.",
        ),
        LogicEdge(
            source="m2",
            target="m3",
            relation="IMPLIES",
            inferred_by="LLM_DISCOVERY",
            confidence=0.99,
            reasoning="June 30, 2027 strictly precedes December 31, 2027 under identical SEC/exchange criteria.",
        ),
    ]
    s1_ver = VerificationResult(
        passed=True,
        ambiguity="CLEAR",
        resolution_rules_compatible=True,
        counterexample=None,
        verifier_notes="All 3 contracts share identical SEC Form S-1 + NYSE/Nasdaq oracle and UTC cutoffs. Z3 links never-directly-compared pair (m1, m3) with lower spread.",
    )
    ok, aug_edges, feas, infeas = build_logic_graph_and_states(s1_markets, s1_edges)
    s1_opt = solve_arbitrage_lp(s1_markets, feas, infeas, budget=100.0, fee_rate_override=None)
    s1_auth = evaluate_authority(s1_ver, s1_opt, is_graph_consistent=ok)
    s1_cert = build_proof_certificate(aug_edges, s1_ver, s1_opt, s1_auth)
    clusters.append(
        OpportunityCluster(
            cluster_id="curated_temporal_transitive",
            title="[Demo 1] Cross-Pair Z3 Transitive Link & 2-Leg Auto-Execute",
            source="curated",
            fetched_at=now,
            markets=s1_markets,
            edges=aug_edges,
            verification=s1_ver,
            optimization=s1_opt,
            authority=s1_auth,
            proof_certificate=s1_cert,
        )
    )

    # ------------------------------------------------------------------
    # Act II: Discovery Mis-infers (Announcement => Closing), Red-Team Catches (A=True, B=False),
    #         DELETES broken edge, and LP re-solves from +$16.28 -> $0.00 (REJECTED)!
    # ------------------------------------------------------------------
    s2_markets = [
        MarketInfo(
            id="m1",
            question="MegaCorp announces FinAI acquisition by Dec 31, 2026?",
            yes_ask=0.58,
            no_ask=0.43,
            yes_liquidity=800.0,
            no_liquidity=800.0,
            yes_asks=[OrderbookLevel(price=0.58, size=800.0)],
            no_asks=[OrderbookLevel(price=0.43, size=800.0)],
            resolution_source="Official press release or SEC Form 8-K",
            end_date="2026-12-31T23:59:59Z",
            rules_text="Resolves YES if MegaCorp publicly announces a definitive agreement to acquire FinAI on or before Dec 31, 2026 23:59 UTC, regardless of whether regulatory closing occurs in 2026.",
        ),
        MarketInfo(
            id="m2",
            question="MegaCorp completes & closes FinAI acquisition by Dec 31, 2026?",
            yes_ask=0.41,
            no_ask=0.60,
            yes_liquidity=900.0,
            no_liquidity=900.0,
            yes_asks=[OrderbookLevel(price=0.41, size=900.0)],
            no_asks=[OrderbookLevel(price=0.60, size=900.0)],
            resolution_source="FTC/DOJ clearance & final closing SEC filing",
            end_date="2026-12-31T23:59:59Z",
            rules_text="Resolves YES ONLY if the acquisition receives FTC/DOJ antitrust clearance and legally closes on or before Dec 31, 2026 23:59 UTC. Announced but pending deals resolve NO.",
        ),
    ]
    # Discovery Agent makes the classic mistake: assuming Announcement (m1) => Closing (m2)!
    s2_false_edges = [
        LogicEdge(
            source="m1",
            target="m2",
            relation="IMPLIES",
            inferred_by="LLM_DISCOVERY",
            confidence=0.88,
            reasoning="False naive inference: announcing a definitive acquisition agreement implies deal completion by year-end.",
            rejected=False,
        )
    ]
    # 1) Compute headline profit UNDER the false unverified edge (shows what a naive bot would think!)
    _, _, false_feas, false_infeas = build_logic_graph_and_states(s2_markets, s2_false_edges)
    naive_opt = solve_arbitrage_lp(s2_markets, false_feas, false_infeas, budget=100.0, fee_rate_override=None)
    # Mark edge deleted after Adversarial Verifier finds counterexample
    s2_false_edges[0].rejected = True

    # 2) Adversarial Verifier finds counterexample (m1=True, m2=False) -> DELETE edge -> re-solve with 0 edges!
    s2_ver = VerificationResult(
        passed=False,
        ambiguity="INCOMPATIBLE",
        resolution_rules_compatible=False,
        counterexample=(
            "Counterexample (m1=TRUE, m2=FALSE): MegaCorp announces a definitive agreement in Dec 2026 (m1=TRUE), "
            "but FTC/DOJ antitrust review delays legal closing until March 2027 (m2=FALSE). "
            "The proposed edge m1 => m2 is FALSE and has been removed from the Z3 constraint set."
        ),
        counterexample_state={"m1": True, "m2": False},
        verifier_notes=(
            f"Red-Team Verifier deleted the invalid edge m1 => m2, restoring state (m1=True, m2=False). "
            f"Worst-case profit collapsed from unverified +${naive_opt.guaranteed_min_profit:.2f} to $0.00."
        ),
    )
    ok_clean, _, true_feas, true_infeas = build_logic_graph_and_states(s2_markets, [])
    s2_opt = solve_arbitrage_lp(
        s2_markets,
        true_feas,
        true_infeas,
        budget=100.0,
        fee_rate_override=None,
        unverified_headline_profit=naive_opt.guaranteed_min_profit,
    )
    s2_auth = evaluate_authority(s2_ver, s2_opt, is_graph_consistent=ok_clean)
    s2_cert = build_proof_certificate(s2_false_edges, s2_ver, s2_opt, s2_auth)
    clusters.append(
        OpportunityCluster(
            cluster_id="curated_adversarial_trap",
            title="[Demo 2] Self-Correction: Counterexample Deletes Broken Edge (m1 => m2)",
            source="curated",
            fetched_at=now,
            markets=s2_markets,
            edges=s2_false_edges,
            verification=s2_ver,
            optimization=s2_opt,
            authority=s2_auth,
            proof_certificate=s2_cert,
        )
    )

    # ------------------------------------------------------------------
    # Act III: Mutual Exclusion Arbitrage with Thin Multi-Level CLOB -> HUMAN_APPROVAL
    # ------------------------------------------------------------------
    s3_markets = [
        MarketInfo(
            id="m1",
            question="Candidate Alpha wins Senate Seat?",
            yes_ask=0.61,
            no_ask=0.41,
            yes_liquidity=500.0,
            no_liquidity=45.0,
            yes_asks=[OrderbookLevel(price=0.61, size=500.0)],
            no_asks=[
                OrderbookLevel(price=0.41, size=25.0),
                OrderbookLevel(price=0.44, size=20.0),
            ],
            resolution_source="Associated Press official race call",
            end_date="2027-01-15T23:59:59Z",
            rules_text="Resolves YES if the Associated Press officially calls the special election race for Candidate Alpha.",
        ),
        MarketInfo(
            id="m2",
            question="Candidate Beta wins Senate Seat?",
            yes_ask=0.56,
            no_ask=0.46,
            yes_liquidity=500.0,
            no_liquidity=400.0,
            yes_asks=[OrderbookLevel(price=0.56, size=500.0)],
            no_asks=[
                OrderbookLevel(price=0.46, size=150.0),
                OrderbookLevel(price=0.48, size=250.0),
            ],
            resolution_source="Associated Press official race call",
            end_date="2027-01-15T23:59:59Z",
            rules_text="Resolves YES if the Associated Press officially calls the special election race for Candidate Beta.",
        ),
    ]
    s3_edges = [
        LogicEdge(
            source="m1",
            target="m2",
            relation="MUTUALLY_EXCLUSIVE",
            inferred_by="LLM_DISCOVERY",
            confidence=0.99,
            reasoning="Only one candidate can win a single-seat election (NOT(m1 AND m2)).",
        )
    ]
    s3_ver = VerificationResult(
        passed=True,
        ambiguity="CLEAR",
        resolution_rules_compatible=True,
        counterexample=None,
        verifier_notes="Both contracts use identical Associated Press race-call oracle and single-seat election scope.",
    )
    ok, aug_edges, feas, infeas = build_logic_graph_and_states(s3_markets, s3_edges)
    s3_opt = solve_arbitrage_lp(s3_markets, feas, infeas, budget=100.0, fee_rate_override=None)
    s3_auth = evaluate_authority(s3_ver, s3_opt, is_graph_consistent=ok)
    s3_cert = build_proof_certificate(aug_edges, s3_ver, s3_opt, s3_auth)
    clusters.append(
        OpportunityCluster(
            cluster_id="curated_mutual_exclusion_thin_book",
            title="[Demo 3] Thin Multi-Level CLOB Depth -> Human Approval Escalation",
            source="curated",
            fetched_at=now,
            markets=s3_markets,
            edges=aug_edges,
            verification=s3_ver,
            optimization=s3_opt,
            authority=s3_auth,
            proof_certificate=s3_cert,
        )
    )

    return clusters
