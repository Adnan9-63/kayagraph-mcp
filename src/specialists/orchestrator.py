"""Closed-loop orchestrator coordinating all 5 isolated specialists, RFI/Procore outputs & HITL."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import time
import uuid
from pathlib import Path
from typing import Any, Literal

from src.engines.calibration import calibrate_confidence
from src.ledger import ProjectLedger
from src.schemas import (
    AmberEnvelope,
    CrossSpecialistConflict,
    DeliveryRiskReport,
    GroundedRFIDraft,
    HITLGateReceipt,
    PackageAuditReport,
    ProcoreP6RiskPatch,
    ProductDiscoveryReport,
    SpecAuditReport,
    Telemetry,
    VendorPrequalReport,
    VerifiedCitation,
    compute_audit_hash,
)
from src.specialists.bid_leveler import level_procurement_bids
from src.specialists.delivery_risk import forecast_delivery_risk
from src.specialists.product_discovery import discover_equivalent_products
from src.specialists.spec_auditor import audit_spec_compliance
from src.specialists.vendor_prequal import prequalify_vendor


def _discover_project_files(
    project_dir: Path,
    spec_pdf_path: str | Path | None = None,
    bid_pdf_paths: list[str | Path] | None = None,
) -> tuple[Path, list[Path]]:
    if spec_pdf_path is not None:
        spec_path = Path(spec_pdf_path)
    else:
        top_pdfs = sorted(project_dir.glob("*.pdf"))
        if not top_pdfs:
            raise FileNotFoundError(f"No spec PDF found in {project_dir}")
        preferred = [p for p in top_pdfs if "26_24_13" in p.name or "23_64_10" in p.name]
        spec_path = preferred[0] if preferred else top_pdfs[0]

    if bid_pdf_paths is not None:
        bids = [Path(p) for p in bid_pdf_paths]
    else:
        bids_dir = project_dir / "bids"
        bids = sorted(bids_dir.glob("*.pdf"))
    if not bids:
        raise FileNotFoundError(f"No bid PDFs found in {project_dir / 'bids'}")
    return spec_path, bids


def _build_rfi_drafts(
    spec_audits: list[SpecAuditReport],
    bid_summaries_by_vendor: dict[str, Any],
) -> list[GroundedRFIDraft]:
    drafts: list[GroundedRFIDraft] = []
    for idx, audit in enumerate(spec_audits, start=1):
        bid = bid_summaries_by_vendor.get(audit.vendor_id)
        has_math_err = bid is not None and not bid.subtotal_valid
        has_exclusions = bid is not None and bid.excluded_addbacks_usd > 0
        if (
            audit.verdict.overall_status == "COMPLIANT"
            and not has_math_err
            and not has_exclusions
        ):
            continue

        violated = list(audit.verdict.violated_clauses)
        missing = list(audit.verdict.missing_evidence_clauses)
        clauses = violated + missing

        issues: list[str] = []
        for cr in audit.verdict.clause_results:
            if cr.status != "COMPLIANT":
                issues.append(f"[{cr.clause_id}] {cr.field}: expected {cr.expected}, got {cr.actual}")
        if has_math_err and bid is not None:
            issues.append(
                f"Stated bid total (${bid.stated_total_usd:,.2f}) differs from sum of itemized lines (${bid.computed_subtotal_usd:,.2f}) by ${bid.subtotal_discrepancy_usd:,.2f}"
            )
        if has_exclusions and bid is not None:
            adj_names = ", ".join(f"{a.category} (+${a.amount_usd:,.0f})" for a in bid.adjustments)
            issues.append(f"Excluded/escalation scope items identified: {adj_names}")

        csi = (
            audit.constraints[0].csi_section
            if audit.constraints and audit.constraints[0].csi_section
            else "26 24 13"
        )
        cits = [c for c in audit.citations if c.match_score >= 88.0]
        if bid is not None:
            cits.extend(c for c in bid.citations if c.match_score >= 88.0)

        drafts.append(
            GroundedRFIDraft(
                rfi_id=f"RFI-{audit.vendor_id.upper()}-{idx:02d}",
                vendor_id=audit.vendor_id,
                subject=f"Technical & Commercial Clarification Required — {audit.vendor_id}",
                csi_section=csi,
                question="; ".join(issues),
                referenced_clauses=clauses or ["COMMERCIAL-SUBTOTAL"],
                recommended_action=(
                    "Confirm compliance with all violated CSI clauses, reconcile itemized subtotal arithmetic, "
                    "and submit firm-fixed pricing including freight, rigging, FWT, and startup."
                ),
                citations=cits,
            )
        )
    return drafts


def run_full_package_audit(
    *,
    project_dir: str | Path,
    target_energization_date: str,
    daily_delay_cost_usd: float = 500_000.0,
    deployment_mode: str = "cloud",
    order_date: str = "2026-12-03",
    spec_pdf_path: str | Path | None = None,
    bid_pdf_paths: list[str | Path] | None = None,
    use_llm: bool = False,
    ledger: ProjectLedger | None = None,
    max_docling_pages: int = 2,
) -> AmberEnvelope[PackageAuditReport]:
    """
    Closed-loop orchestrator executing all 5 vertical specialists in strict isolation,
    detecting cross-specialist conflicts, triggering Inverse Z3 discovery, and staging
    grounded RFI + Procore/P6 risk patch into action_outbox (status=AWAITING_HITL).
    """
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()
    proj_path = Path(project_dir)
    spec_path, bid_paths = _discover_project_files(
        proj_path, spec_pdf_path=spec_pdf_path, bid_pdf_paths=bid_pdf_paths
    )
    resolved_mode: Literal["cloud", "private"] = (
        "private" if deployment_mode.strip().lower() == "private" else "cloud"
    )

    # 1. Specialist 1 (Spec Auditor) — STRICTLY ISOLATED per bid PDF
    spec_envelopes = [
        audit_spec_compliance(
            spec_pdf_path=spec_path,
            submittal_pdf_path=bp,
            vendor_id=bp.stem,
            deployment_mode=resolved_mode,
            use_llm=use_llm,
            ledger=active_ledger,
            max_docling_pages=max_docling_pages,
        )
        for bp in bid_paths
    ]
    spec_audits = [env.result for env in spec_envelopes]
    spec_by_vendor = {sa.vendor_id: sa for sa in spec_audits}

    # 2. Specialist 2 (Bid Leveler) — STRICTLY ISOLATED (no Spec Auditor state passed)
    spec_csi = " ".join(c.csi_section or "" for sa in spec_audits for c in sa.constraints)
    spec_fields = {c.field for sa in spec_audits for c in sa.constraints}
    spec_name_low = spec_path.name.lower()
    proj_low = str(proj_path).lower()
    is_chiller_pkg = (
        "23 64 10" in spec_csi
        or "23_64_10" in spec_name_low
        or "waterbox_pressure_psig" in spec_fields
        or "chiller" in proj_low
    )
    is_generator_pkg = (
        "26 32 13" in spec_csi
        or "26_32_13" in spec_name_low
        or "standby_kw" in spec_fields
        or "nfpa_110_compliant" in spec_fields
        or "generator" in spec_name_low
        or "generator" in proj_low
    )
    is_switchboard_pkg = (
        not is_chiller_pkg
        and not is_generator_pkg
        and (
            "26 24 13" in spec_csi
            or "26 23 00" in spec_csi
            or "26_24_13" in spec_name_low
            or "sccr_kaic" in spec_fields
            or "switchboard" in proj_low
        )
    )
    bid_env = level_procurement_bids(
        bid_pdf_paths=bid_paths,
        level_to_copper_bus=is_switchboard_pkg,
        ledger=active_ledger,
        max_docling_pages=max_docling_pages,
    )
    bid_leveling = bid_env.result
    bid_by_vendor = {b.vendor_id: b for b in bid_leveling.bids}

    # 3. Specialist 3 (Delivery Risk) — STRICTLY ISOLATED per vendor
    risk_envelopes = []
    default_equip = (
        "Diesel Generator"
        if is_generator_pkg
        else ("Chiller" if is_chiller_pkg else "Switchboard")
    )
    for bid in bid_leveling.bids:
        sa = spec_by_vendor[bid.vendor_id]
        compliant_bool = sa.verdict.overall_status == "COMPLIANT"
        fwt_ok = not any(
            cr.field == "fwt_included" and cr.status != "COMPLIANT"
            for cr in sa.verdict.clause_results
        )
        risk_envelopes.append(
            forecast_delivery_risk(
                vendor_id=bid.vendor_id,
                equipment_family=bid.oem_family or default_equip,
                target_energization_date=target_energization_date,
                order_date=order_date,
                quoted_lead_weeks=bid.lead_time_weeks,
                submittal_compliant=compliant_bool,
                include_fwt=fwt_ok,
                daily_delay_cost_usd=daily_delay_cost_usd,
                ledger=active_ledger,
            )
        )
    delivery_risks: list[DeliveryRiskReport] = [e.result for e in risk_envelopes]
    risk_by_vendor = {r.vendor_id: r for r in delivery_risks}

    # 4. Specialist 5 (Vendor Pre-Qual) — STRICTLY ISOLATED per bidder
    csi_div = "23" if is_chiller_pkg else "26"
    prequal_envelopes = [
        prequalify_vendor(
            vendor_name=bid.vendor_name,
            csi_division=csi_div,
            deployment_mode=resolved_mode,
            ledger=active_ledger,
        )
        for bid in bid_leveling.bids
    ]
    vendor_prequals: list[VendorPrequalReport] = [e.result for e in prequal_envelopes]

    # 5. Cross-Specialist Conflict Detection (Orchestrator level)
    conflicts: list[CrossSpecialistConflict] = []
    lowest_hl = bid_leveling.lowest_headline_vendor
    lowest_hl_spec = spec_by_vendor[lowest_hl]
    lowest_hl_bid = bid_by_vendor[lowest_hl]

    if (
        lowest_hl_spec.verdict.overall_status != "COMPLIANT"
        or bid_leveling.flip_detected
        or not lowest_hl_bid.subtotal_valid
        or lowest_hl_bid.excluded_addbacks_usd > 0
    ):
        conflicts.append(
            CrossSpecialistConflict(
                conflict_id="CONFLICT-TROJAN-HORSE-LOW-BID",
                severity="critical",
                specialists_involved=["spec_auditor", "bid_leveler"],
                description=(
                    f"Lowest headline vendor '{lowest_hl}' (${lowest_hl_bid.stated_total_usd:,.2f}) "
                    f"has spec status={lowest_hl_spec.verdict.overall_status} "
                    f"(violated={lowest_hl_spec.verdict.violated_clauses}), subtotal discrepancy "
                    f"${lowest_hl_bid.subtotal_discrepancy_usd:,.2f}, and leveled TCO "
                    f"${lowest_hl_bid.leveled_tco_usd:,.2f} (leveled rank #{lowest_hl_bid.leveled_rank})."
                ),
                financial_impact_usd=round(
                    lowest_hl_bid.excluded_addbacks_usd
                    + lowest_hl_bid.tariff_reserve_usd
                    + lowest_hl_bid.subtotal_discrepancy_usd,
                    2,
                ),
            )
        )

    late_compliant_weeks: float | None = None
    for sa in spec_audits:
        dr = risk_by_vendor[sa.vendor_id]
        if sa.verdict.overall_status == "COMPLIANT" and (
            dr.critical_path_float_days_p80 < 0 or dr.prob_energization_slip > 0.20
        ):
            late_compliant_weeks = max(
                late_compliant_weeks or 0.0,
                bid_by_vendor[sa.vendor_id].lead_time_weeks or dr.p50_total_weeks,
            )
            conflicts.append(
                CrossSpecialistConflict(
                    conflict_id=f"CONFLICT-COMPLIANT-SCHEDULE-SLIP-{sa.vendor_id}",
                    severity="critical",
                    specialists_involved=["spec_auditor", "delivery_risk"],
                    description=(
                        f"Spec-compliant vendor '{sa.vendor_id}' breaches target energization "
                        f"{target_energization_date} (P80 arrival {dr.p80_arrival_date}, "
                        f"float {dr.critical_path_float_days_p80:.1f} days, ECoD ${dr.expected_cost_of_delay_usd:,.2f})."
                    ),
                    financial_impact_usd=dr.expected_cost_of_delay_usd,
                )
            )

    for pq in vendor_prequals:
        if pq.verdict != "QUALIFIED":
            conflicts.append(
                CrossSpecialistConflict(
                    conflict_id=f"CONFLICT-VENDOR-PREQUAL-{pq.vendor_name[:20]}",
                    severity="warning" if pq.verdict == "CONDITIONAL" else "critical",
                    specialists_involved=["vendor_prequal"],
                    description=(
                        f"Vendor prequalification flagged {pq.verdict} for '{pq.vendor_name}': "
                        f"{'; '.join(pq.disqualifiers + pq.warnings)}"
                    ),
                    financial_impact_usd=0.0,
                )
            )

    # 6. Auto-trigger Specialist 4 (Inverse Z3 Product Discovery) on failure or schedule slip
    equiv_report: ProductDiscoveryReport | None = None
    need_discovery = (
        lowest_hl_spec.verdict.overall_status != "COMPLIANT"
        or late_compliant_weeks is not None
    )
    if need_discovery and spec_audits:
        category = (
            "chiller"
            if is_chiller_pkg
            else ("generator" if is_generator_pkg else ("switchboard" if is_switchboard_pkg else None))
        )
        baseline_w = late_compliant_weeks or (
            max((b.lead_time_weeks or 0.0) for b in bid_leveling.bids) or None
        )
        equiv_env = discover_equivalent_products(
            constraints=spec_audits[0].constraints,
            category=category,
            baseline_lead_weeks=baseline_w,
            ledger=active_ledger,
        )
        equiv_report = equiv_env.result

    # 7. Grounded RFIs + Procore/P6 Risk Patch
    rfi_drafts = _build_rfi_drafts(spec_audits, bid_by_vendor)

    # Select best combined compliant + lowest (leveled TCO + ECoD) vendor
    compliant_vendors = [
        sa.vendor_id for sa in spec_audits if sa.verdict.overall_status == "COMPLIANT"
    ]
    if compliant_vendors:
        recommended_vendor = min(
            compliant_vendors,
            key=lambda vid: (
                bid_by_vendor[vid].leveled_tco_usd
                + risk_by_vendor[vid].expected_cost_of_delay_usd
            ),
        )
    else:
        recommended_vendor = None

    total_exposure = round(
        bid_leveling.total_hidden_exposure_usd
        + bid_leveling.max_subtotal_discrepancy_usd
        + sum(r.expected_cost_of_delay_usd for r in delivery_risks),
        2,
    )

    run_id = str(uuid.uuid4())
    procore_patch = ProcoreP6RiskPatch(
        patch_id=f"PATCH-{run_id[:8].upper()}",
        project_id=proj_path.name,
        recommended_award_vendor=recommended_vendor,
        procore_commitment_adjustments=[
            {
                "vendor_id": b.vendor_id,
                "stated_total_usd": b.stated_total_usd,
                "computed_subtotal_usd": b.computed_subtotal_usd,
                "subtotal_discrepancy_usd": b.subtotal_discrepancy_usd,
                "excluded_addbacks_usd": b.excluded_addbacks_usd,
                "tariff_reserve_usd": b.tariff_reserve_usd,
                "leveled_tco_usd": b.leveled_tco_usd,
                "leveled_rank": b.leveled_rank,
            }
            for b in bid_leveling.bids
        ],
        p6_schedule_updates=[
            {
                "vendor_id": dr.vendor_id,
                "p50_arrival_date": dr.p50_arrival_date,
                "p80_arrival_date": dr.p80_arrival_date,
                "p95_arrival_date": dr.p95_arrival_date,
                "critical_path_float_days_p80": dr.critical_path_float_days_p80,
                "prob_energization_slip": dr.prob_energization_slip,
                "expected_cost_of_delay_usd": dr.expected_cost_of_delay_usd,
            }
            for dr in delivery_risks
        ],
        total_exposure_usd=total_exposure,
        blocking_issues=[c.description for c in conflicts],
    )

    # 8. Composite Calibration & Idempotent Outbox Staging (AWAITING_HITL)
    all_cits: list[VerifiedCitation] = []
    for sa in spec_audits:
        all_cits.extend(sa.citations)
    all_cits.extend(bid_env.citations)

    avg_r_cite = sum(e.confidence_breakdown.get("R_cite", 1.0) for e in spec_envelopes) / len(spec_envelopes)
    avg_r_fields = sum(e.confidence_breakdown.get("R_fields", 1.0) for e in spec_envelopes) / len(spec_envelopes)
    r_math = bid_env.confidence_breakdown.get("R_math", 1.0)
    any_hard_unsat = any(
        e.confidence_breakdown.get("I_unsat", 0.0) > 0.0 for e in spec_envelopes
    )

    cal = calibrate_confidence(
        r_cite=avg_r_cite,
        r_fields=avg_r_fields,
        r_math=r_math,
        has_hard_z3_violation=any_hard_unsat,
        has_cross_specialist_conflict=bool(conflicts),
        financial_exposure_usd=total_exposure,
        extra_reasons=[c.description for c in conflicts] or None,
    )

    outbox_payload = {
        "project_dir": str(proj_path),
        "target_energization_date": target_energization_date,
        "recommended_award_vendor": recommended_vendor,
        "rfi_ids": [r.rfi_id for r in rfi_drafts],
        "patch_id": procore_patch.patch_id,
        "total_exposure_usd": total_exposure,
    }
    scope_key = f"{proj_path.name}::{target_energization_date}::{spec_path.name}::{','.join(b.name for b in bid_paths)}"
    outbox_id, idempotency_key, _ = active_ledger.enqueue_action(
        action_type="PACKAGE_AUDIT_RFI_AND_PROCORE_PATCH",
        target_system="procore_p6",
        payload=outbox_payload,
        run_id=None,
        scope_key=scope_key,
        initial_status="AWAITING_HITL",
    )

    report = PackageAuditReport(
        project_dir=str(proj_path),
        deployment_mode=resolved_mode,
        spec_audits=spec_audits,
        bid_leveling=bid_leveling,
        delivery_risks=delivery_risks,
        vendor_prequals=vendor_prequals,
        equivalent_products=equiv_report,
        cross_specialist_conflicts=conflicts,
        rfi_drafts=rfi_drafts,
        procore_p6_patch=procore_patch,
        outbox_id=outbox_id,
        idempotency_key=idempotency_key,
        hitl_status="AWAITING_HITL",
    )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    envelope = AmberEnvelope(
        tool_name="run_full_package_audit",
        run_id=run_id,
        status=cal.status,
        calibrated_confidence=cal.calibrated_confidence,
        confidence_breakdown=cal.confidence_breakdown,
        human_handoff_reason=cal.human_handoff_reason,
        result=report,
        citations=all_cits,
        audit_hash=compute_audit_hash(
            {"run_id": run_id, "status": cal.status, "report": report.model_dump(mode="json")}
        ),
        telemetry=Telemetry(
            mode="hybrid" if use_llm else "deterministic",
            model="kayagraph-orchestrator-v2",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope, project_id=proj_path.name)
    return envelope


def approve_or_reject_hitl_gate(
    *,
    run_id: str,
    idempotency_key: str,
    decision: Literal["APPROVED", "REJECTED"],
    reviewer_id: str,
    rationale: str,
    ledger: ProjectLedger | None = None,
) -> AmberEnvelope[HITLGateReceipt]:
    """Atomically commit or reject a staged outbox action; block duplicate replays."""
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()

    raw_receipt = active_ledger.transition_outbox_action(
        idempotency_key=idempotency_key,
        decision=decision,
        reviewer_id=reviewer_id,
        rationale=rationale,
        run_id=run_id,
    )
    receipt = HITLGateReceipt(**raw_receipt)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    gate_run_id = str(uuid.uuid4())
    envelope = AmberEnvelope(
        tool_name="approve_or_reject_hitl_gate",
        run_id=gate_run_id,
        status="completed",
        calibrated_confidence=1.0,
        confidence_breakdown={"idempotency_verified": 1.0, "duplicate_blocked": 1.0 if receipt.duplicate_blocked else 0.0},
        human_handoff_reason=None,
        result=receipt,
        citations=[],
        audit_hash=compute_audit_hash(
            {"run_id": gate_run_id, "receipt": receipt.model_dump(mode="json")}
        ),
        telemetry=Telemetry(
            mode="deterministic",
            model="idempotent-outbox-ledger",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope)
    return envelope
