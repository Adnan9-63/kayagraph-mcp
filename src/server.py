"""KayaGraph MCP v2 server supporting stdio and Stateless Streamable HTTP (/mcp)."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import argparse
import sys
import time
import uuid
from functools import lru_cache
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from src.engines.grounding import NLI_ONNX_FILENAME, get_nli_verifier, verify_grounded_claim
from src.engines.z3_compiler import discover_equivalents, evaluate_submittal
from src.ledger import ProjectLedger
from src.schemas import (
    AmberEnvelope,
    ComplianceVerdict,
    EquivalentCandidate,
    SpecConstraint,
    SubmittalFact,
    Telemetry,
    VerifiedCitation,
    compute_audit_hash,
)

mcp = MCPServer("KayaGraphMCP")


class HealthStatus(BaseModel):
    """Health & deterministic engine readiness report."""

    service: str = "KayaGraphMCP"
    status: str = "ok"
    python_version: str
    hf_hub_disable_xet: str
    ledger_backend: str
    audit_chain_valid: bool
    audit_chain_entries: int
    onnx_model_file: str | None = None
    z3_ready: bool = True


class EquivalentDiscoveryResult(BaseModel):
    """Inverse Z3 catalog ranking output."""

    total_candidates: int
    compliant_count: int
    candidates: list[EquivalentCandidate] = Field(default_factory=list)


@lru_cache(maxsize=1)
def get_ledger() -> ProjectLedger:
    """Return cached ProjectLedger (PostgreSQL 16 when reachable, SQLite fallback)."""
    return ProjectLedger()


def _build_envelope(
    *,
    tool_name: str,
    status: str,
    calibrated_confidence: float,
    confidence_breakdown: dict[str, float],
    result: Any,
    latency_ms: float,
    human_handoff_reason: str | None = None,
    citations: list[VerifiedCitation] | None = None,
    model_name: str = "deterministic-z3-onnx",
    project_id: str | None = None,
) -> AmberEnvelope[Any]:
    run_id = str(uuid.uuid4())
    cits = citations or []
    audit_payload = {
        "tool_name": tool_name,
        "run_id": run_id,
        "status": status,
        "calibrated_confidence": calibrated_confidence,
        "result": result.model_dump(mode="json") if isinstance(result, BaseModel) else result,
        "citations": [c.model_dump(mode="json") for c in cits],
    }
    envelope = AmberEnvelope(
        tool_name=tool_name,
        run_id=run_id,
        status=status,
        calibrated_confidence=round(max(0.0, min(1.0, calibrated_confidence)), 4),
        confidence_breakdown=confidence_breakdown,
        human_handoff_reason=human_handoff_reason,
        result=result,
        citations=cits,
        audit_hash=compute_audit_hash(audit_payload),
        telemetry=Telemetry(
            mode="deterministic",
            model=model_name,
            tokens_in=0,
            tokens_out=0,
            latency_ms=round(latency_ms, 2),
            cost_usd=0.0,
        ),
    )
    get_ledger().record_run(envelope, project_id=project_id)
    return envelope


@mcp.tool(
    description="Check KayaGraph MCP deterministic engine readiness, ledger backend, and hash-chain integrity.",
    structured_output=True,
)
def health_check(include_onnx_check: bool = False) -> AmberEnvelope[HealthStatus]:
    t0 = time.perf_counter()
    ledger = get_ledger()
    chain_valid, chain_count = ledger.verify_audit_chain()

    onnx_file: str | None = None
    if include_onnx_check:
        verifier = get_nli_verifier()
        onnx_file = verifier.onnx_path.name
    else:
        onnx_file = NLI_ONNX_FILENAME

    payload = HealthStatus(
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        hf_hub_disable_xet=os.environ.get("HF_HUB_DISABLE_XET", "0"),
        ledger_backend=ledger.backend,
        audit_chain_valid=chain_valid,
        audit_chain_entries=chain_count,
        onnx_model_file=onnx_file,
        z3_ready=True,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    return _build_envelope(
        tool_name="health_check",
        status="completed" if chain_valid else "needs_human_review",
        calibrated_confidence=1.0 if chain_valid else 0.5,
        confidence_breakdown={"ledger_chain": 1.0 if chain_valid else 0.0, "z3_solver": 1.0},
        human_handoff_reason=None if chain_valid else "Audit hash chain verification failed",
        result=payload,
        latency_ms=latency_ms,
        model_name="deterministic-health",
    )


@mcp.tool(
    description="Run forward Z3 SMT compliance audit over normalized submittal facts and spec constraints.",
    structured_output=True,
)
def evaluate_spec_compliance(
    constraints: list[SpecConstraint],
    submittal_facts: list[SubmittalFact] | dict[str, Any],
    project_id: str | None = None,
) -> AmberEnvelope[ComplianceVerdict]:
    t0 = time.perf_counter()
    verdict = evaluate_submittal(constraints, submittal_facts)
    total = max(verdict.total_constraints, 1)
    satisfied_ratio = len(verdict.satisfied_clauses) / total
    evidence_ratio = (total - len(verdict.missing_evidence_clauses)) / total

    if verdict.overall_status == "COMPLIANT":
        env_status = "completed"
        handoff_reason = None
    elif verdict.overall_status == "DEVIATION":
        env_status = "flagged_mismatch"
        handoff_reason = (
            f"Violated clauses: {', '.join(verdict.violated_clauses)}"
            + (
                f"; missing fields: {', '.join(verdict.missing_fields)}"
                if verdict.missing_fields
                else ""
            )
        )
    else:
        env_status = "needs_human_review"
        handoff_reason = f"Missing submittal evidence for fields: {', '.join(verdict.missing_fields)}"

    latency_ms = (time.perf_counter() - t0) * 1000.0
    return _build_envelope(
        tool_name="evaluate_spec_compliance",
        status=env_status,
        calibrated_confidence=round(0.5 * satisfied_ratio + 0.5 * evidence_ratio, 4),
        confidence_breakdown={
            "z3_satisfaction": round(satisfied_ratio, 4),
            "evidence_completeness": round(evidence_ratio, 4),
        },
        human_handoff_reason=handoff_reason,
        result=verdict,
        latency_ms=latency_ms,
        model_name="z3-solver-5.4.1.0",
        project_id=project_id,
    )


@mcp.tool(
    description="Run inverse Z3 equivalent discovery over OEM catalog entries.",
    structured_output=True,
)
def discover_oem_equivalents(
    constraints: list[SpecConstraint],
    oem_catalog: list[dict[str, Any]],
    project_id: str | None = None,
) -> AmberEnvelope[EquivalentDiscoveryResult]:
    t0 = time.perf_counter()
    ranked = discover_equivalents(constraints, oem_catalog)
    compliant_count = sum(1 for c in ranked if c.all_hard_compliant)
    result = EquivalentDiscoveryResult(
        total_candidates=len(ranked),
        compliant_count=compliant_count,
        candidates=ranked,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    conf = 1.0 if compliant_count > 0 else 0.65
    return _build_envelope(
        tool_name="discover_oem_equivalents",
        status="completed" if compliant_count > 0 else "needs_human_review",
        calibrated_confidence=conf,
        confidence_breakdown={"hard_compliant_found": 1.0 if compliant_count > 0 else 0.0},
        human_handoff_reason=None if compliant_count > 0 else "No OEM catalog candidate satisfies 100% of hard constraints",
        result=result,
        latency_ms=latency_ms,
        model_name="z3-solver-5.4.1.0",
        project_id=project_id,
    )


@mcp.tool(
    description="Verify a claim and cited quote against parsed document pages using RapidFuzz + ONNX quint8 AVX2 NLI.",
    structured_output=True,
)
def verify_claim_grounding(
    claim_text: str,
    cited_quote: str,
    doc_id: str,
    pages: list[dict[str, Any]],
    preferred_page: int | None = None,
) -> AmberEnvelope[VerifiedCitation]:
    t0 = time.perf_counter()
    citation = verify_grounded_claim(
        claim_text=claim_text,
        cited_quote=cited_quote,
        pages=pages,
        doc_id=doc_id,
        preferred_page=preferred_page,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    quote_conf = round(citation.match_score / 100.0, 4)
    nli_entail = float((citation.nli_scores or {}).get("entailment", 0.0))
    calibrated = round(0.5 * quote_conf + 0.5 * nli_entail, 4) if citation.match_score >= 88.0 else quote_conf

    return _build_envelope(
        tool_name="verify_claim_grounding",
        status="completed" if citation.verified else "flagged_mismatch",
        calibrated_confidence=calibrated,
        confidence_breakdown={"quote_match": quote_conf, "nli_entailment": round(nli_entail, 4)},
        human_handoff_reason=None if citation.verified else "Citation failed quote span match or ONNX NLI entailment check",
        result=citation,
        citations=[citation] if citation.verified else [],
        latency_ms=latency_ms,
        model_name="onnx-nli-deberta-v3-small-quint8-avx2",
    )


def create_http_app():
    """Return Starlette ASGI app configured for Stateless Streamable HTTP (/mcp)."""
    return mcp.streamable_http_app(stateless_http=True, json_response=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run KayaGraph MCP v2 Server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.getenv("MCP_TRANSPORT", "stdio"),
    )
    parser.add_argument("--host", default=os.getenv("MCP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8000")))
    args = parser.parse_args()

    if args.transport == "http":
        uvicorn.run(create_http_app(), host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
