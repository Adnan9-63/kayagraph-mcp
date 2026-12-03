"""Canonical Pydantic v2 schemas for KayaGraph MCP."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field, model_validator

T = TypeVar("T")


class PricingState(str, Enum):
    """Explicit pricing provenance state so blank/excluded cells never become $0.00."""

    EXPLICIT_PRICE = "EXPLICIT_PRICE"
    EXPLICIT_ZERO = "EXPLICIT_ZERO"
    EXCLUDED_BY_OTHERS = "EXCLUDED_BY_OTHERS"
    NOT_FOUND = "NOT_FOUND"


class BidLineItem(BaseModel):
    """Canonical bid table line item preserving 3-state pricing semantics."""

    line_id: str
    description: str
    csi_section: str | None = None
    quantity: float | None = None
    unit: str | None = None
    pricing_state: PricingState
    amount_usd: float | None = None
    raw_cell_text: str = ""
    notes: str | None = None
    citation: VerifiedCitation | None = None

    @model_validator(mode="after")
    def _validate_pricing_state(self) -> "BidLineItem":
        if self.pricing_state == PricingState.EXPLICIT_PRICE:
            if self.amount_usd is None or self.amount_usd <= 0:
                raise ValueError(
                    "EXPLICIT_PRICE requires a strictly positive amount_usd"
                )
        elif self.pricing_state == PricingState.EXPLICIT_ZERO:
            if self.amount_usd is None:
                self.amount_usd = 0.0
            elif self.amount_usd != 0.0:
                raise ValueError("EXPLICIT_ZERO requires amount_usd == 0.0")
        elif self.pricing_state in (
            PricingState.EXCLUDED_BY_OTHERS,
            PricingState.NOT_FOUND,
        ):
            if self.amount_usd is not None:
                raise ValueError(
                    f"{self.pricing_state.value} must have amount_usd=None, never $0.00"
                )
        return self


class VerifiedCitation(BaseModel):
    """Grounded citation linking a claim to an exact document span and NLI check."""

    doc_id: str
    page: int = Field(ge=1)
    bbox: list[float] | None = None
    verbatim_quote: str
    match_score: float = Field(ge=0.0, le=100.0)
    nli_label: Literal["entailment", "neutral", "contradiction"] | None = None
    nli_scores: dict[str, float] | None = None
    verified: bool = False


class Telemetry(BaseModel):
    """Per-run execution telemetry."""

    mode: Literal["deterministic", "hybrid", "llm"] = "deterministic"
    model: str = "deterministic-z3-onnx"
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0


class AmberEnvelope(BaseModel, Generic[T]):
    """Uniform confidence-calibrated envelope returned by all MCP tools."""

    schema_version: str = "1.0.0"
    tool_name: str
    run_id: str
    status: Literal["completed", "needs_human_review", "flagged_mismatch", "error"]
    calibrated_confidence: float = Field(ge=0.0, le=1.0)
    confidence_breakdown: dict[str, float] = Field(default_factory=dict)
    human_handoff_reason: str | None = None
    result: T
    citations: list[VerifiedCitation] = Field(default_factory=list)
    audit_hash: str
    telemetry: Telemetry = Field(default_factory=Telemetry)


class ConstraintOp(str, Enum):
    """Strict 5-operator Z3 Constraint IR."""

    GTE = "GTE"
    LTE = "LTE"
    RANGE = "RANGE"
    EQ_OR_IN_SET = "EQ_OR_IN_SET"
    BOOL_OR_PROHIBITED = "BOOL_OR_PROHIBITED"


class ConstraintCondition(BaseModel):
    """Antecedent condition for conditional IMPLIES constraints."""

    field: str
    op: ConstraintOp
    value: float | int | str | bool | None = None
    min_val: float | None = None
    max_val: float | None = None
    allowed_values: list[str | int | float | bool] = Field(default_factory=list)
    prohibited: bool = False


class SpecConstraint(BaseModel):
    """Deterministic constraint specification compiled into Z3."""

    clause_id: str
    csi_section: str | None = None
    field: str
    op: ConstraintOp
    value: float | int | str | bool | None = None
    min_val: float | None = None
    max_val: float | None = None
    allowed_values: list[str | int | float | bool] = Field(default_factory=list)
    prohibited: bool = False
    unit: str | None = None
    severity: Literal["hard", "soft"] = "hard"
    condition: ConstraintCondition | None = None
    description: str = ""
    citation: VerifiedCitation | None = None

    @model_validator(mode="after")
    def _validate_operator_fields(self) -> "SpecConstraint":
        if self.op in (ConstraintOp.GTE, ConstraintOp.LTE) and self.value is None:
            raise ValueError(f"{self.op.value} requires 'value'")
        if self.op == ConstraintOp.RANGE:
            if self.min_val is None or self.max_val is None:
                raise ValueError("RANGE requires both 'min_val' and 'max_val'")
            if self.min_val > self.max_val:
                raise ValueError("RANGE requires min_val <= max_val")
        if self.op == ConstraintOp.EQ_OR_IN_SET:
            if not self.allowed_values and self.value is None:
                raise ValueError("EQ_OR_IN_SET requires 'value' or 'allowed_values'")
        return self


class SubmittalFact(BaseModel):
    """Extracted and normalized vendor submittal or catalog fact."""

    fact_id: str = ""
    field: str
    raw_value: Any
    normalized_value: float | int | str | bool | None = None
    unit: str | None = None
    source_text: str = ""
    citation: VerifiedCitation | None = None


class ClauseCheckResult(BaseModel):
    """Result of checking a single spec constraint against submittal facts."""

    clause_id: str
    field: str
    severity: Literal["hard", "soft"] = "hard"
    status: Literal["COMPLIANT", "DEVIATION", "MISSING_EVIDENCE"]
    expected: str
    actual: str | None = None
    reason: str


class ComplianceVerdict(BaseModel):
    """Forward Z3 compliance audit surfacing 100% of violations and missing fields."""

    overall_status: Literal["COMPLIANT", "DEVIATION", "MISSING_EVIDENCE"]
    total_constraints: int
    satisfied_clauses: list[str] = Field(default_factory=list)
    violated_clauses: list[str] = Field(default_factory=list)
    missing_evidence_clauses: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    clause_results: list[ClauseCheckResult] = Field(default_factory=list)


class EquivalentCandidate(BaseModel):
    """Inverse Z3 ranked OEM catalog entry."""

    catalog_id: str
    manufacturer: str
    model_number: str
    hard_satisfied: int
    hard_total: int
    soft_satisfied: int
    soft_total: int
    p50_lead_weeks: float
    all_hard_compliant: bool
    matched_clauses: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    gap_details: list[ClauseCheckResult] = Field(default_factory=list)
    verdict: ComplianceVerdict
    rank: int = 1


class RiskForecast(BaseModel):
    """Schedule, supply-chain, or compliance risk forecast for a procurement package."""

    item_id: str
    p50_lead_weeks: float
    p90_lead_weeks: float
    schedule_slip_days: float = 0.0
    risk_level: Literal["low", "medium", "high", "critical"]
    drivers: list[str] = Field(default_factory=list)
    mitigations: list[str] = Field(default_factory=list)
    citations: list[VerifiedCitation] = Field(default_factory=list)


class VendorPrequalReport(BaseModel):
    """Vendor prequalification summary combining financial, technical, and safety checks."""

    vendor_name: str
    csi_division: str
    qualified: bool
    verdict: Literal["QUALIFIED", "CONDITIONAL", "DISQUALIFIED", "NO_MATCH_FOUND"] = (
        "QUALIFIED"
    )
    cik: str | None = None
    emr_rating: float | None = None
    bonding_capacity_usd: float | None = None
    technical_compliance_rate: float = Field(ge=0.0, le=1.0)
    disqualifiers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    data_sources: list[str] = Field(default_factory=list)
    registry_records: dict[str, Any] = Field(default_factory=dict)
    citations: list[VerifiedCitation] = Field(default_factory=list)


class GroundedRFIDraft(BaseModel):
    """Traceable RFI draft generated only from verified spec/submittal discrepancies."""

    rfi_id: str
    vendor_id: str | None = None
    subject: str
    csi_section: str
    question: str
    referenced_clauses: list[str] = Field(default_factory=list)
    recommended_action: str
    citations: list[VerifiedCitation] = Field(default_factory=list)
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class BidAdjustment(BaseModel):
    """Deterministic scope or escalation plug-in allowance applied during leveling."""

    category: str
    description: str
    amount_usd: float
    pricing_state: PricingState
    citation: VerifiedCitation | None = None


class LeveledBidSummary(BaseModel):
    """Deterministic leveled bid math summary for a single vendor quote."""

    vendor_id: str
    vendor_name: str
    bid_file: str
    oem_family: str = ""
    stated_total_usd: float
    computed_subtotal_usd: float
    subtotal_discrepancy_usd: float
    subtotal_valid: bool
    excluded_addbacks_usd: float
    tariff_escalation_detected: bool
    tariff_reserve_usd: float
    leveled_tco_usd: float
    lead_time_weeks: float | None = None
    headline_rank: int = 1
    leveled_rank: int = 1
    not_found_count: int = 0
    line_items: list[BidLineItem] = Field(default_factory=list)
    adjustments: list[BidAdjustment] = Field(default_factory=list)
    footnotes: list[str] = Field(default_factory=list)
    citations: list[VerifiedCitation] = Field(default_factory=list)


class BidLevelingReport(BaseModel):
    """Multi-vendor leveled bid comparison report."""

    bids: list[LeveledBidSummary] = Field(default_factory=list)
    lowest_headline_vendor: str
    lowest_leveled_vendor: str
    flip_detected: bool
    max_subtotal_discrepancy_usd: float = 0.0
    total_hidden_exposure_usd: float = 0.0
    summary: str = ""


class MonteCarloRiskDriver(BaseModel):
    """Sensitivity contribution of a procurement DAG activity."""

    node: str
    mean_weeks: float
    p80_weeks: float
    correlation: float
    variance_share: float


class DeliveryRiskReport(BaseModel):
    """10,000-trial PERT/Beta CPM delivery risk forecast."""

    vendor_id: str
    equipment_family: str
    order_date: str
    target_energization_date: str
    p50_arrival_date: str
    p80_arrival_date: str
    p95_arrival_date: str
    p50_total_weeks: float
    p80_total_weeks: float
    p95_total_weeks: float
    critical_path_float_days_p80: float
    prob_energization_slip: float = Field(ge=0.0, le=1.0)
    expected_cost_of_delay_usd: float = Field(ge=0.0)
    daily_delay_cost_usd: float = Field(ge=0.0)
    p_rr_used: float = Field(ge=0.0, le=1.0)
    simulation_ms: float
    risk_drivers: list[MonteCarloRiskDriver] = Field(default_factory=list)


class SpecAuditReport(BaseModel):
    """Specialist 1 output for a spec vs. submittal/bid compliance audit."""

    vendor_id: str
    spec_doc_id: str
    submittal_doc_id: str
    constraints: list[SpecConstraint] = Field(default_factory=list)
    facts: list[SubmittalFact] = Field(default_factory=list)
    verdict: ComplianceVerdict
    prompt_injection_detected: bool = False
    citations: list[VerifiedCitation] = Field(default_factory=list)


class ProductDiscoveryReport(BaseModel):
    """Specialist 4 output for Inverse Z3 equivalent discovery."""

    total_candidates: int
    compliant_count: int
    baseline_lead_weeks: float | None = None
    recommended_candidate: EquivalentCandidate | None = None
    lead_time_savings_weeks: float | None = None
    candidates: list[EquivalentCandidate] = Field(default_factory=list)


class CrossSpecialistConflict(BaseModel):
    """Deterministic conflict detected across isolated specialist outputs."""

    conflict_id: str
    severity: Literal["warning", "critical"]
    specialists_involved: list[str] = Field(default_factory=list)
    description: str
    financial_impact_usd: float = 0.0


class ProcoreP6RiskPatch(BaseModel):
    """Actionable Procore commitment & Primavera P6 schedule risk patch."""

    patch_id: str
    project_id: str
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    recommended_award_vendor: str | None = None
    procore_commitment_adjustments: list[dict[str, Any]] = Field(default_factory=list)
    p6_schedule_updates: list[dict[str, Any]] = Field(default_factory=list)
    total_exposure_usd: float = 0.0
    blocking_issues: list[str] = Field(default_factory=list)


class PackageAuditReport(BaseModel):
    """Closed-loop orchestrator package report combining all 5 specialists."""

    project_dir: str
    deployment_mode: Literal["cloud", "private"]
    spec_audits: list[SpecAuditReport] = Field(default_factory=list)
    bid_leveling: BidLevelingReport
    delivery_risks: list[DeliveryRiskReport] = Field(default_factory=list)
    vendor_prequals: list[VendorPrequalReport] = Field(default_factory=list)
    equivalent_products: ProductDiscoveryReport | None = None
    cross_specialist_conflicts: list[CrossSpecialistConflict] = Field(
        default_factory=list
    )
    rfi_drafts: list[GroundedRFIDraft] = Field(default_factory=list)
    procore_p6_patch: ProcoreP6RiskPatch
    outbox_id: str
    idempotency_key: str
    hitl_status: str = "AWAITING_HITL"


class HITLGateReceipt(BaseModel):
    """Idempotent approval/rejection receipt from action_outbox."""

    run_id: str
    outbox_id: str
    idempotency_key: str
    decision: Literal["APPROVED", "REJECTED"]
    previous_status: str
    current_status: str
    reviewer_id: str
    rationale: str
    duplicate_blocked: bool
    decided_at: str


def compute_audit_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hash over JSON-serializable payloads."""
    if isinstance(payload, BaseModel):
        serializable = payload.model_dump(mode="json")
    else:
        serializable = payload
    canonical = json.dumps(serializable, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
