"""Memory-safe two-stage PDF parser: PyPDFium2 fast scan + isolated Docling subprocess."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from src.ledger import ProjectLedger

PARSER_VERSION = "1.0.0"

_PART23_HEADER_RE = re.compile(
    r"(?:^|\n)\s*\]?\s*PART\s+[23]\s+(?:PRODUCTS|EXECUTION)\b", re.IGNORECASE
)
_CSI_CLAUSE_RE = re.compile(r"(?:^|\n)\s*\]?\s*[23]\.\d+(?:\.\d+)*\s+[A-Z]")
_TOC_LINE_RE = re.compile(r"\.{5,}|\bTABLE\s+OF\s+CONTENTS\b", re.IGNORECASE)

_TECH_KEYWORDS = (
    "sccr",
    "short circuit",
    "short-circuit",
    "kaic",
    "bus bar",
    "busbar",
    "copper",
    "aluminum",
    "factory witness",
    "witness test",
    "switchgear",
    "switchboard",
    "circuit breaker",
    "control power transformer",
    "ul 891",
    "ul 1558",
    "nema",
    "chiller",
    "voltage rating",
    "interruption",
    "seismic",
    "generator",
    "diesel",
    "standby",
    "nfpa 110",
    "ekw",
    "kw",
    "rigging",
)

_BID_TABLE_KEYWORDS = (
    "unit price",
    "total price",
    "bid schedule",
    "line item",
    "pricing",
    "excluded",
    "by others",
    "exclusions",
    "base bid",
    "subtotal",
    "total",
    "alternate",
    "lead time",
    "ct ratio",
    "accuracy class",
    "qty",
)


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_line_char_spans(text: str) -> list[dict[str, Any]]:
    """Return lightweight line char offsets [start_char, end_char] per non-empty line."""
    spans: list[dict[str, Any]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped:
            spans.append(
                {
                    "start": offset,
                    "end": offset + len(line.rstrip("\r\n")),
                    "preview": stripped[:120],
                }
            )
        offset += len(line)
    return spans


def scan_pdf_stage1(pdf_path: str | Path) -> dict[str, Any]:
    """Stage 1: Scan all PDF pages via pypdfium2 in <0.2s, extracting text & char spans."""
    path = Path(pdf_path)
    t0 = time.perf_counter()
    doc = pdfium.PdfDocument(str(path))
    pages: list[dict[str, Any]] = []
    try:
        for page_no, page in enumerate(doc, start=1):
            tp = page.get_textpage()
            try:
                text = tp.get_text_range()
                char_count = tp.count_chars()
            finally:
                tp.close()
            width, height = page.get_size()
            pages.append(
                {
                    "page": page_no,
                    "width": round(float(width), 2),
                    "height": round(float(height), 2),
                    "text": text,
                    "char_count": int(char_count),
                    "char_spans": _extract_line_char_spans(text),
                    "docling_parsed": False,
                    "blocks": [],
                    "tables": [],
                }
            )
    finally:
        doc.close()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "page_count": len(pages),
        "stage1_ms": elapsed_ms,
        "pages": pages,
    }


def _score_page_for_routing(page_obj: dict[str, Any]) -> tuple[int, list[str]]:
    text = str(page_obj.get("text", ""))
    low = text.lower()
    score = 0
    reasons: list[str] = []

    is_toc = bool(_TOC_LINE_RE.search(text)) or (
        page_obj.get("page", 1) <= 2
        and "part 1 general" in low
        and "part 2 products" in low
        and "part 3 execution" in low
    )
    if is_toc:
        score -= 10

    if _PART23_HEADER_RE.search(text):
        score += 12
        reasons.append("csi_part_2_3_header")
    if _CSI_CLAUSE_RE.search(text):
        score += 5
        reasons.append("csi_clause")

    tech_hits = sum(1 for kw in _TECH_KEYWORDS if kw in low)
    if tech_hits:
        score += min(tech_hits * 2, 10)
        reasons.append(f"tech_hits:{tech_hits}")

    bid_hits = sum(1 for kw in _BID_TABLE_KEYWORDS if kw in low)
    if bid_hits:
        score += min(bid_hits * 3, 12)
        reasons.append(f"bid_table_hits:{bid_hits}")

    if "$" in text and any(w in low for w in ("price", "amount", "total", "bid", "usd")):
        score += 6
        reasons.append("currency_table")

    return score, reasons


def select_target_pages(
    pages: list[dict[str, Any]],
    max_pages: int = 4,
    explicit_pages: list[int] | None = None,
) -> list[int]:
    """Select CSI Part 2/3 requirement & bid pricing/exclusion table pages."""
    valid_page_nums = {int(p["page"]) for p in pages}
    if explicit_pages is not None:
        return sorted(p for p in explicit_pages if p in valid_page_nums)

    scored: list[tuple[int, int]] = []
    for p in pages:
        score, _ = _score_page_for_routing(p)
        if score >= 5:
            scored.append((score, int(p["page"])))

    if not scored and pages:
        # Fallback: pick non-empty pages up to max_pages
        non_empty = [int(p["page"]) for p in pages if str(p.get("text", "")).strip()]
        return non_empty[:max_pages]

    # Sort by highest score first, keep top max_pages, then return in ascending page order
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = sorted(page_no for _, page_no in scored[:max_pages])
    return chosen


def _contiguous_ranges(page_numbers: list[int]) -> list[tuple[int, int]]:
    if not page_numbers:
        return []
    ordered = sorted(set(page_numbers))
    ranges: list[tuple[int, int]] = []
    start = ordered[0]
    end = ordered[0]
    for p in ordered[1:]:
        if p == end + 1:
            end = p
        else:
            ranges.append((start, end))
            start = p
            end = p
    ranges.append((start, end))
    return ranges


def _run_docling_worker_in_process(
    pdf_path: Path,
    target_pages: list[int],
    out_json: Path,
) -> None:
    """Execute Docling strictly on target_pages (intended for isolated subprocess)."""
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

    from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import ThreadedPdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    num_threads = int(os.getenv("KAYAGRAPH_DOCLING_THREADS", "2"))
    pipeline_options = ThreadedPdfPipelineOptions(
        do_ocr=False,
        layout_batch_size=1,
        table_batch_size=1,
        accelerator_options=AcceleratorOptions(num_threads=num_threads, device="cpu"),
    )
    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=pipeline_options,
                backend=PyPdfiumDocumentBackend,
            )
        }
    )

    page_results: dict[str, dict[str, Any]] = {
        str(p): {"blocks": [], "tables": []} for p in target_pages
    }

    for start_p, end_p in _contiguous_ranges(target_pages):
        conv_res = converter.convert(str(pdf_path), page_range=(start_p, end_p))
        doc = conv_res.document

        for item in getattr(doc, "texts", []):
            item_text = (getattr(item, "text", "") or "").strip()
            if not item_text:
                continue
            label = str(getattr(item, "label", "text"))
            for prov in getattr(item, "prov", []):
                pno = int(prov.page_no)
                key = str(pno)
                if key not in page_results:
                    page_results[key] = {"blocks": [], "tables": []}
                bbox_obj = getattr(prov, "bbox", None)
                bbox = (
                    [
                        round(float(bbox_obj.l), 2),
                        round(float(bbox_obj.t), 2),
                        round(float(bbox_obj.r), 2),
                        round(float(bbox_obj.b), 2),
                    ]
                    if bbox_obj is not None
                    else None
                )
                page_results[key]["blocks"].append(
                    {
                        "label": label,
                        "text": item_text,
                        "bbox": bbox,
                    }
                )

        for tbl in getattr(doc, "tables", []):
            provs = getattr(tbl, "prov", [])
            pno = int(provs[0].page_no) if provs else start_p
            key = str(pno)
            if key not in page_results:
                page_results[key] = {"blocks": [], "tables": []}

            bbox = None
            if provs and getattr(provs[0], "bbox", None) is not None:
                b = provs[0].bbox
                bbox = [
                    round(float(b.l), 2),
                    round(float(b.t), 2),
                    round(float(b.r), 2),
                    round(float(b.b), 2),
                ]

            rows: list[list[str]] = []
            try:
                grid = tbl.data.grid
                for row in grid:
                    rows.append([str(getattr(cell, "text", "") or "").strip() for cell in row])
            except Exception:
                rows = []

            markdown = ""
            try:
                markdown = tbl.export_to_markdown(doc=doc)
            except Exception:
                markdown = ""

            page_results[key]["tables"].append(
                {
                    "bbox": bbox,
                    "rows": rows,
                    "markdown": markdown,
                }
            )

    out_json.write_text(json.dumps({"pages": page_results}, ensure_ascii=False), encoding="utf-8")


def _run_stage2_subprocess(
    pdf_path: Path,
    target_pages: list[int],
    timeout_seconds: int = 300,
) -> tuple[dict[str, dict[str, Any]], float]:
    """Run Docling in an isolated worker subprocess so OS reclaims RSS RAM cleanly."""
    if not target_pages:
        return {}, 0.0

    t0 = time.perf_counter()
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        out_path = Path(tf.name)

    try:
        env = os.environ.copy()
        env["HF_HUB_DISABLE_XET"] = "1"
        cmd = [
            sys.executable,
            "-m",
            "src.engines.parser",
            "--worker",
            "--pdf",
            str(pdf_path.resolve()),
            "--pages",
            ",".join(str(p) for p in target_pages),
            "--out",
            str(out_path),
        ]
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Docling worker failed (exit={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
            )
        worker_data = json.loads(out_path.read_text(encoding="utf-8"))
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return worker_data.get("pages", {}), elapsed_ms
    finally:
        out_path.unlink(missing_ok=True)


def parse_pdf(
    pdf_path: str | Path,
    doc_id: str | None = None,
    target_pages: list[int] | None = None,
    max_docling_pages: int = 4,
    use_cache: bool = True,
    cache_dir: str | Path | None = None,
    ledger: ProjectLedger | None = None,
) -> dict[str, Any]:
    """Two-stage memory-safe PDF parse with SHA-256 caching (PostgreSQL + .cache/parsed/)."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {path}")

    sha256 = compute_file_sha256(path)
    resolved_doc_id = doc_id or path.stem
    resolved_cache_dir = Path(
        cache_dir or os.getenv("KAYAGRAPH_PARSED_CACHE_DIR", ".cache/parsed")
    )
    resolved_cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = resolved_cache_dir / f"{sha256}.json"

    # Cache key includes requested target pages when explicitly overridden
    if use_cache and target_pages is None:
        if ledger is not None:
            cached = ledger.get_parsed_document(sha256)
            if cached is not None:
                return cached
        if cache_file.exists():
            return json.loads(cache_file.read_text(encoding="utf-8"))

    # Stage 1: Fast PyPDFium2 full-document scan
    stage1 = scan_pdf_stage1(path)
    pages = stage1["pages"]
    chosen_pages = select_target_pages(
        pages, max_pages=max_docling_pages, explicit_pages=target_pages
    )

    # Stage 2: Isolated Docling worker subprocess ONLY on chosen_pages
    docling_pages, stage2_ms = _run_stage2_subprocess(path, chosen_pages)

    for page_obj in pages:
        p_key = str(page_obj["page"])
        if p_key in docling_pages:
            page_obj["docling_parsed"] = True
            page_obj["blocks"] = docling_pages[p_key].get("blocks", [])
            page_obj["tables"] = docling_pages[p_key].get("tables", [])

    result: dict[str, Any] = {
        "doc_id": resolved_doc_id,
        "filename": path.name,
        "source_path": str(path.resolve()),
        "sha256": sha256,
        "parser_version": PARSER_VERSION,
        "page_count": stage1["page_count"],
        "target_pages": chosen_pages,
        "stage1_ms": stage1["stage1_ms"],
        "stage2_ms": stage2_ms,
        "pages": pages,
    }

    if use_cache:
        cache_file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        if ledger is not None:
            ledger.save_parsed_document(
                sha256=sha256,
                doc_id=resolved_doc_id,
                filename=path.name,
                page_count=stage1["page_count"],
                target_pages=chosen_pages,
                payload=result,
                parser_version=PARSER_VERSION,
            )

    return result


def _main() -> None:
    parser = argparse.ArgumentParser(description="KayaGraph PDF parser / Docling worker.")
    parser.add_argument("--worker", action="store_true", help="Run isolated Stage 2 Docling worker.")
    parser.add_argument("--pdf", required=True, help="Path to PDF file.")
    parser.add_argument("--pages", default="", help="Comma-separated 1-based page numbers.")
    parser.add_argument("--out", default="", help="Output JSON file path.")
    args = parser.parse_args()

    if args.worker:
        target = [int(p.strip()) for p in args.pages.split(",") if p.strip()]
        _run_docling_worker_in_process(Path(args.pdf), target, Path(args.out))
        return

    parsed = parse_pdf(args.pdf)
    summary = {
        "doc_id": parsed["doc_id"],
        "sha256": parsed["sha256"],
        "page_count": parsed["page_count"],
        "target_pages": parsed["target_pages"],
        "stage1_ms": parsed["stage1_ms"],
        "stage2_ms": parsed["stage2_ms"],
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    _main()
