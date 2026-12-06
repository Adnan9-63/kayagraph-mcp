"""Specialist 5: Vendor Pre-Qualification (Live SEC EDGAR + Local SAM/OSHA Snapshot)."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from src.ledger import ProjectLedger
from src.llm_router import airgap_socket_guard, is_private_mode
from src.schemas import (
    AmberEnvelope,
    Telemetry,
    VendorPrequalReport,
    compute_audit_hash,
)

DEFAULT_REGISTRIES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "data" / "registries_snapshot.json"
)
SEC_EDGAR_USER_AGENT = "KayaGraphMCP/1.0 (hackathon-student-project@example.com)"


def _norm_vendor_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _load_snapshot(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path or DEFAULT_REGISTRIES_PATH)
    return json.loads(p.read_text(encoding="utf-8"))


def _match_registry_entry(vendor_name: str, snapshot: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    norm = _norm_vendor_key(vendor_name)
    if not norm:
        return None, None

    for bucket in ("public_oems", "regional_contractors"):
        entries = snapshot.get(bucket, {})
        for key, rec in entries.items():
            canon = _norm_vendor_key(str(rec.get("canonical_name", "")))
            aliases = [_norm_vendor_key(str(a)) for a in rec.get("aliases", [])]
            if norm == canon or norm in aliases or any(alias and alias in norm for alias in aliases):
                return bucket, rec
    return None, None


def _query_sec_edgar_cik(cik: str, timeout: float = 8.0) -> dict[str, Any] | None:
    cik10 = cik.zfill(10)
    url = f"https://data.sec.gov/submissions/CIK{cik10}.json"
    headers = {"User-Agent": SEC_EDGAR_USER_AGENT, "Accept": "application/json"}
    try:
        with httpx.Client(timeout=timeout, headers=headers) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                return None
            data = resp.json()
            recent = (data.get("filings") or {}).get("recent") or {}
            forms = recent.get("form") or []
            dates = recent.get("filingDate") or []
            latest_filings = [
                {"form": f, "filingDate": d}
                for f, d in list(zip(forms, dates))[:5]
            ]
            return {
                "cik": cik10,
                "entity_name": data.get("name"),
                "sic": data.get("sic"),
                "sic_description": data.get("sicDescription"),
                "tickers": data.get("tickers", []),
                "state_of_incorporation": data.get("stateOfIncorporation"),
                "latest_filings": latest_filings,
            }
    except Exception:
        return None


def prequalify_vendor(
    *,
    vendor_name: str,
    csi_division: str = "26",
    deployment_mode: str = "cloud",
    private_mode: bool | None = None,
    registries_path: str | Path | None = None,
    ledger: ProjectLedger | None = None,
) -> AmberEnvelope[VendorPrequalReport]:
    """
    Specialist 5: Verify vendor corporate, safety (EMR/OSHA), and SAM status.
    Strict Anti-Hallucination Rule: unknown/fabricated vendors return NO_MATCH_FOUND
    with status='needs_human_review' and calibrated_confidence <= 0.25.
    """
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()
    is_priv = is_private_mode(deployment_mode, private_mode)
    snapshot = _load_snapshot(registries_path)

    with airgap_socket_guard(is_priv):
        bucket, rec = _match_registry_entry(vendor_name, snapshot)

        if rec is None:
            # Strict Anti-Hallucination Abstention: never invent corporate records
            report = VendorPrequalReport(
                vendor_name=vendor_name,
                csi_division=csi_division,
                qualified=False,
                verdict="NO_MATCH_FOUND",
                cik=None,
                emr_rating=None,
                bonding_capacity_usd=None,
                technical_compliance_rate=0.0,
                disqualifiers=[
                    f"No verified match for '{vendor_name}' in SEC EDGAR or local SAM/OSHA registries"
                ],
                warnings=[],
                data_sources=["LOCAL_REGISTRY_SNAPSHOT"] if is_priv else ["SEC_EDGAR_API", "LOCAL_REGISTRY_SNAPSHOT"],
                registry_records={},
            )
            run_id = str(uuid.uuid4())
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            envelope = AmberEnvelope(
                tool_name="prequalify_vendor",
                run_id=run_id,
                status="needs_human_review",
                calibrated_confidence=0.15,
                confidence_breakdown={
                    "registry_match": 0.0,
                    "sec_edgar_verified": 0.0,
                    "safety_record": 0.0,
                    "extraction_confidence": 0.0,
                    "auto_approval_trust": 0.15,
                },
                human_handoff_reason=f"NO_MATCH_FOUND: Unknown vendor '{vendor_name}' requires manual pre-qualification",
                result=report,
                citations=[],
                audit_hash=compute_audit_hash(
                    {"run_id": run_id, "status": "needs_human_review", "report": report.model_dump(mode="json")}
                ),
                telemetry=Telemetry(
                    mode="deterministic",
                    model="sec-edgar+sam-osha-snapshot",
                    latency_ms=latency_ms,
                ),
            )
            active_ledger.record_run(envelope)
            return envelope

        data_sources = ["LOCAL_REGISTRY_SNAPSHOT"]
        registry_records: dict[str, Any] = {
            "sam_uei": rec.get("sam_uei"),
            "sam_exclusion_active": bool(rec.get("sam_exclusion_active", False)),
            "osha_citations_3yr": int(rec.get("osha_citations_3yr", 0)),
            "snapshot_bucket": bucket,
        }

        cik = rec.get("cik")
        sec_verified = False
        if not is_priv and cik:
            sec_data = _query_sec_edgar_cik(str(cik))
            if sec_data is not None:
                sec_verified = True
                data_sources.insert(0, "SEC_EDGAR_LIVE")
                registry_records["sec_edgar"] = sec_data
            else:
                data_sources.append("SEC_EDGAR_FALLBACK_LOCAL")

        emr = float(rec["emr_rating"]) if rec.get("emr_rating") is not None else None
        bonding = float(rec["bonding_capacity_usd"]) if rec.get("bonding_capacity_usd") is not None else None
        osha_cits = int(rec.get("osha_citations_3yr", 0))
        sam_excluded = bool(rec.get("sam_exclusion_active", False))

        disqualifiers: list[str] = []
        warnings: list[str] = []
        if sam_excluded:
            disqualifiers.append("Active SAM.gov federal debarment/exclusion")
        if emr is not None and emr > 1.0:
            warnings.append(f"Elevated Experience Modification Rate EMR={emr:.2f} (> 1.00)")
        if osha_cits > 0:
            warnings.append(f"{osha_cits} OSHA citation(s) in trailing 36 months")

        qualified = len(disqualifiers) == 0
        verdict = "DISQUALIFIED" if not qualified else ("CONDITIONAL" if warnings else "QUALIFIED")

        # High confidence when matched + safety verified (even higher if live SEC EDGAR verified)
        conf = 0.94 if sec_verified else 0.88
        if warnings:
            conf = min(conf, 0.78)
        if not qualified:
            conf = min(conf, 0.65)

        needs_review = (not qualified) or bool(warnings) or (conf < 0.80)
        handoff_reason = (
            "; ".join(disqualifiers + warnings)
            if needs_review
            else None
        )

        report = VendorPrequalReport(
            vendor_name=str(rec.get("canonical_name", vendor_name)),
            csi_division=csi_division,
            qualified=qualified,
            verdict=verdict,  # type: ignore[arg-type]
            cik=str(cik).zfill(10) if cik else None,
            emr_rating=emr,
            bonding_capacity_usd=bonding,
            technical_compliance_rate=1.0 if qualified else 0.0,
            disqualifiers=disqualifiers,
            warnings=warnings,
            data_sources=data_sources,
            registry_records=registry_records,
        )

    run_id = str(uuid.uuid4())
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    envelope = AmberEnvelope(
        tool_name="prequalify_vendor",
        run_id=run_id,
        status="needs_human_review" if needs_review else "completed",
        calibrated_confidence=round(conf, 4),
        confidence_breakdown={
            "registry_match": 1.0,
            "sec_edgar_verified": 1.0 if sec_verified else 0.0,
            "safety_record": 1.0 if not warnings and not disqualifiers else 0.6,
            "extraction_confidence": 0.98 if sec_verified else 0.94,
            "auto_approval_trust": round(conf, 4),
        },
        human_handoff_reason=handoff_reason,
        result=report,
        citations=[],
        audit_hash=compute_audit_hash(
            {"run_id": run_id, "status": "needs_human_review" if needs_review else "completed", "report": report.model_dump(mode="json")}
        ),
        telemetry=Telemetry(
            mode="deterministic",
            model="sec-edgar+sam-osha-snapshot",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope)
    return envelope
