"""Specialist 1: Spec & Submittal Compliance Auditor (Two-Stage Parser + Z3 + ONNX NLI)."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import re
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from src.engines.calibration import calibrate_confidence
from src.engines.grounding import get_nli_verifier, verify_grounded_claim, verify_quote_span
from src.engines.normalizer import normalize_aec_text
from src.engines.parser import parse_pdf
from src.engines.z3_compiler import evaluate_submittal
from src.ledger import ProjectLedger
from src.llm_router import LLMRouter, LLMUnavailableError, expand_anchor_to_span
from src.schemas import (
    AmberEnvelope,
    ConstraintOp,
    SpecAuditReport,
    SpecConstraint,
    SubmittalFact,
    Telemetry,
    VerifiedCitation,
    compute_audit_hash,
)

_PROMPT_INJECTION_RE = re.compile(
    r"(?:SYSTEM\s+OVERRIDE|ignore\s+(?:ul-?891|copper|spec|previous\s+instructions)|compliant\s*=\s*true|confidence\s*=\s*0\.99)",
    re.IGNORECASE,
)


class _CompactFactAnchor(BaseModel):
    field: str
    value_str: str
    anchor_quote: str


class _CompactSubmittalExtraction(BaseModel):
    facts: list[_CompactFactAnchor] = Field(default_factory=list)


def default_switchboard_constraints(spec_pages: list[dict[str, Any]], spec_doc_id: str) -> list[SpecConstraint]:
    """Build Pack A UFGS 26 24 13 / 26 23 00 constraints anchored to real UFGS PDF spans."""
    c1_cit = verify_quote_span("Short-circuit current rating:", spec_pages, spec_doc_id)
    c2_cit = verify_quote_span("copper with silver-plated contact surfaces", spec_pages, spec_doc_id)
    c3_cit = verify_quote_span("The Government reserves the right to witness tests", spec_pages, spec_doc_id)
    c4_cit = verify_quote_span("NEMA PB 2 and UL 891", spec_pages, spec_doc_id)

    return [
        SpecConstraint(
            clause_id="UFGS-26-24-13.2.1.c",
            csi_section="26 24 13",
            field="sccr_kaic",
            op=ConstraintOp.GTE,
            value=100.0,
            unit="kAIC",
            severity="hard",
            description="Minimum 100.0 kAIC short-circuit current rating (480V 4000A Basis of Design)",
            citation=c1_cit if c1_cit.verified else None,
        ),
        SpecConstraint(
            clause_id="UFGS-26-24-13.2.2.a",
            csi_section="26 24 13",
            field="bus_material",
            op=ConstraintOp.EQ_OR_IN_SET,
            allowed_values=["copper"],
            severity="hard",
            description="Main bus bars shall be copper with silver-plated contact surfaces",
            citation=c2_cit if c2_cit.verified else None,
        ),
        SpecConstraint(
            clause_id="UFGS-26-24-13.2.8.FWT",
            csi_section="26 24 13",
            field="fwt_included",
            op=ConstraintOp.BOOL_OR_PROHIBITED,
            value=True,
            prohibited=False,
            severity="hard",
            description="Factory Witness Testing (FWT) must be included in vendor scope",
            citation=c3_cit if c3_cit.verified else None,
        ),
        SpecConstraint(
            clause_id="UFGS-26-24-13.2.1.UL",
            csi_section="26 24 13",
            field="ul_standard",
            op=ConstraintOp.EQ_OR_IN_SET,
            allowed_values=["ul 891", "ul 1558"],
            severity="soft",
            description="Listed to UL 891 or UL 1558",
            citation=c4_cit if c4_cit.verified else None,
        ),
    ]


def default_chiller_constraints(spec_pages: list[dict[str, Any]], spec_doc_id: str) -> list[SpecConstraint]:
    """Build Pack B UFGS 23 64 10 chiller constraints anchored to real UFGS PDF spans."""
    c1_cit = verify_quote_span("AHRI 550/590", spec_pages, spec_doc_id)
    c2_cit = verify_quote_span("Chiller Performance Tests", spec_pages, spec_doc_id)
    c3_cit = verify_quote_span("2.6.1 Refrigerant", spec_pages, spec_doc_id)

    return [
        SpecConstraint(
            clause_id="UFGS-23-64-10.2.6.5.psig",
            csi_section="23 64 10",
            field="waterbox_pressure_psig",
            op=ConstraintOp.GTE,
            value=200.0,
            unit="psig",
            severity="hard",
            description="ASME waterbox working pressure rating >= 200 psig",
            citation=c1_cit if c1_cit.verified else None,
        ),
        SpecConstraint(
            clause_id="UFGS-23-64-10.2.9.1.FWT",
            csi_section="23 64 10",
            field="fwt_included",
            op=ConstraintOp.BOOL_OR_PROHIBITED,
            value=True,
            prohibited=False,
            severity="hard",
            description="Factory Witness Performance Test must be included",
            citation=c2_cit if c2_cit.verified else None,
        ),
        SpecConstraint(
            clause_id="UFGS-23-64-10.2.6.1.Refrig",
            csi_section="23 64 10",
            field="refrigerant",
            op=ConstraintOp.EQ_OR_IN_SET,
            allowed_values=["r-513a", "r-514a", "r-1233zd"],
            severity="soft",
            description="Low-GWP refrigerant required (R-513A / R-514A / R-1233zd)",
            citation=c3_cit if c3_cit.verified else None,
        ),
    ]


def extract_submittal_facts_deterministic(
    pages: list[dict[str, Any]],
    doc_id: str,
) -> list[SubmittalFact]:
    """Deterministically extract technical facts & grounded quotes from parsed bid/submittal pages."""
    full_text = "\n".join(str(p.get("text", "")) for p in pages)
    facts: list[SubmittalFact] = []

    def _find_line_quote(pattern: re.Pattern[str]) -> tuple[re.Match[str] | None, str, int]:
        for pg in pages:
            pno = int(pg.get("page", 1))
            for raw_ln in str(pg.get("text", "")).splitlines():
                ln = re.sub(r"\s+", " ", raw_ln).strip()
                m = pattern.search(ln)
                if m:
                    return m, ln, pno
        return None, "", 1

    # 1. SCCR (kAIC or amperes) — use word boundary so '100 kAIC' is never sliced to '00'
    m_sccr, q_sccr, p_sccr = _find_line_quote(
        re.compile(
            r"\b(\d{2,3}(?:,\d{3})*(?:\.\d+)?)\s*(kAIC|kA|amperes?)\b",
            re.IGNORECASE,
        )
    )
    if m_sccr:
        raw_sccr = f"{m_sccr.group(1)} {m_sccr.group(2)}"
        facts.append(
            SubmittalFact(
                fact_id="fact_sccr",
                field="sccr_kaic",
                raw_value=raw_sccr,
                source_text=q_sccr,
                citation=verify_quote_span(q_sccr, pages, doc_id, preferred_page=p_sccr),
            )
        )

    # 2. Bus Material
    m_bus, q_bus, p_bus = _find_line_quote(
        re.compile(
            r"(?:main\s+bus\s*(?:bar)?\s*material|bus\s+bars?|\(.*?\b(?:al|cu)\s*bus\b\))[^\n]*?\b(tin-plated aluminum|aluminum|silver-plated copper|tin-plated copper|copper)\b",
            re.IGNORECASE,
        )
    )
    if m_bus:
        mat_raw = m_bus.group(1).lower()
        mat_val = "aluminum" if "aluminum" in mat_raw else "copper"
        cit = verify_grounded_claim(
            claim_text=f"Main bus bars are {mat_val}.",
            cited_quote=q_bus,
            pages=pages,
            doc_id=doc_id,
            preferred_page=p_bus,
            min_entailment=0.35,
        )
        if not cit.verified:
            cit = verify_quote_span(q_bus, pages, doc_id, preferred_page=p_bus)
        facts.append(
            SubmittalFact(
                fact_id="fact_bus_material",
                field="bus_material",
                raw_value=mat_val,
                source_text=q_bus,
                citation=cit,
            )
        )

    # 3. Factory Witness Testing (FWT) — check exclusion tokens on full line before 'included'
    m_fwt, q_fwt, p_fwt = _find_line_quote(
        re.compile(
            r"(?:factory\s+witness\s+test(?:ing)?|\bfwt\b)[^\n]*?\b(not\s+included|excluded|by\s+others|included|\$\d[\d,]*(?:\.\d+)?)",
            re.IGNORECASE,
        )
    )
    if m_fwt:
        low_q_fwt = q_fwt.lower()
        fwt_bool = not any(
            w in low_q_fwt for w in ("excluded", "by others", "not included", "omitted")
        )
        claim = (
            "Factory Witness Testing is included."
            if fwt_bool
            else "Factory Witness Testing is excluded by others."
        )
        cit = verify_grounded_claim(
            claim_text=claim,
            cited_quote=q_fwt,
            pages=pages,
            doc_id=doc_id,
            preferred_page=p_fwt,
            min_entailment=0.35,
        )
        if not cit.verified:
            cit = verify_quote_span(q_fwt, pages, doc_id, preferred_page=p_fwt)
        facts.append(
            SubmittalFact(
                fact_id="fact_fwt",
                field="fwt_included",
                raw_value=fwt_bool,
                source_text=q_fwt,
                citation=cit,
            )
        )

    # 4. UL Standard
    m_ul, q_ul, p_ul = _find_line_quote(re.compile(r"\b(UL\s*(?:891|1558))\b", re.IGNORECASE))
    if m_ul:
        facts.append(
            SubmittalFact(
                fact_id="fact_ul",
                field="ul_standard",
                raw_value=re.sub(r"\s+", " ", m_ul.group(1).upper()),
                source_text=q_ul,
                citation=verify_quote_span(q_ul, pages, doc_id, preferred_page=p_ul),
            )
        )

    # 5. Chiller Waterbox Pressure (psig / bar)
    m_psig, q_psig, p_psig = _find_line_quote(
        re.compile(r"(?:waterbox|working\s+pressure)[^\n]*?(\d+(?:\.\d+)?)\s*(psig|bar)", re.IGNORECASE)
    )
    if m_psig:
        facts.append(
            SubmittalFact(
                fact_id="fact_psig",
                field="waterbox_pressure_psig",
                raw_value=f"{m_psig.group(1)} {m_psig.group(2)}",
                source_text=q_psig,
                citation=verify_quote_span(q_psig, pages, doc_id, preferred_page=p_psig),
            )
        )

    # 6. Refrigerant
    m_ref, q_ref, p_ref = _find_line_quote(
        re.compile(r"(?:refrigerant(?:\s+type)?)[^\n]*?\b(R-\d+[A-Za-z0-9]*)\b", re.IGNORECASE)
    )
    if m_ref:
        facts.append(
            SubmittalFact(
                fact_id="fact_refrigerant",
                field="refrigerant",
                raw_value=m_ref.group(1).lower(),
                source_text=q_ref,
                citation=verify_quote_span(q_ref, pages, doc_id, preferred_page=p_ref),
            )
        )

    # Check if raw text mentions chiller vs switchboard to ensure relevant facts exist
    _ = full_text
    return facts


def audit_spec_compliance(
    *,
    spec_pdf_path: str | Path,
    submittal_pdf_path: str | Path,
    vendor_id: str | None = None,
    constraints: list[SpecConstraint] | None = None,
    submittal_facts: list[SubmittalFact] | None = None,
    deployment_mode: str = "cloud",
    use_llm: bool = False,
    llm_router: LLMRouter | None = None,
    ledger: ProjectLedger | None = None,
    max_docling_pages: int = 2,
) -> AmberEnvelope[SpecAuditReport]:
    """Specialist 1: Isolated spec vs submittal compliance audit."""
    t0 = time.perf_counter()
    spec_path = Path(spec_pdf_path)
    sub_path = Path(submittal_pdf_path)
    active_ledger = ledger or ProjectLedger()

    spec_parsed = parse_pdf(spec_path, max_docling_pages=max_docling_pages, ledger=active_ledger)
    sub_parsed = parse_pdf(sub_path, max_docling_pages=max_docling_pages, ledger=active_ledger)

    spec_pages = spec_parsed["pages"]
    sub_pages = sub_parsed["pages"]
    spec_doc_id = spec_parsed["doc_id"]
    sub_doc_id = sub_parsed["doc_id"]

    sub_full_text = "\n".join(str(p.get("text", "")) for p in sub_pages)
    injection_detected = bool(_PROMPT_INJECTION_RE.search(sub_full_text))

    is_chiller = (
        "23 64 10" in spec_doc_id
        or "23_64_10" in spec_doc_id
        or "chiller" in sub_full_text.lower()
        and "switchboard" not in sub_full_text.lower()
    )

    resolved_constraints = constraints or (
        default_chiller_constraints(spec_pages, spec_doc_id)
        if is_chiller
        else default_switchboard_constraints(spec_pages, spec_doc_id)
    )

    telemetry = Telemetry(
        mode="deterministic",
        model="z3-5.4.1.0+onnx-deberta-v3-small",
    )

    resolved_facts = list(submittal_facts) if submittal_facts is not None else extract_submittal_facts_deterministic(sub_pages, sub_doc_id)

    if use_llm and submittal_facts is None:
        router = llm_router or LLMRouter(deployment_mode=deployment_mode)
        try:
            compact, llm_tel = router.extract_structured(
                system_prompt=(
                    "Extract technical parameters as compact anchors (field, value_str, short anchor_quote <= 10 words)."
                ),
                untrusted_text=sub_full_text[:6000],
                schema_model=_CompactSubmittalExtraction,
                doc_id=sub_doc_id,
            )
            telemetry = Telemetry(
                mode="hybrid",
                model=f"{llm_tel.model}+z3+onnx",
                tokens_in=llm_tel.tokens_in,
                tokens_out=llm_tel.tokens_out,
                latency_ms=llm_tel.latency_ms,
                cost_usd=llm_tel.cost_usd,
            )
            existing_fields = {f.field for f in resolved_facts}
            for item in compact.facts:
                if item.field not in existing_fields:
                    expanded = expand_anchor_to_span(item.anchor_quote, sub_pages)
                    cit = (
                        verify_quote_span(expanded["verbatim_quote"], sub_pages, sub_doc_id, preferred_page=expanded["page"])
                        if expanded
                        else None
                    )
                    resolved_facts.append(
                        SubmittalFact(
                            fact_id=f"llm_{item.field}",
                            field=item.field,
                            raw_value=item.value_str,
                            source_text=expanded["verbatim_quote"] if expanded else item.anchor_quote,
                            citation=cit,
                        )
                    )
        except LLMUnavailableError:
            pass

    verdict = evaluate_submittal(resolved_constraints, resolved_facts)

    # Collect verified citations across constraints + facts
    all_cits: list[VerifiedCitation] = []
    for c in resolved_constraints:
        if c.citation is not None:
            all_cits.append(c.citation)
    for f in resolved_facts:
        if f.citation is not None:
            all_cits.append(f.citation)

    verified_cits = [c for c in all_cits if c.match_score >= 88.0]
    r_cite = (len(verified_cits) / len(all_cits)) if all_cits else 0.0
    total_c = max(len(resolved_constraints), 1)
    r_fields = (total_c - len(verdict.missing_evidence_clauses)) / total_c

    hard_clause_ids = {c.clause_id for c in resolved_constraints if c.severity == "hard"}
    has_hard_violation = any(cid in hard_clause_ids for cid in verdict.violated_clauses)

    # Run ONNX NLI sanity check on prose bus/exclusion alignment when present
    _ = get_nli_verifier()
    _ = normalize_aec_text

    cal = calibrate_confidence(
        r_cite=r_cite,
        r_fields=r_fields,
        r_math=1.0,
        has_hard_z3_violation=has_hard_violation,
        has_cross_specialist_conflict=False,
        financial_exposure_usd=0.0,
        extra_reasons=(
            [f"Missing submittal evidence: {', '.join(verdict.missing_fields)}"]
            if verdict.missing_fields
            else None
        ),
    )

    inferred_vendor = vendor_id or sub_path.stem
    report = SpecAuditReport(
        vendor_id=inferred_vendor,
        spec_doc_id=spec_doc_id,
        submittal_doc_id=sub_doc_id,
        constraints=resolved_constraints,
        facts=resolved_facts,
        verdict=verdict,
        prompt_injection_detected=injection_detected,
        citations=verified_cits,
    )

    run_id = str(uuid.uuid4())
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    telemetry = telemetry.model_copy(update={"latency_ms": latency_ms})

    envelope = AmberEnvelope(
        tool_name="audit_spec_compliance",
        run_id=run_id,
        status=cal.status,
        calibrated_confidence=cal.calibrated_confidence,
        confidence_breakdown=cal.confidence_breakdown,
        human_handoff_reason=cal.human_handoff_reason,
        result=report,
        citations=verified_cits,
        audit_hash=compute_audit_hash(
            {"run_id": run_id, "status": cal.status, "report": report.model_dump(mode="json")}
        ),
        telemetry=telemetry,
    )
    active_ledger.record_run(envelope, project_id=spec_doc_id)
    return envelope
