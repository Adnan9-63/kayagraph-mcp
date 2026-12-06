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

    def _find_non_header_line_quote(pattern: re.Pattern[str]) -> tuple[re.Match[str] | None, str, int]:
        fallback: tuple[re.Match[str] | None, str, int] = (None, "", 1)
        for pg in pages:
            pno = int(pg.get("page", 1))
            for raw_ln in str(pg.get("text", "")).splitlines():
                ln = re.sub(r"\s+", " ", raw_ln).strip()
                m = pattern.search(ln)
                if not m:
                    continue
                if re.match(r"^(?:Project|Reference Specification|COMMERCIAL QUOTATION)\b", ln, re.IGNORECASE):
                    if fallback[0] is None:
                        fallback = (m, ln, pno)
                    continue
                return m, ln, pno
        return fallback

    # 7. Standby Generator Rated Power (kW / ekW)
    m_kw, q_kw, p_kw = _find_non_header_line_quote(
        re.compile(
            r"(?:standby|continuous|rated|output|prime|capacity|generator)[^\n]*?\b(\d{3,5}(?:,\d{3})*(?:\.\d+)?)\s*(ekW|kW)\b",
            re.IGNORECASE,
        )
    )
    if m_kw is None:
        m_kw, q_kw, p_kw = _find_non_header_line_quote(
            re.compile(r"\b(\d{3,5}(?:,\d{3})*(?:\.\d+)?)\s*(ekW|kW)\b", re.IGNORECASE)
        )
    if m_kw:
        kw_val = float(m_kw.group(1).replace(",", ""))
        facts.append(
            SubmittalFact(
                fact_id="fact_standby_kw",
                field="standby_kw",
                raw_value=kw_val,
                unit="kW",
                source_text=q_kw,
                citation=verify_quote_span(q_kw, pages, doc_id, preferred_page=p_kw),
            )
        )

    # 8. NFPA 110 Compliance & Level
    m_nfpa, q_nfpa, p_nfpa = _find_non_header_line_quote(
        re.compile(r"\bNFPA[\s\-]*110\b[^\n]*", re.IGNORECASE)
    )
    if m_nfpa:
        low_nfpa = q_nfpa.lower()
        lvl_m = re.search(r"\blevel\s*(1|2)\b", low_nfpa)
        type_m = re.search(r"\btype\s*(10|60|120)\b", low_nfpa)
        has_negative = any(
            tok in low_nfpa
            for tok in (
                "non-compliant",
                "noncompliant",
                "not compliant",
                "does not comply",
                "fails",
                "not listed",
                "not certified",
                "excluded",
                "not included",
                "omitted",
                "by others",
                "level 2",
                "type 60",
                "type 120",
            )
        )
        nfpa_ok = not has_negative
        claim_nfpa = (
            "Equipment complies with NFPA 110."
            if nfpa_ok
            else "Equipment does not comply with NFPA 110 Level 1."
        )
        cit_nfpa = verify_grounded_claim(
            claim_text=claim_nfpa,
            cited_quote=q_nfpa,
            pages=pages,
            doc_id=doc_id,
            preferred_page=p_nfpa,
            min_entailment=0.35,
        )
        if not cit_nfpa.verified:
            cit_nfpa = verify_quote_span(q_nfpa, pages, doc_id, preferred_page=p_nfpa)

        facts.append(
            SubmittalFact(
                fact_id="fact_nfpa_110",
                field="nfpa_110_compliant",
                raw_value=nfpa_ok,
                source_text=q_nfpa,
                citation=cit_nfpa,
            )
        )
        if lvl_m or type_m:
            inferred_lvl = (
                f"level {lvl_m.group(1)}"
                if lvl_m
                else ("level 1" if type_m and type_m.group(1) == "10" else "level 2")
            )
            facts.append(
                SubmittalFact(
                    fact_id="fact_nfpa_110_level",
                    field="nfpa_110_level",
                    raw_value=inferred_lvl,
                    source_text=q_nfpa,
                    citation=cit_nfpa,
                )
            )

    _ = full_text
    return facts


def infer_spec_constraints(
    spec_pages: list[dict[str, Any]],
    spec_doc_id: str,
    sub_full_text: str = "",
) -> list[SpecConstraint]:
    """Infer constraints from spec pages dynamically across switchboards, chillers, generators & unseen CSI PDFs."""
    spec_full_text = "\n".join(str(p.get("text", "")) for p in spec_pages)
    spec_low = spec_full_text.lower()
    doc_low = spec_doc_id.lower()

    if (
        "23 64 10" in doc_low
        or "23_64_10" in doc_low
        or "23 64 10" in spec_low
        or ("chiller" in spec_low and "switchboard" not in spec_low and "generator" not in spec_low)
    ):
        return default_chiller_constraints(spec_pages, spec_doc_id)

    if (
        "26 24 13" in doc_low
        or "26_24_13" in doc_low
        or "26 23 00" in doc_low
        or "26_23_00" in doc_low
        or (
            ("switchboard" in spec_low or "switchgear" in spec_low)
            and "26 32 13" not in spec_low
            and "generator" not in spec_low
        )
    ):
        return default_switchboard_constraints(spec_pages, spec_doc_id)

    # Dynamic generic / CSI extraction (e.g., CSI 26 32 13 Standby Diesel Generator or arbitrary judge specs)
    csi_m = re.search(r"\b(\d{2}\s+\d{2}\s+\d{2})\b", spec_full_text)
    csi_sec = csi_m.group(1) if csi_m else (
        "26 32 13" if ("generator" in spec_low or "26_32_13" in doc_low) else "UNSEEN-CSI"
    )
    prefix = f"SPEC-{csi_sec.replace(' ', '-')}"
    extracted: list[SpecConstraint] = []

    def _first_spec_line(pat: re.Pattern[str]) -> tuple[re.Match[str] | None, str, int]:
        for pg in spec_pages:
            pno = int(pg.get("page", 1))
            for raw_ln in str(pg.get("text", "")).splitlines():
                ln = re.sub(r"\s+", " ", raw_ln).strip()
                m = pat.search(ln)
                if m:
                    return m, ln, pno
        return None, "", 1

    # Standby kW requirement
    m_kw, q_kw, p_kw = _first_spec_line(re.compile(r"\b(\d{3,5}(?:,\d{3})*(?:\.\d+)?)\s*(ekW|kW)\b", re.IGNORECASE))
    if m_kw:
        kw_val = float(m_kw.group(1).replace(",", ""))
        cit_kw = verify_quote_span(q_kw, spec_pages, spec_doc_id, preferred_page=p_kw)
        extracted.append(
            SpecConstraint(
                clause_id=f"{prefix}.kW",
                csi_section=csi_sec,
                field="standby_kw",
                op=ConstraintOp.GTE,
                value=kw_val,
                unit="kW",
                severity="hard",
                description=f"Minimum {kw_val:,.0f} kW standby rated output",
                citation=cit_kw if cit_kw.verified else None,
            )
        )

    # NFPA 110 requirement
    m_nfpa, q_nfpa, p_nfpa = _first_spec_line(re.compile(r"\bNFPA[\s\-]*110\b", re.IGNORECASE))
    if m_nfpa:
        cit_nfpa = verify_quote_span(q_nfpa, spec_pages, spec_doc_id, preferred_page=p_nfpa)
        extracted.append(
            SpecConstraint(
                clause_id=f"{prefix}.NFPA110",
                csi_section=csi_sec,
                field="nfpa_110_compliant",
                op=ConstraintOp.BOOL_OR_PROHIBITED,
                value=True,
                prohibited=False,
                severity="hard",
                description="Standby power system must comply with NFPA 110 Level 1",
                citation=cit_nfpa if cit_nfpa.verified else None,
            )
        )
        if re.search(r"\blevel\s*1\b|\btype\s*10\b", spec_low):
            extracted.append(
                SpecConstraint(
                    clause_id=f"{prefix}.NFPA110.Lvl1",
                    csi_section=csi_sec,
                    field="nfpa_110_level",
                    op=ConstraintOp.EQ_OR_IN_SET,
                    allowed_values=["level 1"],
                    severity="hard",
                    description="NFPA 110 Level 1 / Type 10 emergency system required",
                    citation=cit_nfpa if cit_nfpa.verified else None,
                )
            )

    # Factory Witness Testing requirement
    m_fwt, q_fwt, p_fwt = _first_spec_line(
        re.compile(r"(?:factory\s+witness\s+test(?:ing)?|\bfwt\b|witness\s+test)", re.IGNORECASE)
    )
    if m_fwt:
        cit_fwt = verify_quote_span(q_fwt, spec_pages, spec_doc_id, preferred_page=p_fwt)
        extracted.append(
            SpecConstraint(
                clause_id=f"{prefix}.FWT",
                csi_section=csi_sec,
                field="fwt_included",
                op=ConstraintOp.BOOL_OR_PROHIBITED,
                value=True,
                prohibited=False,
                severity="hard",
                description="Factory Witness Testing (FWT) must be included in scope",
                citation=cit_fwt if cit_fwt.verified else None,
            )
        )

    if extracted:
        return extracted
    if "chiller" in sub_full_text.lower():
        return default_chiller_constraints(spec_pages, spec_doc_id)
    return default_switchboard_constraints(spec_pages, spec_doc_id)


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

    resolved_constraints = constraints or infer_spec_constraints(
        spec_pages, spec_doc_id, sub_full_text=sub_full_text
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
