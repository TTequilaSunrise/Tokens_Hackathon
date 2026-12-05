export type RelationType =
  | 'IMPLIES'
  | 'EQUIVALENT'
  | 'MUTUALLY_EXCLUSIVE'
  | 'COLLECTIVELY_EXHAUSTIVE'
  | 'COMPLEMENTARY';

export type AmbiguityLevel = 'CLEAR' | 'AMBIGUOUS' | 'INCOMPATIBLE';

export interface OrderbookLevel {
  price: number;
  size: number;
}

export interface MarketInfo {
  id: string;
  question: string;
  yes_ask: number;
  no_ask: number;
  yes_liquidity: number;
  no_liquidity: number;
  yes_asks: OrderbookLevel[];
  no_asks: OrderbookLevel[];
  resolution_source: string;
  end_date: string;
  rules_text: string;
  slug: string;
  neg_risk: boolean;
}

export interface LogicEdge {
  source: string;
  target: string;
  relation: RelationType;
  inferred_by: 'LLM_DISCOVERY' | 'Z3_TRANSITIVE' | 'MANUAL';
  confidence: number;
  reasoning: string;
  rejected: boolean;
}

export interface VerificationResult {
  passed: boolean;
  ambiguity: AmbiguityLevel;
  resolution_rules_compatible: boolean;
  checked_dimensions: string[];
  counterexample: string | null;
  counterexample_state: Record<string, boolean> | null;
  verifier_notes: string;
}

export interface OrderLeg {
  market_id: string;
  question: string;
  side: 'BUY_YES' | 'BUY_NO';
  level_index: number;
  price: number;
  effective_price: number;
  shares: number;
  cost: number;
  liquidity_cap: number;
  liquidity_capped: boolean;
}

export interface WorldStateOutcome {
  state: Record<string, boolean>;
  feasible: boolean;
  payout: number;
  net_profit: number | null;
}

export interface OptimizationResult {
  budget: number;
  fee_rate: number;
  guaranteed_min_profit: number;
  unverified_headline_profit: number | null;
  fixed_unit_spread_profit: number | null;
  roi_pct: number;
  capital_lock_days: number | null;
  annualized_roi_pct: number | null;
  total_cost: number;
  feasible_state_count: number;
  eliminated_state_count: number;
  legs: OrderLeg[];
  world_states: WorldStateOutcome[];
}

export interface AuthorityDecision {
  risk_tier: 'LOW' | 'MEDIUM' | 'HIGH';
  decision: 'AUTO_EXECUTE' | 'HUMAN_APPROVAL' | 'REJECTED' | 'NO_TRADE';
  reason: string;
  flags: string[];
}

export interface ProofCertificate {
  logical_constraints: string[];
  verified_assumptions: string[];
  feasible_world_states_count: number;
  eliminated_world_states_count: number;
  worst_case_profit: number;
  execution_risks: string[];
  authority_decision: string;
  certificate_hash: string;
}

export interface OpportunityCluster {
  cluster_id: string;
  title: string;
  source: 'live' | 'curated' | 'recorded';
  fetched_at: string;
  markets: MarketInfo[];
  edges: LogicEdge[];
  verification: VerificationResult;
  optimization: OptimizationResult;
  authority: AuthorityDecision;
  proof_certificate: ProofCertificate;
}

export interface StreamTick {
  stream_type: 'LIVE_CLOB_TICK' | 'REPLAY_SNAPSHOT' | 'REPLAY_FRAME' | 'HEARTBEAT';
  source?: 'recorded' | 'curated';
  snapshot_at: string;
  cluster_id?: string;
  title?: string;
  markets_count?: number;
  min_spread_cost?: number | null;
  t_star?: number;
  decision?: string;
  certificate_hash?: string;
  temporal_guardrail_blocked?: number;
  latency_ms?: {
    clob_fetch_ms?: number;
    z3_lp_gate_ms: number;
    data_to_submit_ms?: number;
  };
  error?: string;
}

export interface PaperTradeRecord {
  trade_id: string;
  timestamp: string;
  cluster_id: string;
  title: string;
  source: 'live' | 'curated' | 'recorded' | 'sandbox';
  decision: string;
  risk_tier: string;
  guaranteed_min_profit: number;
  total_cost: number;
  reason: string;
  approved_by: string;
  prev_hash: string;
  entry_hash: string;
}
