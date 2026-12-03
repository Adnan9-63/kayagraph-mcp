"""Specialist 3: Delivery & Critical-Path Schedule Risk Forecaster (10,000-trial PERT/Beta)."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import time
import uuid

from src.engines.calibration import calibrate_confidence
from src.engines.monte_carlo import run_procurement_monte_carlo
from src.ledger import ProjectLedger
from src.schemas import (
    AmberEnvelope,
    DeliveryRiskReport,
    Telemetry,
    compute_audit_hash,
)


def forecast_delivery_risk(
    *,
    vendor_id: str,
    equipment_family: str,
    target_energization_date: str,
    order_date: str = "2026-12-03",
    quoted_lead_weeks: float | None = None,
    submittal_compliant: bool = True,
    include_fwt: bool = True,
    daily_delay_cost_usd: float = 500_000.0,
    n_trials: int = 10_000,
    ledger: ProjectLedger | None = None,
) -> AmberEnvelope[DeliveryRiskReport]:
    """Specialist 3: Isolated 10,000-trial PERT/Beta CPM Monte Carlo delivery risk forecast."""
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()

    # Non-compliant submittals suffer higher Revise-and-Resubmit loop risk
    p_rr = 0.15 if submittal_compliant else 0.85

    report = run_procurement_monte_carlo(
        vendor_id=vendor_id,
        equipment_family=equipment_family,
        target_energization_date=target_energization_date,
        order_date=order_date,
        quoted_lead_weeks=quoted_lead_weeks,
        p_rr=p_rr,
        include_fwt=include_fwt,
        daily_delay_cost_usd=daily_delay_cost_usd,
        n_trials=n_trials,
    )

    extra_reasons: list[str] = []
    if report.critical_path_float_days_p80 < 0:
        extra_reasons.append(
            f"P80 arrival ({report.p80_arrival_date}) slips past target energization ({target_energization_date}) by {-report.critical_path_float_days_p80:.1f} days"
        )
    if not submittal_compliant:
        extra_reasons.append(
            f"Non-compliant submittal increases Revise-and-Resubmit probability (p_rr={p_rr:.2f})"
        )

    cal = calibrate_confidence(
        r_cite=1.0,
        r_fields=1.0,
        r_math=1.0,
        has_hard_z3_violation=not submittal_compliant,
        has_cross_specialist_conflict=False,
        financial_exposure_usd=report.expected_cost_of_delay_usd,
        extra_reasons=extra_reasons or None,
    )

    run_id = str(uuid.uuid4())
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    envelope = AmberEnvelope(
        tool_name="forecast_delivery_risk",
        run_id=run_id,
        status=cal.status,
        calibrated_confidence=cal.calibrated_confidence,
        confidence_breakdown=cal.confidence_breakdown,
        human_handoff_reason=cal.human_handoff_reason,
        result=report,
        citations=[],
        audit_hash=compute_audit_hash(
            {"run_id": run_id, "status": cal.status, "report": report.model_dump(mode="json")}
        ),
        telemetry=Telemetry(
            mode="deterministic",
            model="numpy-pert-beta-10k-cpm",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope)
    return envelope
