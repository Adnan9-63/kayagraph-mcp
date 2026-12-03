"""Milestone 1 verification suite for KayaGraph MCP."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from src.engines.grounding import (
    NLI_ONNX_FILENAME,
    get_nli_verifier,
    verify_grounded_claim,
    verify_quote_span,
)
from src.engines.normalizer import (
    bar_to_psig,
    fahrenheit_to_celsius,
    normalize_aec_text,
    normalize_scalar_value,
)
from src.engines.parser import parse_pdf, scan_pdf_stage1, select_target_pages
from src.engines.z3_compiler import discover_equivalents, evaluate_submittal
from src.ledger import ProjectLedger, deterministic_idempotency_key
from src.schemas import (
    AmberEnvelope,
    BidLineItem,
    ConstraintCondition,
    ConstraintOp,
    GroundedRFIDraft,
    PricingState,
    RiskForecast,
    SpecConstraint,
    SubmittalFact,
    Telemetry,
    VendorPrequalReport,
    compute_audit_hash,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
UFGS_26_23_00 = ROOT_DIR / "data" / "pack_a_div26_switchboards" / "UFGS_26_23_00.pdf"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# (a) AEC Normalizer tests
# ---------------------------------------------------------------------------


def test_normalizer_current_and_acronyms() -> None:
    raw = "Provide 100,000 amperes SCCR switchboard with CPT, FWT, MCCB, Cu main bus and Al ground prohibited."
    norm = normalize_aec_text(raw)
    assert "100.0 kAIC" in norm
    assert "Short Circuit Current Rating" in norm
    assert "Control Power Transformer" in norm
    assert "Factory Witness Testing" in norm
    assert "Molded Case Circuit Breaker" in norm
    assert "copper" in norm
    assert "aluminum" in norm

    val_a, unit_a = normalize_scalar_value("100,000 amperes")
    assert val_a == 100.0
    assert unit_a == "kAIC"

    val_b, unit_b = normalize_scalar_value("100,000 A", field="sccr_kaic")
    assert val_b == 100.0
    assert unit_b == "kAIC"


def test_normalizer_temp_and_pressure_units() -> None:
    assert fahrenheit_to_celsius(104.0) == 40.0
    assert bar_to_psig(10.0) == 145.04

    norm = normalize_aec_text("Ambient 104 °F at 10 bar operating pressure with FAT.")
    assert "40.0 °C" in norm
    assert "145.04 psig" in norm
    assert "Factory Witness Testing" in norm


# ---------------------------------------------------------------------------
# (b) Z3 Forward & Inverse Solver tests
# ---------------------------------------------------------------------------


def _switchboard_constraints() -> list[SpecConstraint]:
    return [
        SpecConstraint(
            clause_id="26-24-13.2.1.A",
            csi_section="26 24 13",
            field="sccr_kaic",
            op=ConstraintOp.GTE,
            value=100.0,
            unit="kAIC",
            severity="hard",
            description="Minimum 100 kAIC short-circuit current rating",
        ),
        SpecConstraint(
            clause_id="26-24-13.2.2.B",
            csi_section="26 24 13",
            field="bus_material",
            op=ConstraintOp.EQ_OR_IN_SET,
            allowed_values=["copper"],
            severity="hard",
            description="Main bus bars shall be copper",
        ),
        SpecConstraint(
            clause_id="26-24-13.3.1.C",
            csi_section="26 24 13",
            field="fwt_included",
            op=ConstraintOp.BOOL_OR_PROHIBITED,
            value=True,
            prohibited=False,
            severity="hard",
            description="Factory Witness Testing must be included",
        ),
        SpecConstraint(
            clause_id="26-24-13.2.3.D",
            csi_section="26 24 13",
            field="ambient_temp_c",
            op=ConstraintOp.LTE,
            value=40.0,
            unit="°C",
            severity="soft",
            description="Maximum ambient temperature rating <= 40 C",
        ),
        SpecConstraint(
            clause_id="26-24-13.2.4.E",
            csi_section="26 24 13",
            field="voltage_v",
            op=ConstraintOp.RANGE,
            min_val=460.0,
            max_val=500.0,
            unit="V",
            severity="hard",
            description="Operating voltage 460V-500V",
        ),
        SpecConstraint(
            clause_id="26-24-13.2.5.F",
            csi_section="26 24 13",
            field="space_heaters",
            op=ConstraintOp.BOOL_OR_PROHIBITED,
            value=True,
            severity="soft",
            condition=ConstraintCondition(
                field="enclosure_nema",
                op=ConstraintOp.EQ_OR_IN_SET,
                allowed_values=["3r"],
            ),
            description="IF NEMA 3R outdoor enclosure THEN space heaters required",
        ),
    ]


def test_z3_catches_all_simultaneous_violations_and_missing_evidence() -> None:
    constraints = _switchboard_constraints()[:3]
    # All 3 simultaneous violations: 65 kAIC, aluminum bus (Cu/Al normalized), fwt=False
    bad_facts = [
        SubmittalFact(fact_id="f1", field="sccr_kaic", raw_value="65,000 amperes"),
        SubmittalFact(fact_id="f2", field="bus_material", raw_value="Al"),
        SubmittalFact(fact_id="f3", field="fwt_included", raw_value=False),
    ]
    verdict = evaluate_submittal(constraints, bad_facts)
    assert verdict.overall_status == "DEVIATION"
    assert set(verdict.violated_clauses) == {
        "26-24-13.2.1.A",
        "26-24-13.2.2.B",
        "26-24-13.3.1.C",
    }
    assert verdict.missing_evidence_clauses == []

    # Missing evidence test (missing fwt_included, other 2 compliant)
    partial_facts = [
        SubmittalFact(fact_id="f1", field="sccr_kaic", raw_value="100,000 amperes"),
        SubmittalFact(fact_id="f2", field="bus_material", raw_value="Cu"),
    ]
    missing_verdict = evaluate_submittal(constraints, partial_facts)
    assert missing_verdict.overall_status == "MISSING_EVIDENCE"
    assert missing_verdict.violated_clauses == []
    assert missing_verdict.missing_evidence_clauses == ["26-24-13.3.1.C"]
    assert missing_verdict.missing_fields == ["fwt_included"]


def test_z3_implies_and_inverse_equivalent_ranking() -> None:
    constraints = _switchboard_constraints()
    oem_catalog = [
        {
            "catalog_id": "OEM-NONCOMPLIANT",
            "manufacturer": "VendorX",
            "model_number": "VX-65",
            "p50_lead_weeks": 6.0,
            "facts": {
                "sccr_kaic": "65 kAIC",
                "bus_material": "aluminum",
                "fwt_included": False,
                "ambient_temp_c": "40 °C",
                "voltage_v": 480.0,
                "enclosure_nema": "3R",
                "space_heaters": False,
            },
        },
        {
            "catalog_id": "OEM-COMPLIANT-SLOW",
            "manufacturer": "Eaton",
            "model_number": "PRLX-100",
            "p50_lead_weeks": 18.0,
            "facts": {
                "sccr_kaic": "100,000 amperes",
                "bus_material": "Cu",
                "fwt_included": True,
                "ambient_temp_c": "104 °F",
                "voltage_v": 480.0,
                "enclosure_nema": "3R",
                "space_heaters": True,
            },
        },
        {
            "catalog_id": "OEM-COMPLIANT-FAST",
            "manufacturer": "Schneider",
            "model_number": "QED2-100",
            "p50_lead_weeks": 11.0,
            "facts": {
                "sccr_kaic": "100 kAIC",
                "bus_material": "copper",
                "fwt_included": True,
                "ambient_temp_c": "38 °C",
                "voltage_v": 480.0,
                "enclosure_nema": "1",
            },
        },
    ]
    ranked = discover_equivalents(constraints, oem_catalog)
    assert len(ranked) == 3
    assert ranked[0].rank == 1
    assert ranked[0].catalog_id == "OEM-COMPLIANT-FAST"
    assert ranked[0].all_hard_compliant is True
    assert ranked[0].hard_satisfied == 4
    assert ranked[0].soft_satisfied == 2
    assert ranked[1].catalog_id == "OEM-COMPLIANT-SLOW"
    assert ranked[2].catalog_id == "OEM-NONCOMPLIANT"
    assert len(ranked[2].gaps) >= 3


# ---------------------------------------------------------------------------
# (c) Triple Verification & ONNX AVX2 Grounding tests
# ---------------------------------------------------------------------------


def test_grounding_verifies_real_quote_and_rejects_fabricated() -> None:
    verifier = get_nli_verifier()
    assert verifier.onnx_path.name == "model_quint8_avx2.onnx"
    assert NLI_ONNX_FILENAME == "onnx/model_quint8_avx2.onnx"

    pages = [
        {
            "page": 18,
            "text": (
                "2.2.2.5 Bus Bars. Main horizontal and vertical phase bus bars shall be "
                "tin-plated copper with bracing for 100,000 amperes SCCR and FWT included."
            ),
            "blocks": [
                {
                    "text": "Main horizontal and vertical phase bus bars shall be tin-plated copper",
                    "bbox": [72.0, 500.0, 480.0, 520.0],
                }
            ],
        }
    ]

    # Real quote check + ONNX NLI entailment (with CPT/FWT normalization)
    real_cit = verify_grounded_claim(
        claim_text="The main phase bus bars are copper and Factory Witness Testing is included.",
        cited_quote="Main horizontal and vertical phase bus bars shall be tin-plated copper with bracing for 100,000 amperes SCCR and FWT included.",
        pages=pages,
        doc_id="UFGS_26_23_00",
        verifier=verifier,
    )
    assert real_cit.verified is True
    assert real_cit.page == 18
    assert real_cit.match_score >= 88.0
    assert real_cit.nli_label == "entailment"
    assert real_cit.bbox == [72.0, 500.0, 480.0, 520.0]

    # Contradiction check via ONNX NLI
    nli_contra = verifier.predict(
        premise="Main bus bars shall be Al.",
        hypothesis="The bus bars are copper.",
        normalize=True,
    )
    assert nli_contra.label == "contradiction"
    assert "aluminum" in nli_contra.normalized_premise

    # Fabricated quote must fail Stage 1 RapidFuzz check
    fake_cit = verify_grounded_claim(
        claim_text="Switchgear uses silver-plated aluminum bus bars.",
        cited_quote="Completely fabricated clause claiming silver-plated aluminum bus bars are approved.",
        pages=pages,
        doc_id="UFGS_26_23_00",
        verifier=verifier,
    )
    assert fake_cit.verified is False
    assert fake_cit.match_score < 88.0


# ---------------------------------------------------------------------------
# (d) Two-stage PDF parser on UFGS_26_23_00.pdf
# ---------------------------------------------------------------------------


def test_parser_extracts_ufgs_26_23_00_target_pages(tmp_path: Path) -> None:
    assert UFGS_26_23_00.exists(), f"Missing corpus asset: {UFGS_26_23_00}"

    stage1 = scan_pdf_stage1(UFGS_26_23_00)
    assert stage1["page_count"] >= 30
    assert stage1["stage1_ms"] < 2000.0  # fast pypdfium2 scan
    target_pages = select_target_pages(stage1["pages"], max_pages=2)
    assert len(target_pages) == 2

    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "test_ledger.db")
    parsed = parse_pdf(
        UFGS_26_23_00,
        max_docling_pages=2,
        cache_dir=tmp_path / "parsed_cache",
        ledger=ledger,
    )
    assert parsed["page_count"] == stage1["page_count"]
    assert len(parsed["target_pages"]) == 2
    docling_pages = [p for p in parsed["pages"] if p["docling_parsed"]]
    assert len(docling_pages) == 2
    for p in docling_pages:
        assert p["page"] in parsed["target_pages"]
        assert len(p["blocks"]) > 0

    # Quote verification against real UFGS_26_23_00 extracted text
    cit = verify_quote_span(
        quote="PART 2 PRODUCTS",
        pages=parsed["pages"],
        doc_id="UFGS_26_23_00",
    )
    assert cit.verified is True
    assert cit.page >= 1

    # Verify SHA-256 cache hit on second call
    t_cache = time.perf_counter()
    parsed_cached = parse_pdf(
        UFGS_26_23_00,
        max_docling_pages=2,
        cache_dir=tmp_path / "parsed_cache",
        ledger=ledger,
    )
    assert (time.perf_counter() - t_cache) < 0.5
    assert parsed_cached["sha256"] == parsed["sha256"]


# ---------------------------------------------------------------------------
# Schemas (3-state pricing) & Ledger (idempotency + hash chain)
# ---------------------------------------------------------------------------


def test_pricing_state_enum_and_ledger_integrity(tmp_path: Path) -> None:
    priced = BidLineItem(
        line_id="L1",
        description="Main Switchboard",
        pricing_state=PricingState.EXPLICIT_PRICE,
        amount_usd=125000.0,
    )
    assert priced.amount_usd == 125000.0

    explicit_zero = BidLineItem(
        line_id="L2",
        description="Included Commissioning",
        pricing_state=PricingState.EXPLICIT_ZERO,
        amount_usd=0.0,
    )
    assert explicit_zero.amount_usd == 0.0

    excluded = BidLineItem(
        line_id="L3",
        description="Concrete Pad",
        pricing_state=PricingState.EXCLUDED_BY_OTHERS,
    )
    assert excluded.amount_usd is None

    not_found = BidLineItem(
        line_id="L4",
        description="Arc Flash Study",
        pricing_state=PricingState.NOT_FOUND,
    )
    assert not_found.amount_usd is None

    with pytest.raises(ValidationError):
        BidLineItem(
            line_id="BAD",
            description="Excluded item coerced to zero",
            pricing_state=PricingState.EXCLUDED_BY_OTHERS,
            amount_usd=0.0,
        )

    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "ledger.db")
    env = AmberEnvelope(
        tool_name="unit_test",
        run_id="run-123",
        status="completed",
        calibrated_confidence=0.98,
        result={"ok": True},
        audit_hash=compute_audit_hash({"ok": True}),
        telemetry=Telemetry(),
    )
    ledger.record_run(env, project_id="proj-a")

    key1 = deterministic_idempotency_key("SUBMIT_RFI", "procore", {"rfi": 1})
    out1, k1, inserted1 = ledger.enqueue_action("SUBMIT_RFI", "procore", {"rfi": 1})
    out2, k2, inserted2 = ledger.enqueue_action("SUBMIT_RFI", "procore", {"rfi": 1})
    assert k1 == key1 == k2
    assert out1 == out2
    assert inserted1 is True
    assert inserted2 is False

    valid, count = ledger.verify_audit_chain()
    assert valid is True
    assert count >= 1

    # Verify remaining canonical Project Graph schemas
    risk = RiskForecast(
        item_id="SWBD-MAIN",
        p50_lead_weeks=18.0,
        p90_lead_weeks=26.0,
        schedule_slip_days=14.0,
        risk_level="high",
        drivers=["Copper bus bar allocation"],
    )
    prequal = VendorPrequalReport(
        vendor_name="Acme Switchgear",
        csi_division="26",
        qualified=True,
        emr_rating=0.82,
        bonding_capacity_usd=10_000_000.0,
        technical_compliance_rate=1.0,
    )
    rfi = GroundedRFIDraft(
        rfi_id="RFI-001",
        subject="Switchboard SCCR & Bus Material Clarification",
        csi_section="26 24 13",
        question="Submittal proposes 65 kAIC aluminum bus; confirm compliance with 100 kAIC copper requirement.",
        referenced_clauses=["26-24-13.2.1.A", "26-24-13.2.2.B"],
        recommended_action="Resubmit compliant 100 kAIC copper bus design.",
    )
    assert risk.p90_lead_weeks >= risk.p50_lead_weeks
    assert prequal.qualified is True
    assert len(rfi.referenced_clauses) == 2


# ---------------------------------------------------------------------------
# (e) MCPServer stdio & Stateless Streamable HTTP (/mcp)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_server_stdio_structured_content() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "src.server", "--transport", "stdio"],
        cwd=str(ROOT_DIR),
        env={**os.environ, "HF_HUB_DISABLE_XET": "1"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools_res = await session.list_tools()
            tools_by_name = {t.name: t for t in tools_res.tools}
            assert "health_check" in tools_by_name
            assert "evaluate_spec_compliance" in tools_by_name
            assert tools_by_name["health_check"].output_schema is not None
            assert tools_by_name["evaluate_spec_compliance"].output_schema is not None

            call_res = await session.call_tool("health_check", {"include_onnx_check": False})
            assert call_res.is_error is False
            assert call_res.structured_content is not None
            assert call_res.structured_content["tool_name"] == "health_check"
            assert call_res.structured_content["status"] == "completed"
            assert call_res.structured_content["result"]["z3_ready"] is True


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_structured_content() -> None:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.server", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT_DIR),
        env={**os.environ, "HF_HUB_DISABLE_XET": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        # Wait for uvicorn to bind port
        deadline = time.time() + 20.0
        ready = False
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        assert ready, "Uvicorn MCP HTTP server failed to start in time"

        async with streamable_http_client(url) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                tools_by_name = {t.name: t for t in tools_res.tools}
                assert tools_by_name["evaluate_spec_compliance"].output_schema is not None

                res = await session.call_tool(
                    "evaluate_spec_compliance",
                    {
                        "constraints": [
                            {
                                "clause_id": "26-24-13.2.1.A",
                                "field": "sccr_kaic",
                                "op": "GTE",
                                "value": 100.0,
                                "severity": "hard",
                            },
                            {
                                "clause_id": "26-24-13.2.2.B",
                                "field": "bus_material",
                                "op": "EQ_OR_IN_SET",
                                "allowed_values": ["copper"],
                                "severity": "hard",
                            },
                        ],
                        "submittal_facts": {
                            "sccr_kaic": "65,000 amperes",
                            "bus_material": "Al",
                        },
                    },
                )
                assert res.is_error is False
                sc = res.structured_content
                assert sc is not None
                assert sc["status"] == "flagged_mismatch"
                assert sc["result"]["overall_status"] == "DEVIATION"
                assert set(sc["result"]["violated_clauses"]) == {
                    "26-24-13.2.1.A",
                    "26-24-13.2.2.B",
                }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
