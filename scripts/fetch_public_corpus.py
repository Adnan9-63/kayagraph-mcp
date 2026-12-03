"""Fetch verified HTTP 200 public AEC corpus PDFs and auto-generate data/SOURCES.md."""

from __future__ import annotations

import argparse
import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"


@dataclass(frozen=True)
class CorpusAsset:
    pack: str
    dest_rel: str
    url: str
    notes: str


CORPUS_ASSETS: list[CorpusAsset] = [
    # Pack A: Div 26 Switchboards & Switchgear (development / primary suite)
    CorpusAsset(
        pack="pack_a_div26_switchboards",
        dest_rel="pack_a_div26_switchboards/UFGS_26_24_13.pdf",
        url="https://nibs-s3-wbdg3-production.s3.us-east-1.amazonaws.com/FFC/DOD/UFGS/UFGS%2026%2024%2013.pdf",
        notes="UFGS 26 24 13 - Switchboards",
    ),
    CorpusAsset(
        pack="pack_a_div26_switchboards",
        dest_rel="pack_a_div26_switchboards/UFGS_26_23_00.pdf",
        url="https://nibs-s3-wbdg3-production.s3.us-east-1.amazonaws.com/FFC/DOD/UFGS/UFGS%2026%2023%2000.pdf",
        notes="UFGS 26 23 00 - Switchgear",
    ),
    # Pack B: Strictly Held-Out Unseen Pack (Div 23 Chillers + UH 26 24 13 + Trane + Cat)
    CorpusAsset(
        pack="pack_b_div23_chillers",
        dest_rel="pack_b_div23_chillers/UFGS_23_64_10.pdf",
        url="https://nibs-s3-wbdg3-production.s3.us-east-1.amazonaws.com/FFC/DOD/UFGS/UFGS%2023%2064%2010.pdf",
        notes="UFGS 23 64 10 - Water Chillers, Vapor Compression",
    ),
    CorpusAsset(
        pack="pack_b_div23_chillers",
        dest_rel="pack_b_div23_chillers/UH_26_24_13.pdf",
        url="https://www.uh.edu/facilities-planning-construction/vendor-resources/owners-design-criteria/master-specs/div-26-09-08-2020/26-2413-low-voltage-switchboards-08.2020.pdf",
        notes="University of Houston Master Spec 26 24 13 - Low Voltage Switchboards",
    ),
    CorpusAsset(
        pack="pack_b_div23_chillers",
        dest_rel="pack_b_div23_chillers/Trane_RTHD-SVX01G-EN.pdf",
        url="https://www.trane.com/content/dam/Trane/Commercial/global/products-systems/equipment/chillers/water-cooled/helical-rotary/optimus-rthd/RTHD-SVX01G-EN_08302016.pdf",
        notes="Trane Series R Optimus Model RTHD Helical-Rotary Liquid Chiller IOM (RTHD-SVX01G-EN)",
    ),
    CorpusAsset(
        pack="pack_b_div23_chillers",
        dest_rel="pack_b_div23_chillers/Cat_3516C.pdf",
        url="https://www.teknoxgroup.com/storage/app/uploads/public/639/6dd/ef4/6396ddef44a40140807979.pdf",
        notes="Caterpillar 3516C Diesel Generator Set Spec Sheet (LEHE1343)",
    ),
    # OEM Catalog
    CorpusAsset(
        pack="oem_catalog",
        dest_rel="oem_catalog/Cat_3516C.pdf",
        url="https://www.teknoxgroup.com/storage/app/uploads/public/639/6dd/ef4/6396ddef44a40140807979.pdf",
        notes="Caterpillar 3516C Generator Set OEM Spec Sheet",
    ),
    CorpusAsset(
        pack="oem_catalog",
        dest_rel="oem_catalog/Trane_RTHD-SVX01G-EN.pdf",
        url="https://www.trane.com/content/dam/Trane/Commercial/global/products-systems/equipment/chillers/water-cooled/helical-rotary/optimus-rthd/RTHD-SVX01G-EN_08302016.pdf",
        notes="Trane Model RTHD Water-Cooled Chiller OEM Manual",
    ),
]

MANUAL_DOWNLOADS_MD = """# Browser-Only OEM Catalog PDFs (Manual Download Instructions)

The three OEM switchboard documents below are served behind vendor Akamai/WAF bot protection (`HTTP 403` to automated non-browser HTTP clients).
Do **not** attempt automated bypasses; download them manually via a standard desktop browser if needed for offline evaluation and save them into `data/oem_catalog/` using the target filenames below.

| Vendor | Document | Official URL | Target Path | HTTP Probe Status |
| :--- | :--- | :--- | :--- | :--- |
| Eaton | Pow-R-Line Xpert Switchboard Design Guide (`DG015001EN`) | https://www.eaton.com/content/dam/eaton/products/design-guides---consultant-audience/eaton-swbd-prlxpert-design-guide-dg015001en.pdf | `data/oem_catalog/Eaton_Pow-R-Line_Xpert_DG015001EN.pdf` | 403 (browser-only) |
| Eaton | Pow-R-Line XD Switchboard Design Guide (`DG015003EN`) | https://www.eaton.com/content/dam/eaton/products/design-guides---consultant-audience/eaton-swbd-prlxd-design-guide-dg015003en.pdf | `data/oem_catalog/Eaton_Pow-R-Line_XD_DG015003EN.pdf` | 403 (browser-only) |
| Schneider Electric | Square D QED-2 Low Voltage Switchboard Catalog (`2700CT1101`) | https://www.se.com/us/en/download/document/2700CT1101/ | `data/oem_catalog/Schneider_QED2_2700CT1101.pdf` | 403 (browser-only) |
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_valid_pdf(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 1024:
        return False
    with path.open("rb") as f:
        return f.read(5) == b"%PDF-"


def fetch_all(force: bool = False) -> list[dict[str, str]]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    manual_path = DATA_DIR / "oem_catalog" / "MANUAL_DOWNLOADS.md"
    manual_path.parent.mkdir(parents=True, exist_ok=True)
    manual_path.write_text(MANUAL_DOWNLOADS_MD, encoding="utf-8")

    records: list[dict[str, str]] = []
    downloaded_by_url: dict[str, Path] = {}

    with httpx.Client(
        follow_redirects=True,
        timeout=90.0,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KayaGraphCorpus/1.0"},
    ) as client:
        for asset in CORPUS_ASSETS:
            dest = DATA_DIR / asset.dest_rel
            dest.parent.mkdir(parents=True, exist_ok=True)

            if not force and _is_valid_pdf(dest):
                ts = datetime.fromtimestamp(dest.stat().st_mtime, tz=timezone.utc).isoformat()
                status_note = "200 (cached)"
            elif asset.url in downloaded_by_url and _is_valid_pdf(downloaded_by_url[asset.url]):
                shutil.copy2(downloaded_by_url[asset.url], dest)
                ts = datetime.now(timezone.utc).isoformat()
                status_note = "200 (copied)"
            else:
                tmp = dest.with_suffix(".pdf.part")
                resp = client.get(asset.url)
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Expected HTTP 200 for {asset.url}, got {resp.status_code}"
                    )
                if not resp.content.startswith(b"%PDF-"):
                    raise RuntimeError(
                        f"Downloaded payload from {asset.url} is not a valid PDF"
                    )
                tmp.write_bytes(resp.content)
                tmp.replace(dest)
                ts = datetime.now(timezone.utc).isoformat()
                status_note = "200"

            downloaded_by_url[asset.url] = dest
            size_bytes = dest.stat().st_size
            digest = _sha256_file(dest)
            records.append(
                {
                    "pack": asset.pack,
                    "path": f"data/{asset.dest_rel}",
                    "url": asset.url,
                    "http_status": status_note,
                    "timestamp_utc": ts,
                    "size_bytes": str(size_bytes),
                    "sha256": digest,
                    "notes": asset.notes,
                }
            )
            print(f"[OK] data/{asset.dest_rel} ({size_bytes:,} bytes, sha256={digest[:12]}...)")

    write_sources_md(records)
    return records


def write_sources_md(records: list[dict[str, str]]) -> None:
    generated_at = datetime.now(timezone.utc).isoformat()
    lines = [
        "# KayaGraph Public Corpus Provenance (`data/SOURCES.md`)",
        "",
        f"Auto-generated by `scripts/fetch_public_corpus.py` at `{generated_at}`.",
        "",
        "## Verified HTTP 200 Public PDF Assets",
        "",
        "| Pack | Local Path | Source URL | HTTP | Timestamp (UTC) | Size (Bytes) | SHA-256 | Notes |",
        "| :--- | :--- | :--- | :--- | :--- | ---: | :--- | :--- |",
    ]
    for rec in records:
        lines.append(
            f"| `{rec['pack']}` | `{rec['path']}` | {rec['url']} | {rec['http_status']} | `{rec['timestamp_utc']}` | {int(rec['size_bytes']):,} | `{rec['sha256']}` | {rec['notes']} |"
        )

    lines.extend(
        [
            "",
            "## Browser-Only OEM Catalog References",
            "",
            "See [`data/oem_catalog/MANUAL_DOWNLOADS.md`](oem_catalog/MANUAL_DOWNLOADS.md) for the 3 Eaton/Schneider switchboard PDFs that require interactive browser download (`HTTP 403` to automated clients).",
            "",
        ]
    )
    (DATA_DIR / "SOURCES.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[OK] Wrote {DATA_DIR / 'SOURCES.md'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch KayaGraph public corpus PDFs.")
    parser.add_argument("--force", action="store_true", help="Re-download existing PDFs.")
    args = parser.parse_args()
    fetch_all(force=args.force)


if __name__ == "__main__":
    main()
