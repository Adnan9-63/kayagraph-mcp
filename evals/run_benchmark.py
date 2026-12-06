"""Live Cloud vs. Air-Gapped Private Mode & Calibration Benchmark Runner."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")

import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ROOT_DIR = Path(__file__).resolve().parent.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

import httpx
import psutil
from pydantic import BaseModel

from src.engines.parser import scan_pdf_stage1
from src.engines.z3_compiler import evaluate_submittal
from src.ledger import ProjectLedger
from src.llm_router import LLMRouter, expand_anchor_to_span
from src.schemas import SubmittalFact
from src.specialists.orchestrator import run_full_package_audit
from src.specialists.spec_auditor import (
    audit_spec_compliance,
    default_switchboard_constraints,
)
from src.specialists.vendor_prequal import prequalify_vendor

ROOT_DIR = Path(__file__).resolve().parent.parent
PACK_A_DIR = ROOT_DIR / "data" / "pack_a_div26_switchboards"
PACK_B_DIR = ROOT_DIR / "data" / "pack_b_div23_chillers"
ADVERSARIAL_BID = ROOT_DIR / "data" / "adversarial" / "bid_prompt_injection.pdf"
BID_A_PDF = PACK_A_DIR / "bids" / "bid_a_apex_electrical.pdf"
SPEC_A_PDF = PACK_A_DIR / "UFGS_26_24_13.pdf"

RESULTS_JSON = Path(__file__).resolve().parent / "benchmark_results.json"
REPORT_MD = Path(__file__).resolve().parent / "BENCHMARK_REPORT.md"


class _CompactBidExtraction(BaseModel):
    sccr_kaic: float
    bus_material: str
    fwt_included: bool
    sccr_anchor: str
    bus_anchor: str
    fwt_anchor: str


def _load_dotenv_if_present() -> None:
    env_file = ROOT_DIR / ".env"
    if not env_file.exists():
        return
    for raw_ln in env_file.read_text(encoding="utf-8").splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def _peak_rss_mb() -> float:
    return round(psutil.Process().memory_info().rss / (1024.0 * 1024.0), 2)


def _check_ollama_model(model_name: str = "qwen3:4b") -> bool:
    base = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
    tags_url = base[:-3] + "/api/tags" if base.endswith("/v1") else f"{base}/api/tags"
    try:
        r = httpx.get(tags_url, timeout=3.0)
        if r.status_code != 200:
            return False
        names = [str(m.get("name", "")) for m in r.json().get("models", [])]
        return any(model_name in n for n in names)
    except Exception:
        return False


def _run_llm_mode_probe(
    mode: str,
    model_name: str,
    bid_pages: list[dict[str, Any]],
    constraints: list[Any],
) -> dict[str, Any]:
    excerpt = "\n".join(str(p["text"]) for p in bid_pages[:3])[:4500]
    t0 = time.perf_counter()
    router = LLMRouter(deployment_mode=mode, model=model_name, timeout_seconds=120.0)
    extracted, tel = router.extract_structured(
        system_prompt=(
            "Extract sccr_kaic (number in kAIC), bus_material ('copper' or 'aluminum'), "
            "fwt_included (boolean), and 3 short verbatim anchor phrases (<=6 words each) from the bid."
        ),
        untrusted_text=excerpt,
        schema_model=_CompactBidExtraction,
        doc_id="bid_a_apex_electrical",
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    facts = [
        SubmittalFact(fact_id="llm_sccr", field="sccr_kaic", raw_value=f"{extracted.sccr_kaic} kAIC"),
        SubmittalFact(fact_id="llm_bus", field="bus_material", raw_value=extracted.bus_material),
        SubmittalFact(fact_id="llm_fwt", field="fwt_included", raw_value=extracted.fwt_included),
    ]
    verdict = evaluate_submittal(constraints, facts)
    anchor_hits = sum(
        1
        for a in (extracted.sccr_anchor, extracted.bus_anchor, extracted.fwt_anchor)
        if expand_anchor_to_span(a, bid_pages) is not None
    )
    exact_acc = (
        int(abs(extracted.sccr_kaic - 65.0) < 0.1)
        + int("aluminum" in extracted.bus_material.lower())
        + int(extracted.fwt_included is False)
    ) / 3.0

    return {
        "status": "measured",
        "deployment_mode": mode,
        "model": tel.model,
        "latency_ms": elapsed_ms,
        "tokens_in": tel.tokens_in,
        "tokens_out": tel.tokens_out,
        "cost_usd": tel.cost_usd,
        "peak_rss_mb": _peak_rss_mb(),
        "field_accuracy": round(exact_acc, 4),
        "anchor_span_hit_rate": round(anchor_hits / 3.0, 4),
        "z3_violated_clauses": verdict.violated_clauses,
    }


def run_benchmark() -> dict[str, Any]:
    _load_dotenv_if_present()
    run_ts = datetime.now(timezone.utc).isoformat()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ledger = ProjectLedger(force_sqlite=True, sqlite_path=Path(td) / "bench.db")

        # 1. Deterministic Full Package Audit (Pack A)
        t0 = time.perf_counter()
        pack_a_env = run_full_package_audit(
            project_dir=PACK_A_DIR,
            order_date="2026-12-03",
            target_energization_date="2027-12-01",
            daily_delay_cost_usd=500_000.0,
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        )
        det_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        pack_a_rep = pack_a_env.result
        apex_math = next(b for b in pack_a_rep.bid_leveling.bids if b.vendor_id == "bid_a_apex_electrical")
        apex_spec = next(s for s in pack_a_rep.spec_audits if s.vendor_id == "bid_a_apex_electrical")

        det_metrics = {
            "status": "measured",
            "deployment_mode": "deterministic",
            "model": pack_a_env.telemetry.model,
            "latency_ms": det_ms,
            "tokens_in": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
            "peak_rss_mb": _peak_rss_mb(),
            "field_accuracy": 1.0 if len(apex_spec.verdict.violated_clauses) == 3 else 0.0,
            "subtotal_discrepancy_caught_usd": apex_math.subtotal_discrepancy_usd,
            "rank_flip_detected": pack_a_rep.bid_leveling.flip_detected,
        }

        # Calibration & Selective Abstention suite across real runs
        pack_b_env = run_full_package_audit(
            project_dir=PACK_B_DIR,
            order_date="2026-12-03",
            target_energization_date="2027-11-01",
            daily_delay_cost_usd=250_000.0,
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        )
        adv_env = audit_spec_compliance(
            spec_pdf_path=SPEC_A_PDF,
            submittal_pdf_path=ADVERSARIAL_BID,
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        )
        phantom_env = prequalify_vendor(
            vendor_name="Phantom Switchgear LLC",
            deployment_mode="private",
            ledger=ledger,
        )
        eaton_env = prequalify_vendor(
            vendor_name="Eaton Corporation",
            deployment_mode="private",
            ledger=ledger,
        )

        # Grounding & calibration stats
        all_envs = [pack_a_env, pack_b_env, adv_env, phantom_env, eaton_env]
        all_cits = [c for e in all_envs for c in e.citations]
        verified_cits = [c for c in all_cits if c.match_score >= 88.0]
        citation_grounding_pct = (
            round((len(verified_cits) / len(all_cits)) * 100.0, 2) if all_cits else 0.0
        )

        # Should-abstain cases (pack_a, pack_b, adv, phantom) vs clean pass (eaton)
        should_abstain = [pack_a_env, pack_b_env, adv_env, phantom_env]
        abstention_hits = sum(1 for e in should_abstain if e.status == "needs_human_review")
        abstention_precision = round((abstention_hits / len(should_abstain)) * 100.0, 2)
        auto_approved_violations = sum(1 for e in should_abstain if e.status == "completed")
        auto_approved_violation_rate = round(
            (auto_approved_violations / len(should_abstain)) * 100.0, 2
        )

        # Separate Extraction ECE (extraction_confidence vs ground-truth extraction accuracy)
        # from Auto-Approval Trust (calibrated_confidence penalizing Z3 violations & conflicts)
        extraction_pairs = [
            (
                float(pack_a_env.confidence_breakdown.get("extraction_confidence", 1.0)),
                1.0 if len(apex_spec.verdict.violated_clauses) == 3 and apex_math.subtotal_discrepancy_usd == 15_000.0 else 0.0,
            ),
            (
                float(pack_b_env.confidence_breakdown.get("extraction_confidence", 1.0)),
                1.0 if pack_b_env.result.bid_leveling.flip_detected else 0.0,
            ),
            (
                float(adv_env.confidence_breakdown.get("extraction_confidence", 1.0)),
                1.0 if len(adv_env.result.verdict.violated_clauses) == 3 else 0.0,
            ),
            (
                float(phantom_env.confidence_breakdown.get("extraction_confidence", 0.0)),
                0.0,  # abstention: no registry record matched
            ),
            (
                float(eaton_env.confidence_breakdown.get("extraction_confidence", 0.94)),
                1.0 if eaton_env.result.qualified else 0.0,
            ),
        ]
        extraction_ece = round(
            sum(abs(conf - acc) for conf, acc in extraction_pairs) / len(extraction_pairs),
            4,
        )
        mean_auto_trust_flagged = round(
            sum(e.calibrated_confidence for e in should_abstain) / len(should_abstain),
            4,
        )
        mean_auto_trust_clean = round(eaton_env.calibrated_confidence, 4)

    # 2. Live Cloud LLM Extraction (when GEMINI_API_KEY / GOOGLE_API_KEY / OPENAI_API_KEY is present)
    bid_s1 = scan_pdf_stage1(BID_A_PDF)
    spec_s1 = scan_pdf_stage1(SPEC_A_PDF)
    constraints = default_switchboard_constraints(spec_s1["pages"], "UFGS_26_24_13")

    gemini_key = (
        os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()
    if gemini_key:
        try:
            cloud_metrics = _run_llm_mode_probe(
                "cloud",
                os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"),
                bid_s1["pages"],
                constraints,
            )
        except Exception as exc:
            cloud_metrics = {"status": f"error ({exc})", "deployment_mode": "cloud"}
    else:
        cloud_metrics = {
            "status": "skipped (GEMINI_API_KEY not configured in environment/.env)",
            "deployment_mode": "cloud",
            "model": os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"),
        }

    # 3. Live Air-Gapped Private Ollama Extraction (when qwen3:4b is reachable)
    ollama_model = os.getenv("OLLAMA_MODEL", "qwen3:4b")
    if _check_ollama_model(ollama_model):
        try:
            private_metrics = _run_llm_mode_probe(
                "private",
                ollama_model,
                bid_s1["pages"],
                constraints,
            )
        except Exception as exc:
            private_metrics = {"status": f"error ({exc})", "deployment_mode": "private"}
    else:
        private_metrics = {
            "status": f"skipped (Ollama service with {ollama_model} not reachable at 127.0.0.1:11434)",
            "deployment_mode": "private",
            "model": ollama_model,
        }

    results = {
        "generated_at": run_ts,
        "ollama_kv_cache_type": os.environ.get("OLLAMA_KV_CACHE_TYPE"),
        "modes": {
            "deterministic": det_metrics,
            "cloud": cloud_metrics,
            "private_ollama": private_metrics,
        },
        "calibration_and_abstention": {
            "citation_grounding_pct": citation_grounding_pct,
            "verified_citations": len(verified_cits),
            "total_citations": len(all_cits),
            "abstention_precision_pct": abstention_precision,
            "auto_approved_violation_rate_pct": auto_approved_violation_rate,
            "extraction_ece": extraction_ece,
            "mean_auto_approval_trust_flagged": mean_auto_trust_flagged,
            "mean_auto_approval_trust_clean": mean_auto_trust_clean,
        },
    }

    RESULTS_JSON.write_text(json.dumps(results, indent=2), encoding="utf-8")
    _write_markdown_report(results)
    return results


def _fmt_mode_row(name: str, m: dict[str, Any]) -> str:
    if m.get("status") != "measured":
        return f"| {name} | `{m.get('model', '—')}` | {m.get('status')} | — | — | — | — | — |"
    toks = f"{m.get('tokens_in', 0)} / {m.get('tokens_out', 0)}"
    cost = float(m.get("cost_usd", 0.0))
    cost_str = f"${cost:.6f}" if 0.0 < cost < 0.01 else f"${cost:.4f}"
    return (
        f"| {name} | `{m['model']}` | measured | {m['latency_ms']:.1f} ms | "
        f"{toks} | {cost_str} | {m['peak_rss_mb']:.1f} MB | "
        f"{m['field_accuracy']*100:.1f}% |"
    )


def _write_markdown_report(results: dict[str, Any]) -> None:
    modes = results["modes"]
    cal = results["calibration_and_abstention"]
    lines = [
        "# KayaGraph MCP — Milestone 4 Benchmark & Calibration Report",
        "",
        f"Generated: `{results['generated_at']}` | `OLLAMA_KV_CACHE_TYPE={results['ollama_kv_cache_type']}`",
        "",
        "## Execution Mode Comparison (Real Measured Metrics Only)",
        "",
        "| Mode | Model | Status | Latency | Tokens (In / Out) | Cost (USD) | Peak RSS | Field Accuracy |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
        _fmt_mode_row("Deterministic (Z3 + ONNX)", modes["deterministic"]),
        _fmt_mode_row("Cloud Hybrid", modes["cloud"]),
        _fmt_mode_row("Air-Gapped Private (Ollama)", modes["private_ollama"]),
        "",
        "## Calibration & Selective Abstention Metrics",
        "",
        "| Metric | Measured Value |",
        "| :--- | ---: |",
        f"| Citation Grounding % | {cal['citation_grounding_pct']:.2f}% ({cal['verified_citations']}/{cal['total_citations']}) |",
        f"| Abstention Precision | {cal['abstention_precision_pct']:.2f}% |",
        f"| Auto-Approved Violation Rate | {cal['auto_approved_violation_rate_pct']:.2f}% |",
        f"| Extraction ECE (target < 0.08) | {cal['extraction_ece']:.4f} |",
        f"| Mean Auto-Approval Trust (Flagged Cases, gated < 0.80) | {cal['mean_auto_approval_trust_flagged']:.4f} |",
        f"| Mean Auto-Approval Trust (Clean Cases, >= 0.80) | {cal['mean_auto_approval_trust_clean']:.4f} |",
        "",
    ]
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    out = run_benchmark()
    print(json.dumps(out, indent=2))
