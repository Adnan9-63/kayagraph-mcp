"""Deterministic composite confidence calibration & HITL gating policy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

EXPOSURE_REVIEW_THRESHOLD_USD = 50_000.0
CONFIDENCE_REVIEW_THRESHOLD = 0.80


@dataclass(frozen=True)
class CalibrationOutcome:
    calibrated_confidence: float
    extraction_confidence: float
    auto_approval_trust: float
    confidence_breakdown: dict[str, float]
    status: Literal["completed", "needs_human_review"]
    human_handoff_reason: str | None


def clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, val))


def calibrate_confidence(
    *,
    r_cite: float,
    r_fields: float,
    r_math: float,
    has_hard_z3_violation: bool = False,
    has_cross_specialist_conflict: bool = False,
    financial_exposure_usd: float = 0.0,
    extra_reasons: list[str] | None = None,
) -> CalibrationOutcome:
    """
    Separate two distinct calibration quantities:
      1) extraction_confidence = clamp(0.55 * R_cite + 0.45 * R_fields, 0.0, 1.0)
         (calibrates citation grounding + schema completeness against extraction accuracy).
      2) auto_approval_trust (calibrated_confidence) =
         clamp(0.45 * R_cite + 0.35 * R_fields + 0.20 * R_math - 0.35 * I_unsat - 0.25 * I_conflict, 0.0, 1.0)
         (intentionally penalizes Z3 violations, conflicts, and vendor subtotal errors to gate HITL).
    Triggers status = "needs_human_review" whenever C < 0.80 OR any hard Z3 violation exists
    OR cross-specialist conflict exists OR exposure exceeds $50,000.
    """
    rc = clamp(float(r_cite))
    rf = clamp(float(r_fields))
    rm = clamp(float(r_math))
    i_unsat = 1.0 if has_hard_z3_violation else 0.0
    i_conflict = 1.0 if has_cross_specialist_conflict else 0.0

    ext_c = round(clamp(0.55 * rc + 0.45 * rf, 0.0, 1.0), 4)
    raw_c = 0.45 * rc + 0.35 * rf + 0.20 * rm - 0.35 * i_unsat - 0.25 * i_conflict
    c = round(clamp(raw_c, 0.0, 1.0), 4)

    reasons: list[str] = []
    if c < CONFIDENCE_REVIEW_THRESHOLD:
        reasons.append(f"Calibrated confidence {c:.2f} < {CONFIDENCE_REVIEW_THRESHOLD:.2f}")
    if has_hard_z3_violation:
        reasons.append("Hard Z3 compliance violation(s) detected")
    if has_cross_specialist_conflict:
        reasons.append("Cross-specialist conflict detected")
    if financial_exposure_usd > EXPOSURE_REVIEW_THRESHOLD_USD:
        reasons.append(
            f"Financial/schedule exposure ${financial_exposure_usd:,.2f} exceeds ${EXPOSURE_REVIEW_THRESHOLD_USD:,.2f} threshold"
        )
    if extra_reasons:
        reasons.extend(r for r in extra_reasons if r)

    needs_review = bool(reasons)
    return CalibrationOutcome(
        calibrated_confidence=c,
        extraction_confidence=ext_c,
        auto_approval_trust=c,
        confidence_breakdown={
            "R_cite": round(rc, 4),
            "R_fields": round(rf, 4),
            "R_math": round(rm, 4),
            "I_unsat": i_unsat,
            "I_conflict": i_conflict,
            "extraction_confidence": ext_c,
            "auto_approval_trust": c,
            "exposure_usd": round(float(financial_exposure_usd), 2),
        },
        status="needs_human_review" if needs_review else "completed",
        human_handoff_reason="; ".join(reasons) if needs_review else None,
    )
