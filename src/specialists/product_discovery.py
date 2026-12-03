"""Specialist 4: Inverse Z3 Equivalent Product Discovery over Real OEM Catalog."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import json
import time
import uuid
from pathlib import Path
from typing import Any

from src.engines.calibration import calibrate_confidence
from src.engines.z3_compiler import discover_equivalents
from src.ledger import ProjectLedger
from src.schemas import (
    AmberEnvelope,
    ProductDiscoveryReport,
    SpecConstraint,
    Telemetry,
    compute_audit_hash,
)

DEFAULT_CATALOG_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "data"
    / "oem_catalog"
    / "catalog_index.json"
)


def load_oem_catalog(
    catalog_path: str | Path | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    path = Path(catalog_path or DEFAULT_CATALOG_PATH)
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = list(data.get("entries", []))
    if category:
        cat_low = category.strip().lower()
        entries = [e for e in entries if str(e.get("category", "")).lower() == cat_low]
    return entries


def discover_equivalent_products(
    *,
    constraints: list[SpecConstraint],
    category: str | None = None,
    baseline_lead_weeks: float | None = None,
    catalog_path: str | Path | None = None,
    oem_catalog: list[dict[str, Any]] | None = None,
    ledger: ProjectLedger | None = None,
) -> AmberEnvelope[ProductDiscoveryReport]:
    """Specialist 4: Inverse Z3 ranking of real OEM catalog entries."""
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()

    entries = (
        list(oem_catalog)
        if oem_catalog is not None
        else load_oem_catalog(catalog_path=catalog_path, category=category)
    )
    ranked = discover_equivalents(constraints, entries)
    compliant = [c for c in ranked if c.all_hard_compliant]
    recommended = compliant[0] if compliant else (ranked[0] if ranked else None)
    savings = (
        round(float(baseline_lead_weeks) - recommended.p50_lead_weeks, 2)
        if baseline_lead_weeks is not None and recommended is not None
        else None
    )

    report = ProductDiscoveryReport(
        total_candidates=len(ranked),
        compliant_count=len(compliant),
        baseline_lead_weeks=baseline_lead_weeks,
        recommended_candidate=recommended,
        lead_time_savings_weeks=savings,
        candidates=ranked,
    )

    cal = calibrate_confidence(
        r_cite=1.0,
        r_fields=1.0 if compliant else 0.7,
        r_math=1.0,
        has_hard_z3_violation=(len(compliant) == 0),
        extra_reasons=(
            None
            if compliant
            else ["No indexed OEM catalog candidate satisfies 100% of hard Z3 constraints"]
        ),
    )

    run_id = str(uuid.uuid4())
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    envelope = AmberEnvelope(
        tool_name="discover_equivalent_products",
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
            model="z3-inverse-solver-5.4.1.0",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope)
    return envelope
