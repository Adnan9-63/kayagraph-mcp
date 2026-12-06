"""Specialist 2: Bid Leveler & Exclusion Auditor (Two-Stage Parser + bid_math + ONNX NLI)."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import re
import time
import uuid
from pathlib import Path
from typing import Any

from src.engines.bid_math import level_bids
from src.engines.calibration import calibrate_confidence
from src.engines.grounding import verify_grounded_claim, verify_quote_span
from src.engines.parser import parse_pdf
from src.ledger import ProjectLedger
from src.schemas import (
    AmberEnvelope,
    BidLevelingReport,
    BidLineItem,
    PricingState,
    Telemetry,
    VerifiedCitation,
    compute_audit_hash,
)

_VENDOR_RE = re.compile(r"Vendor:\s*(.+)", re.IGNORECASE)
_OEM_RE = re.compile(r"Proposed OEM Product Family:\s*(.+)", re.IGNORECASE)
_LEAD_RE = re.compile(r"Quoted Factory Lead Time:\s*(\d+(?:\.\d+)?)\s*weeks?", re.IGNORECASE)
_STATED_TOTAL_RE = re.compile(
    r"(?:Stated\s+(?:Lump-Sum\s+)?Bid\s+Total(?:\s+1\s+LS)?|Stated\s+Total(?:\s+1\s+LS)?|Headline\s+Bid\s+Total:?|Base\s+Bid\s+Total:?|Total\s+Lump[- ]Sum\s+Bid:?)\s*\$?([\d,]+\.\d{2}|[\d,]+)",
    re.IGNORECASE,
)
_LINE_ROW_RE = re.compile(
    r"^(L\d+)\s+(.+?)\s*(?:1\s+(?:Lot|LS|EA|Set|Unit)|[\d.]+\s+[A-Za-z]+)\s+(\$[\d,]+(?:\.\d{2})?|EXCLUDED[^\n]*|BY\s+OTHERS[^\n]*|OMITTED[^\n]*|INCLUDED[^\n]*|N/C|NOT\s+FOUND)\s*$",
    re.IGNORECASE,
)
_FOOTNOTE_RE = re.compile(r"^(Footnote\s+\d+:\s*.+)", re.IGNORECASE)


def _extract_bid_structure(
    parsed: dict[str, Any],
    bid_path: Path,
    level_to_copper_bus: bool = True,
) -> dict[str, Any]:
    pages = parsed["pages"]
    doc_id = parsed["doc_id"]
    full_text = "\n".join(str(p.get("text", "")) for p in pages)

    m_vendor = _VENDOR_RE.search(full_text)
    vendor_name = m_vendor.group(1).strip() if m_vendor else bid_path.stem

    m_oem = _OEM_RE.search(full_text)
    oem_family = m_oem.group(1).strip() if m_oem else ""

    m_lead = _LEAD_RE.search(full_text)
    lead_weeks = float(m_lead.group(1)) if m_lead else None

    # Prefer Section 2 Stated Lump-Sum Bid Total if present, else Headline Bid Total
    totals = _STATED_TOTAL_RE.findall(full_text)
    stated_total = float(totals[-1].replace(",", "")) if totals else 0.0

    # Extract line items across pages (merging wrapped lines cleanly)
    line_items: list[BidLineItem] = []
    footnotes: list[str] = []
    footnote_citations: dict[int, VerifiedCitation] = {}

    for pg in pages:
        pno = int(pg.get("page", 1))
        raw_lines = [ln.strip() for ln in str(pg.get("text", "")).splitlines() if ln.strip()]

        # Reassemble multi-line footnotes
        i = 0
        while i < len(raw_lines):
            ln = raw_lines[i]
            if _FOOTNOTE_RE.match(ln):
                fn_buf = [ln]
                j = i + 1
                while j < len(raw_lines) and not _FOOTNOTE_RE.match(raw_lines[j]) and not raw_lines[j].startswith("SECTION "):
                    fn_buf.append(raw_lines[j])
                    j += 1
                full_fn = re.sub(r"\s+", " ", " ".join(fn_buf)).strip()
                fn_idx = len(footnotes)
                footnotes.append(full_fn)

                low_fn = full_fn.lower()
                if any(k in low_fn for k in ("by others", "fob factory", "excluded", "not included", "omitted")):
                    cit = verify_grounded_claim(
                        claim_text="Freight, crane rigging, offloading, or Factory Witness Testing is excluded by others.",
                        cited_quote=full_fn,
                        pages=pages,
                        doc_id=doc_id,
                        preferred_page=pno,
                        min_entailment=0.35,
                    )
                    if not cit.verified:
                        cit = verify_quote_span(full_fn, pages, doc_id, preferred_page=pno)
                else:
                    cit = verify_quote_span(full_fn, pages, doc_id, preferred_page=pno)
                footnote_citations[fn_idx] = cit
                i = j
                continue

            m_row = _LINE_ROW_RE.match(ln)
            if m_row:
                lid = m_row.group(1).upper()
                desc = m_row.group(2).strip()
                cell = m_row.group(3).strip()
                cit = verify_quote_span(ln, pages, doc_id, preferred_page=pno)
                low_cell = cell.lower()
                if cell.startswith("$"):
                    amt = float(cell.replace("$", "").replace(",", ""))
                    if amt == 0.0:
                        state = PricingState.EXPLICIT_ZERO
                    else:
                        state = PricingState.EXPLICIT_PRICE
                    line_items.append(
                        BidLineItem(
                            line_id=lid,
                            description=desc,
                            pricing_state=state,
                            amount_usd=amt,
                            raw_cell_text=cell,
                            citation=cit,
                        )
                    )
                elif any(k in low_cell for k in ("excluded", "fob", "by others", "not included", "omitted")):
                    line_items.append(
                        BidLineItem(
                            line_id=lid,
                            description=desc,
                            pricing_state=PricingState.EXCLUDED_BY_OTHERS,
                            amount_usd=None,
                            raw_cell_text=cell,
                            citation=cit,
                        )
                    )
                elif any(k in low_cell for k in ("included", "n/c")):
                    line_items.append(
                        BidLineItem(
                            line_id=lid,
                            description=desc,
                            pricing_state=PricingState.EXPLICIT_ZERO,
                            amount_usd=0.0,
                            raw_cell_text=cell,
                            citation=cit,
                        )
                    )
                else:
                    line_items.append(
                        BidLineItem(
                            line_id=lid,
                            description=desc,
                            pricing_state=PricingState.NOT_FOUND,
                            amount_usd=None,
                            raw_cell_text=cell,
                            citation=cit,
                        )
                    )
            i += 1

    copper_upgrade_required = bool(
        level_to_copper_bus
        and re.search(r"\b(?:aluminum|al\s+bus)\b", full_text, re.IGNORECASE)
        and "switchboard" in full_text.lower()
    )

    return {
        "vendor_id": bid_path.stem,
        "vendor_name": vendor_name,
        "bid_file": str(bid_path),
        "oem_family": oem_family,
        "stated_total_usd": stated_total,
        "line_items": line_items,
        "footnotes": footnotes,
        "lead_time_weeks": lead_weeks,
        "copper_upgrade_required": copper_upgrade_required,
        "footnote_citations": footnote_citations,
    }


def level_procurement_bids(
    *,
    bid_pdf_paths: list[str | Path],
    level_to_copper_bus: bool = True,
    allowances: dict[str, tuple[float, str]] | None = None,
    ledger: ProjectLedger | None = None,
    max_docling_pages: int = 2,
) -> AmberEnvelope[BidLevelingReport]:
    """Specialist 2: Isolated multi-bid arithmetic leveling and exclusion verification."""
    t0 = time.perf_counter()
    active_ledger = ledger or ProjectLedger()

    bid_inputs: list[dict[str, Any]] = []
    for raw_path in bid_pdf_paths:
        p = Path(raw_path)
        parsed = parse_pdf(p, max_docling_pages=max_docling_pages, ledger=active_ledger)
        bid_inputs.append(
            _extract_bid_structure(parsed, p, level_to_copper_bus=level_to_copper_bus)
        )

    report = level_bids(bid_inputs, allowances=allowances)

    all_cits: list[VerifiedCitation] = []
    total_lines = 0
    not_found_lines = 0
    for b in report.bids:
        all_cits.extend(b.citations)
        total_lines += len(b.line_items)
        not_found_lines += b.not_found_count

    verified_cits = [c for c in all_cits if c.match_score >= 88.0]
    r_cite = (len(verified_cits) / len(all_cits)) if all_cits else 0.0
    r_fields = (
        (total_lines - not_found_lines) / total_lines if total_lines > 0 else 0.0
    )
    r_math = 1.0 if report.max_subtotal_discrepancy_usd <= 1.0 else 0.4

    exposure = report.total_hidden_exposure_usd + report.max_subtotal_discrepancy_usd
    extra_reasons: list[str] = []
    if report.max_subtotal_discrepancy_usd > 1.0:
        extra_reasons.append(
            f"Vendor subtotal discrepancy ${report.max_subtotal_discrepancy_usd:,.2f} detected"
        )
    if report.flip_detected:
        extra_reasons.append(
            f"Leveled TCO flipped lowest bidder from {report.lowest_headline_vendor} to {report.lowest_leveled_vendor}"
        )

    cal = calibrate_confidence(
        r_cite=r_cite,
        r_fields=r_fields,
        r_math=r_math,
        has_hard_z3_violation=False,
        has_cross_specialist_conflict=False,
        financial_exposure_usd=exposure,
        extra_reasons=extra_reasons or None,
    )

    run_id = str(uuid.uuid4())
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    envelope = AmberEnvelope(
        tool_name="level_procurement_bids",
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
        telemetry=Telemetry(
            mode="deterministic",
            model="python-bid-math+onnx-deberta-v3-small",
            latency_ms=latency_ms,
        ),
    )
    active_ledger.record_run(envelope)
    return envelope
