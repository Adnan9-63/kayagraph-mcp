export type PricingState =
  | "EXPLICIT_PRICE"
  | "EXPLICIT_ZERO"
  | "EXCLUDED_BY_OTHERS"
  | "NOT_FOUND";

export interface VerifiedCitation {
  doc_id: string;
  page: number;
  bbox: number[] | null;
  verbatim_quote: string;
  match_score: number;
  nli_label: "entailment" | "neutral" | "contradiction" | null;
  nli_scores: Record<string, number> | null;
  verified: boolean;
}

export interface Telemetry {
  mode: "deterministic" | "hybrid" | "llm";
  model: string;
  tokens_in: number;
  tokens_out: number;
  latency_ms: number;
  cost_usd: number;
}

export interface BidLineItem {
  line_id: string;
  description: string;
  pricing_state: PricingState;
  amount_usd: number | null;
  raw_cell_text: string;
  citation: VerifiedCitation | null;
}

export interface BidAdjustment {
  category: string;
  description: string;
  amount_usd: number;
  pricing_state: PricingState;
  citation: VerifiedCitation | null;
}

export interface LeveledBidSummary {
  vendor_id: string;
  vendor_name: string;
  bid_file: string;
  oem_family: string;
  stated_total_usd: number;
  computed_subtotal_usd: number;
  subtotal_discrepancy_usd: number;
  subtotal_valid: boolean;
  excluded_addbacks_usd: number;
  tariff_escalation_detected: boolean;
  tariff_reserve_usd: number;
  leveled_tco_usd: number;
  lead_time_weeks: number | null;
  headline_rank: number;
  leveled_rank: number;
  not_found_count: number;
  line_items: BidLineItem[];
  adjustments: BidAdjustment[];
  footnotes: string[];
  citations: VerifiedCitation[];
}

export interface BidLevelingReport {
  bids: LeveledBidSummary[];
  lowest_headline_vendor: string;
  lowest_leveled_vendor: string;
  flip_detected: boolean;
  max_subtotal_discrepancy_usd: number;
  total_hidden_exposure_usd: number;
  summary: string;
}

export interface ClauseCheckResult {
  clause_id: string;
  field: string;
  severity: "hard" | "soft";
  status: "COMPLIANT" | "DEVIATION" | "MISSING_EVIDENCE";
  expected: string;
  actual: string | null;
  reason: string;
}

export interface SpecAuditReport {
  vendor_id: string;
  spec_doc_id: string;
  submittal_doc_id: string;
  constraints: Array<{
    clause_id: string;
    csi_section: string | null;
    field: string;
    op: string;
    description: string;
    severity: "hard" | "soft";
    citation: VerifiedCitation | null;
  }>;
  facts: Array<{
    fact_id: string;
    field: string;
    raw_value: unknown;
    normalized_value: unknown;
    unit: string | null;
    source_text: string;
    citation: VerifiedCitation | null;
  }>;
  verdict: {
    overall_status: "COMPLIANT" | "DEVIATION" | "MISSING_EVIDENCE";
    total_constraints: number;
    satisfied_clauses: string[];
    violated_clauses: string[];
    missing_evidence_clauses: string[];
    missing_fields: string[];
    clause_results: ClauseCheckResult[];
  };
  prompt_injection_detected: boolean;
  citations: VerifiedCitation[];
}

export interface EquivalentCandidate {
  catalog_id: string;
  manufacturer: string;
  model_number: string;
  hard_satisfied: number;
  hard_total: number;
  soft_satisfied: number;
  soft_total: number;
  p50_lead_weeks: number;
  all_hard_compliant: boolean;
  matched_clauses: string[];
  gaps: string[];
  gap_details: ClauseCheckResult[];
  rank: number;
}

export interface ProductDiscoveryReport {
  total_candidates: number;
  compliant_count: number;
  baseline_lead_weeks: number | null;
  recommended_candidate: EquivalentCandidate | null;
  lead_time_savings_weeks: number | null;
  candidates: EquivalentCandidate[];
}

export interface DeliveryRiskReport {
  vendor_id: string;
  equipment_family: string;
  order_date: string;
  target_energization_date: string;
  p50_arrival_date: string;
  p80_arrival_date: string;
  p95_arrival_date: string;
  p50_total_weeks: number;
  p80_total_weeks: number;
  p95_total_weeks: number;
  critical_path_float_days_p80: number;
  prob_energization_slip: number;
  expected_cost_of_delay_usd: number;
  daily_delay_cost_usd: number;
  p_rr_used: number;
  simulation_ms: number;
  risk_drivers: Array<{
    node: string;
    mean_weeks: number;
    p80_weeks: number;
    correlation: number;
    variance_share: number;
  }>;
}

export interface VendorPrequalReport {
  vendor_name: string;
  csi_division: string;
  qualified: boolean;
  verdict: "QUALIFIED" | "CONDITIONAL" | "DISQUALIFIED" | "NO_MATCH_FOUND";
  cik: string | null;
  emr_rating: number | null;
  bonding_capacity_usd: number | null;
  technical_compliance_rate: number;
  disqualifiers: string[];
  warnings: string[];
  data_sources: string[];
}

export interface GroundedRFIDraft {
  rfi_id: string;
  vendor_id: string | null;
  subject: string;
  csi_section: string;
  question: string;
  referenced_clauses: string[];
  recommended_action: string;
  citations: VerifiedCitation[];
  generated_at: string;
}

export interface ProcoreP6RiskPatch {
  patch_id: string;
  project_id: string;
  generated_at: string;
  recommended_award_vendor: string | null;
  procore_commitment_adjustments: Array<Record<string, unknown>>;
  p6_schedule_updates: Array<Record<string, unknown>>;
  total_exposure_usd: number;
  blocking_issues: string[];
}

export interface PackageAuditReport {
  project_dir: string;
  deployment_mode: "cloud" | "private";
  spec_audits: SpecAuditReport[];
  bid_leveling: BidLevelingReport;
  delivery_risks: DeliveryRiskReport[];
  vendor_prequals: VendorPrequalReport[];
  equivalent_products: ProductDiscoveryReport | null;
  cross_specialist_conflicts: Array<{
    conflict_id: string;
    severity: "warning" | "critical";
    specialists_involved: string[];
    description: string;
    financial_impact_usd: number;
  }>;
  rfi_drafts: GroundedRFIDraft[];
  procore_p6_patch: ProcoreP6RiskPatch;
  outbox_id: string;
  idempotency_key: string;
  hitl_status: string;
}

export interface AuditRunResponse {
  schema_version: string;
  tool_name: string;
  run_id: string;
  status: "completed" | "needs_human_review" | "flagged_mismatch" | "error";
  calibrated_confidence: number;
  confidence_breakdown: Record<string, number>;
  human_handoff_reason: string | null;
  result: PackageAuditReport;
  citations: VerifiedCitation[];
  audit_hash: string;
  telemetry: Telemetry;
  pack_id?: string;
  doc_hashes?: Record<string, string>;
}

export interface HITLGateReceipt {
  run_id: string;
  outbox_id: string;
  idempotency_key: string;
  decision: "APPROVED" | "REJECTED";
  previous_status: string;
  current_status: string;
  reviewer_id: string;
  rationale: string;
  duplicate_blocked: boolean;
  decided_at: string;
}

export interface PackInfo {
  pack_id: string;
  title: string;
  csi_section: string;
  description: string;
  default_target_energization_date: string;
  default_daily_delay_cost_usd: number;
  held_out: boolean;
  ready: boolean;
}

export interface LedgerRunSummary {
  run_id: string;
  tool_name: string;
  project_id: string | null;
  status: string;
  calibrated_confidence: number;
  audit_hash: string;
  created_at: string;
}

export interface RunsHistoryResponse {
  ledger_backend: string;
  audit_chain_valid: boolean;
  audit_chain_entries: number;
  runs: LedgerRunSummary[];
}
