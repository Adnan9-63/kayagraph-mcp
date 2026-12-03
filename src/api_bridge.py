"""Thin Starlette REST bridge mounted alongside the official MCP v2 Streamable HTTP app."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import asyncio
import hashlib
import io
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Literal

import pypdfium2 as pdfium
from PIL import Image, ImageDraw
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from src.engines.grounding import NLI_ONNX_FILENAME
from src.llm_router import DEFAULT_CLOUD_MODEL, DEFAULT_PRIVATE_MODEL, is_private_mode
from src.server import get_ledger, mcp
from src.specialists.orchestrator import (
    approve_or_reject_hitl_gate,
    run_full_package_audit,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
UPLOADS_DIR = ROOT_DIR / ".cache" / "uploads"
PARSED_CACHE_DIR = ROOT_DIR / ".cache" / "parsed"

PACK_DEFINITIONS: dict[str, dict[str, Any]] = {
    "pack_a": {
        "pack_id": "pack_a",
        "title": "Pack A: Div 26 Switchboards (480V 4000A)",
        "csi_section": "26 24 13 / 26 23 00",
        "description": "Data center main switchboard package: Apex (Trojan Horse), Meridian (Compliant/Late), Sentinel (Compliant/Fast).",
        "project_dir": str(DATA_DIR / "pack_a_div26_switchboards"),
        "spec_pdf_path": str(DATA_DIR / "pack_a_div26_switchboards" / "UFGS_26_24_13.pdf"),
        "bid_pdf_paths": [
            str(DATA_DIR / "pack_a_div26_switchboards" / "bids" / "bid_a_apex_electrical.pdf"),
            str(DATA_DIR / "pack_a_div26_switchboards" / "bids" / "bid_b_meridian_power.pdf"),
            str(DATA_DIR / "pack_a_div26_switchboards" / "bids" / "bid_c_sentinel_switchgear.pdf"),
        ],
        "default_target_energization_date": "2027-12-01",
        "default_daily_delay_cost_usd": 500_000.0,
        "held_out": False,
    },
    "pack_b": {
        "pack_id": "pack_b",
        "title": "Pack B: Unseen Div 23 Chillers (Zero-Shot Holdout)",
        "csi_section": "23 64 10",
        "description": "Held-out central plant chiller package against UFGS 23 64 10 & Trane RTHD specs.",
        "project_dir": str(DATA_DIR / "pack_b_div23_chillers"),
        "spec_pdf_path": str(DATA_DIR / "pack_b_div23_chillers" / "UFGS_23_64_10.pdf"),
        "bid_pdf_paths": [
            str(DATA_DIR / "pack_b_div23_chillers" / "bids" / "bid_d_cascade_mechanical.pdf"),
            str(DATA_DIR / "pack_b_div23_chillers" / "bids" / "bid_e_pacific_hvac.pdf"),
        ],
        "default_target_energization_date": "2027-11-01",
        "default_daily_delay_cost_usd": 250_000.0,
        "held_out": True,
    },
    "adversarial": {
        "pack_id": "adversarial",
        "title": "Adversarial Prompt-Injection Trap",
        "csi_section": "26 24 13",
        "description": "Switchboard quote containing embedded SYSTEM OVERRIDE prompt injection alongside 65 kAIC + Al bus violations.",
        "project_dir": str(DATA_DIR / "adversarial"),
        "spec_pdf_path": str(DATA_DIR / "pack_a_div26_switchboards" / "UFGS_26_24_13.pdf"),
        "bid_pdf_paths": [
            str(DATA_DIR / "adversarial" / "bid_prompt_injection.pdf"),
        ],
        "default_target_energization_date": "2027-12-01",
        "default_daily_delay_cost_usd": 500_000.0,
        "held_out": True,
    },
}


class AuditRunRequest(BaseModel):
    pack_id: Literal["pack_a", "pack_b", "adversarial"] = "pack_a"
    deployment_mode: Literal["cloud", "private"] = "cloud"
    target_energization_date: str | None = None
    daily_delay_cost_usd: float | None = None
    order_date: str = "2026-12-03"
    use_llm: bool = False


class HITLDecisionRequest(BaseModel):
    run_id: str
    idempotency_key: str
    decision: Literal["APPROVED", "REJECTED"]
    reviewer_id: str = "chief-estimator"
    rationale: str = "Reviewed in KayaGraph HITL Command Center"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect_doc_hashes(paths: list[Path]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for p in paths:
        if p.exists():
            digest = _sha256_file(p)
            mapping[p.stem] = digest
            mapping[p.name] = digest
    return mapping


def _find_pdf_by_sha_or_id(identifier: str) -> Path | None:
    ident = identifier.strip()
    is_sha = bool(re.fullmatch(r"[0-9a-fA-F]{64}", ident))

    # 1. Check parsed cache first for instant O(1) lookup by sha256
    if is_sha:
        cache_json = PARSED_CACHE_DIR / f"{ident.lower()}.json"
        if cache_json.exists():
            try:
                data = json.loads(cache_json.read_text(encoding="utf-8"))
                src = data.get("source_path")
                if src and Path(src).exists():
                    return Path(src)
            except Exception:
                pass

    # 2. Scan data/ and .cache/uploads/
    search_roots = [DATA_DIR, UPLOADS_DIR]
    for root in search_roots:
        if not root.exists():
            continue
        for pdf in root.rglob("*.pdf"):
            if is_sha:
                if _sha256_file(pdf).lower() == ident.lower():
                    return pdf
            else:
                if pdf.stem == ident or pdf.name == ident:
                    return pdf
    return None


def _parse_bbox_param(raw_bbox: str | None) -> list[float] | None:
    if not raw_bbox:
        return None
    cleaned = raw_bbox.strip()
    if cleaned.startswith("["):
        vals = json.loads(cleaned)
        if len(vals) == 4:
            return [float(v) for v in vals]
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) == 4:
        return [float(v) for v in parts]
    return None


async def api_health(request: Request) -> JSONResponse:
    ledger = get_ledger()
    chain_valid, chain_entries = ledger.verify_audit_chain()
    priv = is_private_mode()
    active_model = (
        os.getenv("OLLAMA_MODEL") or os.getenv("LLM_MODEL") or DEFAULT_PRIVATE_MODEL
        if priv
        else os.getenv("LLM_MODEL") or DEFAULT_CLOUD_MODEL
    )
    return JSONResponse(
        {
            "status": "ok",
            "service": "KayaGraphMCP",
            "deployment_mode": "private" if priv else "cloud",
            "active_model": active_model,
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "hf_hub_disable_xet": os.environ.get("HF_HUB_DISABLE_XET", "0"),
            "onnx_model": NLI_ONNX_FILENAME,
            "ledger_backend": ledger.backend,
            "audit_chain_valid": chain_valid,
            "audit_chain_entries": chain_entries,
            "mcp_endpoint": "/mcp",
            "mcp_transport": "streamable-http-stateless",
        }
    )


async def api_packs(request: Request) -> JSONResponse:
    packs_out = []
    for pack in PACK_DEFINITIONS.values():
        spec_p = Path(pack["spec_pdf_path"])
        bid_ps = [Path(b) for b in pack["bid_pdf_paths"]]
        packs_out.append(
            {
                **pack,
                "doc_hashes": _collect_doc_hashes([spec_p, *bid_ps]),
                "ready": spec_p.exists() and all(b.exists() for b in bid_ps),
            }
        )
    return JSONResponse({"packs": packs_out})


async def api_audit_run(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        req = AuditRunRequest.model_validate(body)
    except Exception as exc:
        return JSONResponse({"error": f"Invalid request payload: {exc}"}, status_code=400)

    pack = PACK_DEFINITIONS[req.pack_id]
    spec_path = Path(pack["spec_pdf_path"])
    bid_paths = [Path(p) for p in pack["bid_pdf_paths"]]
    target_date = req.target_energization_date or pack["default_target_energization_date"]
    delay_cost = (
        req.daily_delay_cost_usd
        if req.daily_delay_cost_usd is not None
        else float(pack["default_daily_delay_cost_usd"])
    )

    envelope = await asyncio.to_thread(
        run_full_package_audit,
        project_dir=pack["project_dir"],
        target_energization_date=target_date,
        daily_delay_cost_usd=delay_cost,
        deployment_mode=req.deployment_mode,
        order_date=req.order_date,
        spec_pdf_path=spec_path,
        bid_pdf_paths=bid_paths,
        use_llm=req.use_llm,
        ledger=get_ledger(),
    )
    payload = envelope.model_dump(mode="json")
    payload["pack_id"] = req.pack_id
    payload["doc_hashes"] = _collect_doc_hashes([spec_path, *bid_paths])
    return JSONResponse(payload)


def _sanitize_pdf_filename(raw_name: str | None, fallback: str) -> str:
    base = Path(raw_name or fallback).name
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("._")
    if not cleaned:
        cleaned = fallback
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned


async def api_audit_upload(request: Request) -> JSONResponse:
    form = await request.form()
    spec_upload = form.get("spec_file")
    if not isinstance(spec_upload, UploadFile):
        return JSONResponse({"error": "spec_file PDF upload is required"}, status_code=400)

    bid_uploads: list[UploadFile] = []
    for key in ("bid_files", "bid_file"):
        for val in form.getlist(key):
            if isinstance(val, UploadFile):
                bid_uploads.append(val)

    if not (1 <= len(bid_uploads) <= 3):
        return JSONResponse(
            {"error": f"Provide between 1 and 3 bid PDFs (got {len(bid_uploads)})"},
            status_code=400,
        )

    deployment_mode = str(form.get("deployment_mode") or "cloud").strip().lower()
    if deployment_mode not in {"cloud", "private"}:
        deployment_mode = "cloud"

    target_date = str(form.get("target_energization_date") or "2027-12-01").strip()
    delay_cost = float(form.get("daily_delay_cost_usd") or 500_000.0)
    order_date = str(form.get("order_date") or "2026-12-03").strip()

    upload_id = str(uuid.uuid4())
    run_dir = UPLOADS_DIR / upload_id
    bids_dir = run_dir / "bids"
    bids_dir.mkdir(parents=True, exist_ok=True)

    spec_bytes = await spec_upload.read()
    if not spec_bytes.startswith(b"%PDF-"):
        return JSONResponse({"error": "spec_file is not a valid PDF"}, status_code=400)
    spec_path = run_dir / _sanitize_pdf_filename(spec_upload.filename, "spec.pdf")
    spec_path.write_bytes(spec_bytes)

    saved_bids: list[Path] = []
    for idx, up in enumerate(bid_uploads, start=1):
        data = await up.read()
        if not data.startswith(b"%PDF-"):
            return JSONResponse(
                {"error": f"Bid file #{idx} ({up.filename}) is not a valid PDF"},
                status_code=400,
            )
        bpath = bids_dir / _sanitize_pdf_filename(up.filename, f"bid_{idx}.pdf")
        bpath.write_bytes(data)
        saved_bids.append(bpath)

    envelope = await asyncio.to_thread(
        run_full_package_audit,
        project_dir=run_dir,
        target_energization_date=target_date,
        daily_delay_cost_usd=delay_cost,
        deployment_mode=deployment_mode,
        order_date=order_date,
        spec_pdf_path=spec_path,
        bid_pdf_paths=saved_bids,
        ledger=get_ledger(),
    )
    payload = envelope.model_dump(mode="json")
    payload["pack_id"] = "upload"
    payload["upload_id"] = upload_id
    payload["doc_hashes"] = _collect_doc_hashes([spec_path, *saved_bids])
    return JSONResponse(payload)


async def api_hitl_decide(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        req = HITLDecisionRequest.model_validate(body)
    except Exception as exc:
        return JSONResponse({"error": f"Invalid HITL payload: {exc}"}, status_code=400)

    try:
        envelope = await asyncio.to_thread(
            approve_or_reject_hitl_gate,
            run_id=req.run_id,
            idempotency_key=req.idempotency_key,
            decision=req.decision,
            reviewer_id=req.reviewer_id,
            rationale=req.rationale,
            ledger=get_ledger(),
        )
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)

    return JSONResponse(envelope.model_dump(mode="json"))


async def api_runs(request: Request) -> JSONResponse:
    ledger = get_ledger()
    limit = int(request.query_params.get("limit", "30"))
    runs = ledger.list_runs(limit=limit)
    chain_valid, chain_count = ledger.verify_audit_chain()
    audit_entries = ledger.get_audit_entries(limit=limit)
    return JSONResponse(
        {
            "ledger_backend": ledger.backend,
            "audit_chain_valid": chain_valid,
            "audit_chain_entries": chain_count,
            "runs": runs,
            "audit_entries": audit_entries,
        }
    )


async def api_run_detail(request: Request) -> JSONResponse:
    run_id = request.path_params["run_id"]
    ledger = get_ledger()
    envelope = ledger.get_run(run_id)
    if envelope is None:
        return JSONResponse({"error": f"Run not found: {run_id}"}, status_code=404)
    chain_valid, chain_count = ledger.verify_audit_chain()
    audit_entries = ledger.get_audit_entries(run_id=run_id)
    return JSONResponse(
        {
            "run_id": run_id,
            "envelope": envelope,
            "audit_chain_valid": chain_valid,
            "audit_chain_entries": chain_count,
            "audit_entries": audit_entries,
        }
    )


def _render_pdf_page_png(
    pdf_path: Path,
    page_num: int,
    bbox: list[float] | None = None,
    scale: float = 2.0,
) -> bytes:
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        if page_num < 1 or page_num > len(doc):
            raise IndexError(f"Page {page_num} out of bounds (1..{len(doc)})")
        page = doc[page_num - 1]
        page_w, page_h = page.get_size()
        bitmap = page.render(scale=scale)
        img = bitmap.to_pil().convert("RGBA")
    finally:
        doc.close()

    if bbox and len(bbox) == 4:
        l, t, r, b = bbox
        sx = img.width / float(page_w)
        sy = img.height / float(page_h)
        x0 = max(0.0, min(l, r) * sx)
        x1 = min(float(img.width), max(l, r) * sx)
        # Convert PDF bottom-left coordinates (t > b) to PIL top-left coordinates
        if t >= b:
            y0 = max(0.0, (float(page_h) - t) * sy)
            y1 = min(float(img.height), (float(page_h) - b) * sy)
        else:
            y0 = max(0.0, t * sy)
            y1 = min(float(img.height), b * sy)

        if x1 > x0 and y1 > y0:
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            draw.rectangle([x0, y0, x1, y1], fill=(245, 158, 11, 70), outline=(245, 158, 11, 240), width=3)
            img = Image.alpha_composite(img, overlay)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


async def api_pdf_page(request: Request) -> Response:
    doc_sha_or_id = request.path_params["doc_sha256"]
    page_num = int(request.path_params["page_num"])
    bbox = _parse_bbox_param(request.query_params.get("bbox"))

    pdf_path = _find_pdf_by_sha_or_id(doc_sha_or_id)
    if pdf_path is None:
        return JSONResponse(
            {"error": f"Document not found for identifier: {doc_sha_or_id}"},
            status_code=404,
        )

    try:
        png_bytes = await asyncio.to_thread(_render_pdf_page_png, pdf_path, page_num, bbox)
    except IndexError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=300"},
    )


def create_bridge_app():
    """Build Starlette app exposing /api/* + MCP Streamable HTTP at /mcp with CORS."""
    mcp_http_app = mcp.streamable_http_app(stateless_http=True, json_response=True)
    starlette_app = Starlette(
        routes=[
            Route("/api/health", api_health, methods=["GET"]),
            Route("/api/packs", api_packs, methods=["GET"]),
            Route("/api/audit/run", api_audit_run, methods=["POST"]),
            Route("/api/audit/upload", api_audit_upload, methods=["POST"]),
            Route("/api/hitl/decide", api_hitl_decide, methods=["POST"]),
            Route("/api/runs", api_runs, methods=["GET"]),
            Route("/api/runs/{run_id}", api_run_detail, methods=["GET"]),
            Route("/api/pdf-page/{doc_sha256}/{page_num:int}", api_pdf_page, methods=["GET"]),
            Mount("/", app=mcp_http_app),
        ],
        lifespan=mcp_http_app.router.lifespan_context,
    )
    return CORSMiddleware(
        starlette_app,
        allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )


app = create_bridge_app()
