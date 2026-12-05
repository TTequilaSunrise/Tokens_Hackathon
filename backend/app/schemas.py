"""Pydantic v2 data contracts shared across LogicArb backend and frontend."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


RelationType = Literal[
    "IMPLIES",                 # source => target
    "EQUIVALENT",              # source <=> target
    "MUTUALLY_EXCLUSIVE",      # NOT (source AND target)
    "COLLECTIVELY_EXHAUSTIVE", # source OR target
    "COMPLEMENTARY",           # source XOR target
]

AmbiguityLevel = Literal["CLEAR", "AMBIGUOUS", "INCOMPATIBLE"]


class OrderbookLevel(BaseModel):
    price: float = Field(..., ge=0.0, le=1.0)
    size: float = Field(..., ge=0.0)


class MarketInfo(BaseModel):
    id: str
    question: str
    yes_ask: float = Field(..., ge=0.0, le=1.0)
    no_ask: float = Field(..., ge=0.0, le=1.0)
    yes_liquidity: float = Field(..., ge=0.0)
    no_liquidity: float = Field(..., ge=0.0)
    yes_asks: List[OrderbookLevel] = Field(default_factory=list)
    no_asks: List[OrderbookLevel] = Field(default_factory=list)
    resolution_source: str = ""
    end_date: str = ""
    rules_text: str = ""  # Full untruncated resolution rules for Adversarial Verifier
    slug: str = ""
    neg_risk: bool = False
    fees_enabled: Optional[bool] = None
    fee_rate: float = Field(default=0.05, ge=0.0, le=0.20)
    fee_exponent: float = Field(default=1.0, ge=0.5, le=3.0)


class LogicEdge(BaseModel):
    source: str
    target: str
    relation: RelationType
    inferred_by: Literal["LLM_DISCOVERY", "Z3_TRANSITIVE", "MANUAL"] = "LLM_DISCOVERY"
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)
    reasoning: str = ""
    rejected: bool = False


class VerificationResult(BaseModel):
    passed: bool
    ambiguity: AmbiguityLevel = "CLEAR"
    resolution_rules_compatible: bool = True
    checked_dimensions: List[str] = Field(
        default_factory=lambda: [
            "Oracle Source",
            "Cutoff Timezone",
            "Threshold Definition",
            "Edge-case Cancellation",
        ]
    )
    counterexample: Optional[str] = None
    counterexample_state: Optional[Dict[str, bool]] = None
    verifier_notes: str = ""


class OrderLeg(BaseModel):
    market_id: str
    question: str = ""
    side: Literal["BUY_YES", "BUY_NO"]
    level_index: int = 0
    price: float
    effective_price: float
    shares: float
    cost: float
    liquidity_cap: float
    liquidity_capped: bool = False


class WorldStateOutcome(BaseModel):
    state: Dict[str, bool]
    feasible: bool
    payout: float
    net_profit: Optional[float] = None


class OptimizationResult(BaseModel):
    budget: float
    fee_rate: float  # Official Polymarket taker feeRate in fee = C * rate * p * (1 - p)
    guaranteed_min_profit: float  # Always >= 0 in LP (x=0 is always feasible)
    unverified_headline_profit: Optional[float] = None  # Profit BEFORE counterexample edge deletion
    fixed_unit_spread_profit: Optional[float] = None    # Can be negative (naive 1-unit spread)
    roi_pct: float
    capital_lock_days: Optional[int] = None
    annualized_roi_pct: Optional[float] = None
    total_cost: float
    feasible_state_count: int
    eliminated_state_count: int
    legs: List[OrderLeg] = Field(default_factory=list)
    world_states: List[WorldStateOutcome] = Field(default_factory=list)


class AuthorityDecision(BaseModel):
    risk_tier: Literal["LOW", "MEDIUM", "HIGH"]
    decision: Literal["AUTO_EXECUTE", "HUMAN_APPROVAL", "REJECTED", "NO_TRADE"]
    reason: str
    flags: List[str] = Field(default_factory=list)


class ProofCertificate(BaseModel):
    """Machine-verifiable decision justification attached to every agent action."""
    logical_constraints: List[str]
    verified_assumptions: List[str]
    feasible_world_states_count: int
    eliminated_world_states_count: int
    worst_case_profit: float
    execution_risks: List[str]
    authority_decision: str
    certificate_hash: str


class OpportunityCluster(BaseModel):
    cluster_id: str
    title: str
    source: Literal["live", "curated", "recorded"] = "live"
    fetched_at: str
    markets: List[MarketInfo]
    edges: List[LogicEdge]
    verification: VerificationResult
    optimization: OptimizationResult
    authority: AuthorityDecision
    proof_certificate: ProofCertificate


class PaperTradeRecord(BaseModel):
    trade_id: str
    timestamp: str
    cluster_id: str
    title: str
    source: Literal["live", "curated", "recorded", "sandbox"] = "curated"
    decision: str
    risk_tier: str
    guaranteed_min_profit: float
    total_cost: float
    legs: List[OrderLeg]
    reason: str
    approved_by: Literal["AGENT_AUTO", "HUMAN_APPROVE", "HUMAN_REJECT", "SYSTEM_BLOCK"] = "AGENT_AUTO"
    prev_hash: str = ""
    entry_hash: str = ""


class CalculatorRequest(BaseModel):
    market_a_question: str = "Fed cuts rates by at least 25bps in Dec?"
    market_b_question: str = "Fed cuts rates by at least 50bps in Dec?"
    market_a_yes_ask: float = Field(0.40, ge=0.01, le=0.99)
    market_a_no_ask: float = Field(0.62, ge=0.01, le=0.99)
    market_b_yes_ask: float = Field(0.56, ge=0.01, le=0.99)
    market_b_no_ask: float = Field(0.45, ge=0.01, le=0.99)
    market_a_liquidity: float = Field(500.0, ge=1.0)
    market_b_liquidity: float = Field(500.0, ge=1.0)
    relation: RelationType = "IMPLIES"
    source_is_b: bool = True  # B => A by default
    fee_rate: float = Field(0.05, ge=0.0, le=0.20)
    budget: float = Field(100.0, ge=1.0, le=100000.0)
    simulated_multi_leg_flag: bool = False  # Toggle to demo 3+ leg Leg-Risk escalation
    rules_a: str = ""
    rules_b: str = ""
    run_llm_verifier: bool = False
