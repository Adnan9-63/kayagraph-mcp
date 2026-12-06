"""Deterministic pure-Python bid leveling arithmetic, 3-state pricing, and subtotal audit."""

from __future__ import annotations

import re
from typing import Any

from src.schemas import (
    BidAdjustment,
    BidLevelingReport,
    BidLineItem,
    LeveledBidSummary,
    PricingState,
    VerifiedCitation,
)

DEFAULT_ALLOWANCES_USD: dict[str, tuple[float, str]] = {
    "freight": (35_000.0, "Regional heavy freight & insurance allowance"),
    "crane_rigging": (45_000.0, "Crane rigging & jobsite offloading allowance"),
    "fwt": (40_000.0, "Factory Witness Testing (FWT) allowance"),
    "startup_commissioning": (25_000.0, "Field startup & commissioning allowance"),
    "copper_upgrade": (80_000.0, "Silver-plated copper busbar upgrade delta"),
}

_TARIFF_POSITIVE_RE = re.compile(
    r"\b(?:tariff|escalation|uncapped|price adjustment at shipment|metal surcharge)\b",
    re.IGNORECASE,
)
_TARIFF_NEGATIVE_RE = re.compile(
    r"\b(?:zero\s+(?:material\s+)?tariff\s+escalation|no\s+escalation|firm\s+fixed|no\s+tariff)\b",
    re.IGNORECASE,
)


def _detect_scope_categories(text: str) -> list[str]:
    low = text.lower()
    cats: list[str] = []
    if any(k in low for k in ("fwt", "witness test", "factory test", "fat")):
        cats.append("fwt")
    if any(k in low for k in ("freight", "fob factory", "shipping", "delivery")):
        cats.append("freight")
    if any(k in low for k in ("rigging", "crane", "offloading", "placement")):
        cats.append("crane_rigging")
    if any(k in low for k in ("startup", "start-up", "commissioning")):
        cats.append("startup_commissioning")
    if any(k in low for k in ("aluminum", "al bus", "copper upgrade")):
        cats.append("copper_upgrade")
    return cats


def has_tariff_escalation_clause(footnotes: list[str]) -> bool:
    """Detect uncapped tariff/escalation clauses while ignoring firm-fixed negations."""
    for fn in footnotes:
        if _TARIFF_NEGATIVE_RE.search(fn):
            continue
        if _TARIFF_POSITIVE_RE.search(fn):
            return True
    return False


def level_single_bid(
    *,
    vendor_id: str,
    vendor_name: str,
    bid_file: str,
    oem_family: str,
    stated_total_usd: float,
    line_items: list[BidLineItem],
    footnotes: list[str],
    lead_time_weeks: float | None = None,
    copper_upgrade_required: bool = False,
    allowances: dict[str, tuple[float, str]] | None = None,
    tariff_reserve_rate: float = 0.10,
    footnote_citations: dict[int, VerifiedCitation] | None = None,
) -> LeveledBidSummary:
    """Apply pure-Python arithmetic to audit subtotals and level excluded/escalation risks."""
    allowance_table = allowances or DEFAULT_ALLOWANCES_USD
    fn_cits = footnote_citations or {}

    computed_subtotal = 0.0
    not_found_count = 0
    applied_categories: set[str] = set()
    adjustments: list[BidAdjustment] = []
    citations: list[VerifiedCitation] = []

    for item in line_items:
        if item.citation is not None:
            citations.append(item.citation)

        if item.pricing_state == PricingState.EXPLICIT_PRICE:
            computed_subtotal += float(item.amount_usd or 0.0)
        elif item.pricing_state == PricingState.EXPLICIT_ZERO:
            computed_subtotal += 0.0
        elif item.pricing_state == PricingState.NOT_FOUND:
            not_found_count += 1
        elif item.pricing_state == PricingState.EXCLUDED_BY_OTHERS:
            # Never coerce excluded line items to $0.00; apply deterministic plug-in allowance
            cats = _detect_scope_categories(f"{item.description} {item.raw_cell_text}")
            for cat in cats:
                if cat in applied_categories or cat not in allowance_table:
                    continue
                amt, desc = allowance_table[cat]
                applied_categories.add(cat)
                adjustments.append(
                    BidAdjustment(
                        category=cat,
                        description=f"{desc} (line {item.line_id} excluded)",
                        amount_usd=amt,
                        pricing_state=PricingState.EXCLUDED_BY_OTHERS,
                        citation=item.citation,
                    )
                )

    # Check commercial footnotes for hidden exclusions ("by others" / "FOB Factory")
    for idx, fn in enumerate(footnotes):
        low_fn = fn.lower()
        cit = fn_cits.get(idx)
        if cit is not None:
            citations.append(cit)
        if any(k in low_fn for k in ("by others", "fob factory", "excluded", "not included", "omitted")):
            for cat in _detect_scope_categories(fn):
                if cat in applied_categories or cat not in allowance_table:
                    continue
                amt, desc = allowance_table[cat]
                applied_categories.add(cat)
                adjustments.append(
                    BidAdjustment(
                        category=cat,
                        description=f"{desc} (footnote exclusion)",
                        amount_usd=amt,
                        pricing_state=PricingState.EXCLUDED_BY_OTHERS,
                        citation=cit,
                    )
                )

    if copper_upgrade_required and "copper_upgrade" not in applied_categories:
        amt, desc = allowance_table["copper_upgrade"]
        applied_categories.add("copper_upgrade")
        adjustments.append(
            BidAdjustment(
                category="copper_upgrade",
                description=f"{desc} (non-compliant aluminum bus leveling)",
                amount_usd=amt,
                pricing_state=PricingState.EXCLUDED_BY_OTHERS,
                citation=None,
            )
        )

    computed_subtotal = round(computed_subtotal, 2)
    discrepancy = round(abs(float(stated_total_usd) - computed_subtotal), 2)
    subtotal_valid = discrepancy <= 1.0

    excluded_addbacks = round(sum(a.amount_usd for a in adjustments), 2)
    tariff_detected = has_tariff_escalation_clause(footnotes)
    tariff_reserve = round(computed_subtotal * tariff_reserve_rate, 2) if tariff_detected else 0.0
    if tariff_detected:
        tariff_cit = next(
            (fn_cits.get(i) for i, fn in enumerate(footnotes) if has_tariff_escalation_clause([fn])),
            None,
        )
        adjustments.append(
            BidAdjustment(
                category="tariff_escalation",
                description=f"{int(tariff_reserve_rate * 100)}% uncapped copper/steel tariff escalation reserve",
                amount_usd=tariff_reserve,
                pricing_state=PricingState.EXCLUDED_BY_OTHERS,
                citation=tariff_cit,
            )
        )

    leveled_tco = round(computed_subtotal + excluded_addbacks + tariff_reserve, 2)

    return LeveledBidSummary(
        vendor_id=vendor_id,
        vendor_name=vendor_name,
        bid_file=bid_file,
        oem_family=oem_family,
        stated_total_usd=round(float(stated_total_usd), 2),
        computed_subtotal_usd=computed_subtotal,
        subtotal_discrepancy_usd=discrepancy,
        subtotal_valid=subtotal_valid,
        excluded_addbacks_usd=excluded_addbacks,
        tariff_escalation_detected=tariff_detected,
        tariff_reserve_usd=tariff_reserve,
        leveled_tco_usd=leveled_tco,
        lead_time_weeks=lead_time_weeks,
        line_items=line_items,
        adjustments=adjustments,
        footnotes=footnotes,
        not_found_count=not_found_count,
        citations=citations,
    )


def level_bids(
    bid_inputs: list[dict[str, Any]],
    allowances: dict[str, tuple[float, str]] | None = None,
) -> BidLevelingReport:
    """Level multiple vendor bids, rank by stated headline vs. True Leveled TCO."""
    if not bid_inputs:
        raise ValueError("level_bids requires at least one bid")

    summaries = [
        level_single_bid(
            vendor_id=b["vendor_id"],
            vendor_name=b["vendor_name"],
            bid_file=b["bid_file"],
            oem_family=b.get("oem_family", ""),
            stated_total_usd=float(b["stated_total_usd"]),
            line_items=b["line_items"],
            footnotes=b.get("footnotes", []),
            lead_time_weeks=b.get("lead_time_weeks"),
            copper_upgrade_required=bool(b.get("copper_upgrade_required", False)),
            allowances=allowances,
            footnote_citations=b.get("footnote_citations"),
        )
        for b in bid_inputs
    ]

    by_headline = sorted(summaries, key=lambda s: (s.stated_total_usd, s.vendor_id))
    for rank, s in enumerate(by_headline, start=1):
        s.headline_rank = rank

    by_leveled = sorted(summaries, key=lambda s: (s.leveled_tco_usd, s.vendor_id))
    for rank, s in enumerate(by_leveled, start=1):
        s.leveled_rank = rank

    lowest_headline = by_headline[0].vendor_id
    lowest_leveled = by_leveled[0].vendor_id
    flip_detected = lowest_headline != lowest_leveled

    max_disc = max(s.subtotal_discrepancy_usd for s in summaries)
    total_hidden = round(sum(s.excluded_addbacks_usd + s.tariff_reserve_usd for s in summaries), 2)

    return BidLevelingReport(
        bids=by_leveled,
        lowest_headline_vendor=lowest_headline,
        lowest_leveled_vendor=lowest_leveled,
        flip_detected=flip_detected,
        max_subtotal_discrepancy_usd=max_disc,
        total_hidden_exposure_usd=total_hidden,
        summary=(
            f"Headline lowest: {lowest_headline} (${by_headline[0].stated_total_usd:,.2f}); "
            f"Leveled TCO lowest: {lowest_leveled} (${by_leveled[0].leveled_tco_usd:,.2f}); "
            f"ranking_flip={flip_detected}; max_subtotal_discrepancy=${max_disc:,.2f}."
        ),
    )
