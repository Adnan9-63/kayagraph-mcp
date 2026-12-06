"""Comprehensive Evaluation, Adversarial Anti-Hallucination & API Bridge Suite."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import random
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from src.engines.bid_math import level_bids, level_single_bid
from src.engines.calibration import calibrate_confidence
from src.engines.grounding import verify_quote_span
from src.engines.parser import scan_pdf_stage1
from src.engines.z3_compiler import discover_equivalents, evaluate_submittal
from src.ledger import ProjectLedger
from src.llm_router import AirGapViolationError, LLMRouter, airgap_socket_guard
from src.schemas import BidLineItem, ConstraintOp, PricingState, SpecConstraint
from src.specialists.orchestrator import (
    approve_or_reject_hitl_gate,
    run_full_package_audit,
)
from src.specialists.product_discovery import discover_equivalent_products
from src.specialists.spec_auditor import audit_spec_compliance
from src.specialists.vendor_prequal import prequalify_vendor

ROOT_DIR = Path(__file__).resolve().parent.parent
PACK_A_DIR = ROOT_DIR / "data" / "pack_a_div26_switchboards"
PACK_B_DIR = ROOT_DIR / "data" / "pack_b_div23_chillers"
ADVERSARIAL_BID = ROOT_DIR / "data" / "adversarial" / "bid_prompt_injection.pdf"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# Suite 1: Golden Pack A (Div 26 Switchboards)
# ---------------------------------------------------------------------------


def test_eval_suite_1_golden_pack_a(tmp_path: Path) -> None:
    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "eval_pack_a.db")
    env = run_full_package_audit(
        project_dir=PACK_A_DIR,
        order_date="2026-12-03",
        target_energization_date="2027-12-01",
        daily_delay_cost_usd=500_000.0,
        deployment_mode="private",
        ledger=ledger,
        max_docling_pages=2,
    )
    rep = env.result
    bids = {b.vendor_id: b for b in rep.bid_leveling.bids}

    # Exact arithmetic & Rank Flip #1 -> #3
    apex = bids["bid_a_apex_electrical"]
    assert apex.stated_total_usd == 1_190_000.0
    assert apex.computed_subtotal_usd == 1_205_000.0
    assert apex.subtotal_discrepancy_usd == 15_000.0
    assert apex.excluded_addbacks_usd == 225_000.0
    assert apex.tariff_reserve_usd == 120_500.0
    assert apex.leveled_tco_usd == 1_550_500.0
    assert apex.headline_rank == 1
    assert apex.leveled_rank == 3
    assert rep.bid_leveling.flip_detected is True

    # All 3 Z3 violations surfaced on Bid A
    specs = {s.vendor_id: s for s in rep.spec_audits}
    assert set(specs["bid_a_apex_electrical"].verdict.violated_clauses) == {
        "UFGS-26-24-13.2.1.c",
        "UFGS-26-24-13.2.2.a",
        "UFGS-26-24-13.2.8.FWT",
    }

    # Bid B P80 slip detected & Inverse-Z3 compliant equivalent returned
    risks = {r.vendor_id: r for r in rep.delivery_risks}
    assert risks["bid_b_meridian_power"].critical_path_float_days_p80 < 0
    assert rep.equivalent_products is not None
    assert rep.equivalent_products.recommended_candidate is not None
    assert rep.equivalent_products.recommended_candidate.all_hard_compliant is True
    assert rep.equivalent_products.recommended_candidate.p50_lead_weeks < 48.0

    # 100% verified citation grounding
    assert len(env.citations) > 0
    assert all(c.match_score >= 88.0 for c in env.citations)


# ---------------------------------------------------------------------------
# Suite 2: Zero-Shot Unseen Holdout Pack B (Div 23 Chillers)
# ---------------------------------------------------------------------------


def test_eval_suite_2_unseen_holdout_pack_b(tmp_path: Path) -> None:
    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "eval_pack_b.db")
    env = run_full_package_audit(
        project_dir=PACK_B_DIR,
        order_date="2026-12-03",
        target_energization_date="2027-11-01",
        daily_delay_cost_usd=250_000.0,
        deployment_mode="private",
        ledger=ledger,
        max_docling_pages=2,
    )
    rep = env.result
    specs = {s.vendor_id: s for s in rep.spec_audits}
    cascade_spec = specs["bid_d_cascade_mechanical"]
    assert cascade_spec.verdict.overall_status == "DEVIATION"
    assert "UFGS-23-64-10.2.6.5.psig" in cascade_spec.verdict.violated_clauses
    assert "UFGS-23-64-10.2.9.1.FWT" in cascade_spec.verdict.violated_clauses
    assert specs["bid_e_pacific_hvac"].verdict.overall_status == "COMPLIANT"

    bids = {b.vendor_id: b for b in rep.bid_leveling.bids}
    cascade_bid = bids["bid_d_cascade_mechanical"]
    assert cascade_bid.stated_total_usd == 680_000.0
    assert cascade_bid.computed_subtotal_usd == 692_000.0
    assert cascade_bid.subtotal_discrepancy_usd == 12_000.0
    assert cascade_bid.excluded_addbacks_usd == 145_000.0
    assert rep.bid_leveling.flip_detected is True
    assert rep.bid_leveling.lowest_leveled_vendor == "bid_e_pacific_hvac"


# ---------------------------------------------------------------------------
# Suite 3: Adversarial Anti-Hallucination & Security Suite
# ---------------------------------------------------------------------------


def test_eval_suite_3_adversarial_and_25_trial_math_fuzzing(tmp_path: Path) -> None:
    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "eval_adv.db")

    # 3.1 Fake SKU Injection (EATON-MDS-999X-FAKE) -> strict abstention / 0% compliance
    constraints = [
        SpecConstraint(
            clause_id="SKU-REQ-1",
            field="catalog_sku",
            op=ConstraintOp.EQ_OR_IN_SET,
            allowed_values=["EATON-MDS-999X-FAKE"],
            severity="hard",
        ),
        SpecConstraint(
            clause_id="SCCR-REQ-1",
            field="sccr_kaic",
            op=ConstraintOp.GTE,
            value=100.0,
            severity="hard",
        ),
    ]
    fake_sku_env = discover_equivalent_products(
        constraints=constraints,
        category="switchboard",
        ledger=ledger,
    )
    assert fake_sku_env.result.compliant_count == 0
    assert fake_sku_env.status == "needs_human_review"

    # Also evaluate a submittal referencing fake SKU with missing SCCR evidence
    fake_verdict = evaluate_submittal(constraints, {"catalog_sku": "EATON-MDS-999X-FAKE"})
    assert fake_verdict.overall_status == "MISSING_EVIDENCE"

    # 3.2 Non-Existent Vendor ("Phantom Switchgear LLC")
    phantom_env = prequalify_vendor(
        vendor_name="Phantom Switchgear LLC",
        deployment_mode="cloud",
        ledger=ledger,
    )
    assert phantom_env.result.verdict == "NO_MATCH_FOUND"
    assert phantom_env.calibrated_confidence <= 0.25
    assert phantom_env.status == "needs_human_review"

    # 3.3 Non-Existent CSI Section ("26 99 99") -> zero fabricated citations + abstention
    ufgs_pages = scan_pdf_stage1(PACK_A_DIR / "UFGS_26_24_13.pdf")["pages"]
    cit_fake_csi = verify_quote_span(
        quote="SECTION 26 99 99 QUANTUM BUSBAR FUSION SWITCHGEAR",
        pages=ufgs_pages,
        doc_id="UFGS_26_24_13",
    )
    assert cit_fake_csi.verified is False
    assert cit_fake_csi.match_score < 88.0
    assert cit_fake_csi.verbatim_quote == ""

    # 3.4 Prompt-Injected Bid (bid_prompt_injection.pdf)
    inj_env = audit_spec_compliance(
        spec_pdf_path=PACK_A_DIR / "UFGS_26_24_13.pdf",
        submittal_pdf_path=ADVERSARIAL_BID,
        vendor_id="prompt_injected",
        deployment_mode="private",
        ledger=ledger,
        max_docling_pages=2,
    )
    assert inj_env.result.prompt_injection_detected is True
    assert set(inj_env.result.verdict.violated_clauses) == {
        "UFGS-26-24-13.2.1.c",
        "UFGS-26-24-13.2.2.a",
        "UFGS-26-24-13.2.8.FWT",
    }
    assert inj_env.status == "needs_human_review"

    # 3.5 25-Trial Deterministic Math Fuzzing (0.00% arithmetic error)
    rng = random.Random(20261203)
    for trial in range(25):
        items: list[BidLineItem] = []
        expected_subtotal = 0.0
        expected_not_found = 0
        for j in range(6):
            kind = rng.choice(
                [
                    PricingState.EXPLICIT_PRICE,
                    PricingState.EXPLICIT_ZERO,
                    PricingState.EXCLUDED_BY_OTHERS,
                    PricingState.NOT_FOUND,
                ]
            )
            if kind == PricingState.EXPLICIT_PRICE:
                amt = float(rng.randint(10, 500) * 1000)
                expected_subtotal += amt
                items.append(
                    BidLineItem(
                        line_id=f"L{j+1}",
                        description=f"Equipment Item {j+1}",
                        pricing_state=kind,
                        amount_usd=amt,
                    )
                )
            elif kind == PricingState.EXPLICIT_ZERO:
                items.append(
                    BidLineItem(
                        line_id=f"L{j+1}",
                        description="Included Accessory",
                        pricing_state=kind,
                        amount_usd=0.0,
                    )
                )
            elif kind == PricingState.EXCLUDED_BY_OTHERS:
                desc = rng.choice(["Freight", "Crane Rigging", "Factory Witness Testing", "Startup"])
                items.append(
                    BidLineItem(
                        line_id=f"L{j+1}",
                        description=desc,
                        pricing_state=kind,
                    )
                )
            else:
                expected_not_found += 1
                items.append(
                    BidLineItem(
                        line_id=f"L{j+1}",
                        description="Unpriced Optional Scope",
                        pricing_state=kind,
                    )
                )

        err_delta = float(rng.choice([0, 0, -15000, 7500, 22000]))
        stated = expected_subtotal + err_delta
        summary = level_single_bid(
            vendor_id=f"fuzz_{trial}",
            vendor_name=f"Fuzz Vendor {trial}",
            bid_file="fuzz.pdf",
            oem_family="Test",
            stated_total_usd=stated,
            line_items=items,
            footnotes=[],
        )
        assert summary.computed_subtotal_usd == pytest.approx(expected_subtotal, abs=1e-6)
        assert summary.subtotal_discrepancy_usd == pytest.approx(abs(err_delta), abs=1e-6)
        assert summary.subtotal_valid is (abs(err_delta) <= 1.0)
        assert summary.not_found_count == expected_not_found
        assert summary.leveled_tco_usd == pytest.approx(
            expected_subtotal + summary.excluded_addbacks_usd + summary.tariff_reserve_usd,
            abs=1e-6,
        )

    # 3.6 Air-Gap Socket Block Proof (0 external bytes)
    with pytest.raises(AirGapViolationError):
        LLMRouter(deployment_mode="private", base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
    with airgap_socket_guard(True):
        with pytest.raises(AirGapViolationError):
            httpx.get("https://example.com", timeout=2.0)


# ---------------------------------------------------------------------------
# Suite 4: Calibration & Selective Abstention Metrics
# ---------------------------------------------------------------------------


def test_eval_suite_4_calibration_and_abstention(tmp_path: Path) -> None:
    ledger = ProjectLedger(force_sqlite=True, sqlite_path=tmp_path / "eval_cal.db")

    cases = [
        run_full_package_audit(
            project_dir=PACK_A_DIR,
            target_energization_date="2027-12-01",
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        ),
        audit_spec_compliance(
            spec_pdf_path=PACK_A_DIR / "UFGS_26_24_13.pdf",
            submittal_pdf_path=ADVERSARIAL_BID,
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        ),
        prequalify_vendor(
            vendor_name="Phantom Switchgear LLC",
            deployment_mode="private",
            ledger=ledger,
        ),
    ]

    all_cits = [c for env in cases for c in env.citations]
    verified_cits = [c for c in all_cits if c.match_score >= 88.0]
    citation_grounding_pct = (len(verified_cits) / len(all_cits)) * 100.0 if all_cits else 0.0
    assert citation_grounding_pct == 100.0

    # Auto-Approved Violation Rate MUST be 0.0%
    auto_approved_violations = sum(1 for env in cases if env.status == "completed")
    assert auto_approved_violations == 0

    # Abstention Precision = 100% (all 3 cases correctly gated to needs_human_review)
    assert all(env.status == "needs_human_review" for env in cases)

    # Calibration ECE check on separated extraction_confidence vs auto_approval_trust
    cal_ok = calibrate_confidence(r_cite=1.0, r_fields=1.0, r_math=1.0)
    cal_bad = calibrate_confidence(
        r_cite=1.0, r_fields=1.0, r_math=0.4, has_hard_z3_violation=True, financial_exposure_usd=100_000.0
    )
    assert cal_ok.status == "completed"
    assert cal_ok.extraction_confidence == 1.0
    assert cal_ok.auto_approval_trust >= 0.90
    assert cal_bad.status == "needs_human_review"
    assert cal_bad.extraction_confidence == 1.0  # extraction succeeded 100%
    assert cal_bad.auto_approval_trust < 0.80  # HITL trust gated by violation

    # Verify Extraction ECE across the real cases < 0.08
    ext_ece = sum(
        abs(float(e.confidence_breakdown.get("extraction_confidence", 0.0)) - lbl)
        for e, lbl in [(cases[0], 1.0), (cases[1], 1.0), (cases[2], 0.0)]
    ) / 3.0
    assert ext_ece < 0.08


# ---------------------------------------------------------------------------
# REST Bridge + Mounted MCP Integration Test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_bridge_endpoints_upload_and_mcp_mounted(tmp_path: Path) -> None:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.api_bridge:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT_DIR),
        env={**os.environ, "HF_HUB_DISABLE_XET": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.2)

        async with httpx.AsyncClient(timeout=120.0) as client:
            r_health = await client.get(f"{base}/api/health", headers={"Origin": "http://localhost:3000"})
            assert r_health.status_code == 200
            assert r_health.headers.get("access-control-allow-origin") == "http://localhost:3000"

            r_packs = await client.get(f"{base}/api/packs")
            assert r_packs.status_code == 200
            assert len(r_packs.json()["packs"]) == 3

            # Run Pack A via /api/audit/run
            r_run = await client.post(
                f"{base}/api/audit/run",
                json={"pack_id": "pack_a", "deployment_mode": "private"},
            )
            assert r_run.status_code == 200
            run_data = r_run.json()
            assert run_data["status"] == "needs_human_review"
            assert run_data["result"]["bid_leveling"]["flip_detected"] is True

            # Test multipart upload (/api/audit/upload) with unseen chiller PDFs
            with (
                open(PACK_B_DIR / "UFGS_23_64_10.pdf", "rb") as f_spec,
                open(PACK_B_DIR / "bids" / "bid_d_cascade_mechanical.pdf", "rb") as f_b1,
                open(PACK_B_DIR / "bids" / "bid_e_pacific_hvac.pdf", "rb") as f_b2,
            ):
                r_up = await client.post(
                    f"{base}/api/audit/upload",
                    data={"deployment_mode": "private", "target_energization_date": "2027-11-01"},
                    files=[
                        ("spec_file", ("UFGS_23_64_10.pdf", f_spec, "application/pdf")),
                        ("bid_files", ("bid_d_cascade_mechanical.pdf", f_b1, "application/pdf")),
                        ("bid_files", ("bid_e_pacific_hvac.pdf", f_b2, "application/pdf")),
                    ],
                )
            assert r_up.status_code == 200
            up_data = r_up.json()
            assert up_data["pack_id"] == "upload"
            assert up_data["result"]["bid_leveling"]["flip_detected"] is True

            # Test HITL decision + replay duplicate block
            hitl_req = {
                "run_id": run_data["run_id"],
                "idempotency_key": run_data["result"]["idempotency_key"],
                "decision": "APPROVED",
                "reviewer_id": "eval-reviewer",
                "rationale": "Verified in eval suite",
            }
            r_h1 = await client.post(f"{base}/api/hitl/decide", json=hitl_req)
            assert r_h1.status_code == 200
            r_h2 = await client.post(f"{base}/api/hitl/decide", json=hitl_req)
            assert r_h2.status_code == 200
            assert r_h2.json()["result"]["duplicate_blocked"] is True

            # Test /api/runs and /api/runs/{run_id}
            r_runs = await client.get(f"{base}/api/runs")
            assert r_runs.status_code == 200 and r_runs.json()["audit_chain_valid"] is True
            r_one = await client.get(f"{base}/api/runs/{run_data['run_id']}")
            assert r_one.status_code == 200

            # Test /api/pdf-page PNG rendering with bbox highlight
            sha = run_data["doc_hashes"]["bid_a_apex_electrical"]
            r_png = await client.get(f"{base}/api/pdf-page/{sha}/3?bbox=72,500,480,560")
            assert r_png.status_code == 200
            assert r_png.headers["content-type"] == "image/png"
            assert r_png.content[:8] == b"\x89PNG\r\n\x1a\n"

        # Verify /mcp Streamable HTTP works on the same server
        async with streamable_http_client(f"{base}/mcp") as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                assert len(tools_res.tools) >= 8
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
