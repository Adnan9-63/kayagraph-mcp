"""Generate 3 publication-grade dark-slate PNG charts (1600x900 @ 300 DPI) from real outputs."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from src.engines.monte_carlo import (
    _NODE_INDEX,
    _PREDS,
    _TOPO_ORDER,
    _match_fab_prior,
    _pert_params,
    run_procurement_monte_carlo,
)
from src.ledger import ProjectLedger
from src.specialists.orchestrator import run_full_package_audit

ASSETS_DIR = ROOT_DIR / "docs" / "assets"
PACK_A_DIR = ROOT_DIR / "data" / "pack_a_div26_switchboards"
BENCHMARK_JSON = ROOT_DIR / "evals" / "benchmark_results.json"

BG_DARK = "#070B14"
BG_CARD = "#0D1526"
BORDER_SLATE = "#1E293B"
TEXT_PRIMARY = "#F8FAFC"
TEXT_MUTED = "#94A3B8"
AMBER = "#F59E0B"
CORAL = "#F43F5E"
CYAN = "#22D3EE"
EMERALD = "#10B981"
VIOLET = "#A78BFA"

# Exact 1600x900 pixels at 300 DPI => 5.3333.. x 3.0 inches
FIGSIZE = (16.0 / 3.0, 9.0 / 3.0)
DPI = 300


def _apply_dark_theme() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": BG_DARK,
            "axes.facecolor": BG_CARD,
            "axes.edgecolor": BORDER_SLATE,
            "axes.labelcolor": TEXT_PRIMARY,
            "text.color": TEXT_PRIMARY,
            "xtick.color": TEXT_MUTED,
            "ytick.color": TEXT_MUTED,
            "grid.color": "#1E293B",
            "grid.alpha": 0.45,
            "font.family": "DejaVu Sans",
            "text.parse_math": False,
            "savefig.facecolor": BG_DARK,
            "savefig.dpi": DPI,
        }
    )


def _simulate_meridian_distribution_weeks() -> tuple[np.ndarray, dict]:
    order_date = "2026-12-03"
    target_date = "2027-12-01"
    report = run_procurement_monte_carlo(
        vendor_id="bid_b_meridian_power",
        equipment_family="Schneider Electric Square D QED-2",
        target_energization_date=target_date,
        order_date=order_date,
        quoted_lead_weeks=48.0,
        p_rr=0.15,
        include_fwt=True,
        daily_delay_cost_usd=500_000.0,
        n_trials=10_000,
        seed=42,
    )

    fab_a, fab_m, fab_b = _match_fab_prior("Schneider Electric Square D QED-2", 48.0)
    node_perts = {
        "submittal_prep": (2.0, 3.0, 5.0),
        "engineer_review": (2.0, 3.0, 5.0),
        "afm_release": (1.0, 1.5, 2.5),
        "factory_fabrication": (fab_a, fab_m, fab_b),
        "fat": (1.5, 2.0, 3.5),
        "transit_rigging": (1.5, 2.0, 4.0),
        "site_pad_prep": (4.0, 6.0, 10.0),
        "site_energization": (1.5, 2.0, 3.5),
    }
    rng = np.random.Generator(np.random.SFC64(42))
    pert_list = [node_perts[n] for n in _TOPO_ORDER]
    lows, spans, alphas, betas = _pert_params(pert_list)
    u_all = rng.beta(alphas, betas, size=(10_000, len(_TOPO_ORDER)))
    durs = (lows + u_all * spans).T

    eng_idx = _NODE_INDEX["engineer_review"]
    rr_mask = rng.random(10_000) < 0.15
    n_rr = int(np.count_nonzero(rr_mask))
    if n_rr > 0:
        a_rr, m_rr, b_rr = 2.0, 4.0, 7.0
        sp_rr = b_rr - a_rr
        alpha_rr = 1.0 + 4.0 * ((m_rr - a_rr) / sp_rr)
        beta_rr = 1.0 + 4.0 * ((b_rr - m_rr) / sp_rr)
        durs[eng_idx, rr_mask] += a_rr + rng.beta(alpha_rr, beta_rr, size=n_rr) * sp_rr

    finish_weeks = np.empty_like(durs)
    for idx, node in enumerate(_TOPO_ORDER):
        preds = _PREDS[node]
        if not preds:
            finish_weeks[idx] = durs[idx]
        elif len(preds) == 1:
            finish_weeks[idx] = finish_weeks[_NODE_INDEX[preds[0]]] + durs[idx]
        else:
            start = np.maximum(
                finish_weeks[_NODE_INDEX[preds[0]]],
                finish_weeks[_NODE_INDEX[preds[1]]],
            )
            finish_weeks[idx] = start + durs[idx]

    total_weeks = finish_weeks[_NODE_INDEX["site_energization"]]
    assert abs(float(np.percentile(total_weeks, 80)) - report.p80_total_weeks) < 0.05
    target_weeks = float((date.fromisoformat(target_date) - date.fromisoformat(order_date)).days) / 7.0
    return total_weeks, {
        "report": report,
        "target_weeks": target_weeks,
        "order_dt": date.fromisoformat(order_date),
    }


def generate_chart_1(pack_a_env) -> Path:
    rep = pack_a_env.result
    bids = {b.vendor_id: b for b in rep.bid_leveling.bids}
    apex = bids["bid_a_apex_electrical"]
    meridian = bids["bid_b_meridian_power"]
    sentinel = bids["bid_c_sentinel_switchgear"]

    adj_map = {a.category: float(a.amount_usd) for a in apex.adjustments}
    steps = [
        ("Headline\nStated", apex.stated_total_usd, CYAN, False),
        ("Subtotal\nError", apex.subtotal_discrepancy_usd, CORAL, True),
        ("Freight\nExcluded", adj_map.get("freight", 0.0), AMBER, True),
        ("Rigging\nExcluded", adj_map.get("crane_rigging", 0.0), AMBER, True),
        ("Factory\nFWT", adj_map.get("fwt", 0.0), AMBER, True),
        ("Copper\nUpgrade", adj_map.get("copper_upgrade", 0.0), VIOLET, True),
        ("Tariff\nReserve", adj_map.get("tariff_escalation", 0.0), CORAL, True),
        ("Leveled\nTCO #3", apex.leveled_tco_usd, CORAL, False),
    ]
    if adj_map.get("startup_commissioning", 0.0) > 0:
        steps.insert(6, ("Field\nStartup", adj_map["startup_commissioning"], AMBER, True))

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=FIGSIZE, dpi=DPI, gridspec_kw={"width_ratios": [2.05, 1.25]}
    )
    fig.subplots_adjust(left=0.075, right=0.97, top=0.78, bottom=0.18, wspace=0.22)

    fig.text(
        0.04,
        0.925,
        "Bid Leveling Waterfall: Apex Flips #1 ($1.19M) -> #3 ($1.55M)",
        fontsize=8.2,
        fontweight="bold",
        color=TEXT_PRIMARY,
    )
    fig.text(
        0.04,
        0.865,
        "Pack A (Div 26 Switchboards 480V 4000A) • Pure-Python 3-State Pricing & Subtotal Integrity Audit",
        fontsize=5.2,
        color=TEXT_MUTED,
    )

    running = 0.0
    xs = np.arange(len(steps))
    for i, (_, val, color, is_delta) in enumerate(steps):
        val_m = val / 1e6
        if not is_delta:
            bottom = 0.0
            height = val_m
            if i == 0:
                running = val_m
            txt = f"${val / 1e6:.2f}M"
        else:
            bottom = running
            height = val_m
            running += val_m
            txt = f"+${val / 1e3:.0f}k" if val >= 1000 else f"+${val:.0f}"

        ax1.bar(
            i,
            height,
            bottom=bottom,
            width=0.58,
            color=color,
            edgecolor=BG_DARK,
            linewidth=0.6,
            zorder=3,
        )
        if is_delta and i < len(steps) - 1:
            ax1.plot(
                [i + 0.29, i + 0.71],
                [running, running],
                color=TEXT_MUTED,
                linestyle="--",
                linewidth=0.5,
                alpha=0.7,
            )
        ax1.text(
            i,
            bottom + height + 0.03,
            txt,
            ha="center",
            va="bottom",
            fontsize=4.6,
            fontweight="bold",
            color=TEXT_PRIMARY if not is_delta else color,
        )

    ax1.set_xticks(xs)
    ax1.set_xticklabels([s[0] for s in steps], fontsize=4.2)
    ax1.set_ylabel("Contract Exposure (USD Millions)", fontsize=5.3)
    ax1.set_ylim(0, 1.85)
    ax1.yaxis.grid(True, zorder=0)
    ax1.tick_params(axis="y", labelsize=4.8)
    ax1.set_title("Apex Electrical Scope & Arithmetic Buildup", fontsize=6.2, fontweight="bold", pad=6)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # Panel 2: Side-by-Side Rank Flip Comparison
    vendors = [
        ("Apex\n(#1 -> #3)", apex.stated_total_usd / 1e6, apex.leveled_tco_usd / 1e6, CORAL),
        ("Meridian\n(#2 -> #1)", meridian.stated_total_usd / 1e6, meridian.leveled_tco_usd / 1e6, AMBER),
        ("Sentinel\n(#3 -> #2)", sentinel.stated_total_usd / 1e6, sentinel.leveled_tco_usd / 1e6, EMERALD),
    ]
    x2 = np.arange(len(vendors))
    w = 0.36
    ax2.bar(
        x2 - w / 2 - 0.015,
        [v[1] for v in vendors],
        width=w,
        color="#334155",
        edgecolor=BORDER_SLATE,
        label="Headline Stated",
        zorder=3,
    )
    ax2.bar(
        x2 + w / 2 + 0.015,
        [v[2] for v in vendors],
        width=w,
        color=[v[3] for v in vendors],
        edgecolor=BG_DARK,
        label="True Leveled TCO",
        zorder=3,
    )
    for idx, (_, hl, tco, clr) in enumerate(vendors):
        same_h = abs(hl - tco) < 0.02
        ax2.text(
            idx - w / 2 - 0.015,
            hl + (0.08 if same_h else 0.025),
            f"${hl:.2f}M",
            ha="center",
            va="bottom",
            fontsize=4.2,
            color=TEXT_MUTED,
        )
        ax2.text(
            idx + w / 2 + 0.015,
            tco + 0.025,
            f"${tco:.2f}M",
            ha="center",
            va="bottom",
            fontsize=4.3,
            fontweight="bold",
            color=clr,
        )

    ax2.set_xticks(x2)
    ax2.set_xticklabels([v[0] for v in vendors], fontsize=4.6)
    ax2.set_ylim(0, 2.02)
    ax2.yaxis.grid(True, zorder=0)
    ax2.tick_params(axis="y", labelsize=4.8)
    ax2.set_title("Cross-Vendor Rank Flip", fontsize=6.2, fontweight="bold", pad=6)
    ax2.legend(fontsize=4.3, frameon=True, facecolor=BG_DARK, edgecolor=BORDER_SLATE, loc="upper left")
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    out_path = ASSETS_DIR / "01_leveled_bid_waterfall.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=DPI)
    plt.close(fig)
    return out_path


def generate_chart_2(pack_a_env) -> Path:
    total_weeks, meta = _simulate_meridian_distribution_weeks()
    rep = meta["report"]
    target_w = meta["target_weeks"]
    order_dt = meta["order_dt"]

    equiv = pack_a_env.result.equivalent_products
    rec_cand = equiv.recommended_candidate if equiv else None

    fig, ax = plt.subplots(figsize=FIGSIZE, dpi=DPI)
    fig.subplots_adjust(left=0.085, right=0.96, top=0.79, bottom=0.19)

    fig.text(
        0.04,
        0.925,
        "10,000-Trial PERT/Beta Risk: Meridian Breaches Energization Deadline",
        fontsize=7.6,
        fontweight="bold",
        color=TEXT_PRIMARY,
    )
    fig.text(
        0.04,
        0.865,
        f"Meridian Power (Square D QED-2, 48w Lead) • NetworkX CPM DAG • Order {rep.order_date} vs Target {rep.target_energization_date}",
        fontsize=5.1,
        color=TEXT_MUTED,
    )

    counts, edges = np.histogram(total_weeks, bins=42)
    centers = 0.5 * (edges[:-1] + edges[1:])
    widths = np.diff(edges) * 0.88
    bar_colors = [EMERALD if c <= target_w else CORAL for c in centers]
    ax.bar(centers, counts, width=widths, color=bar_colors, alpha=0.88, edgecolor=BG_DARK, linewidth=0.35, zorder=3)

    ymax = float(counts.max()) * 1.24
    ax.set_ylim(0, ymax)
    ax.set_xlim(44.5, 79.5)

    ax.axvline(target_w, color="#EF4444", linestyle="--", linewidth=1.3, zorder=5)
    ax.text(
        target_w - 0.55,
        ymax * 0.94,
        f"TARGET ENERGIZATION\n{rep.target_energization_date} ({target_w:.1f}w)",
        ha="right",
        va="top",
        fontsize=4.6,
        fontweight="bold",
        color="#FCA5A5",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="#450A0A", edgecolor="#EF4444", linewidth=0.6),
    )

    # Put Executive KPI Callout Card cleanly in left-side open space above zero bars
    alt_line = (
        f"\nInverse-Z3 Alt: {rec_cand.catalog_id} ({rec_cand.p50_lead_weeks:.0f}w)"
        if rec_cand
        else ""
    )
    kpi_text = (
        f"Slip Probability: {rep.prob_energization_slip * 100:.1f}%\n"
        f"P80 Float: {rep.critical_path_float_days_p80:.1f} days\n"
        f"Expected Delay Cost: ${rep.expected_cost_of_delay_usd / 1e6:.2f}M"
        f"{alt_line}"
    )
    ax.text(
        0.02,
        0.65,
        kpi_text,
        transform=ax.transAxes,
        ha="left",
        va="top",
        fontsize=4.7,
        color=TEXT_PRIMARY,
        bbox=dict(boxstyle="round,pad=0.35", facecolor=BG_DARK, edgecolor=AMBER, linewidth=0.75),
    )

    # Place P50 to the LEFT of P50 line (open slope), P80 and P95 cleanly stepped right
    ax.axvline(rep.p50_total_weeks, color=CYAN, linestyle=":", linewidth=1.0, zorder=4)
    ax.text(
        rep.p50_total_weeks - 0.45,
        ymax * 0.90,
        f"P50: {rep.p50_arrival_date}\n({rep.p50_total_weeks:.1f}w)",
        ha="right",
        va="center",
        fontsize=4.5,
        fontweight="bold",
        color=CYAN,
        bbox=dict(boxstyle="round,pad=0.2", facecolor=BG_DARK, edgecolor=CYAN, linewidth=0.5),
    )

    ax.axvline(rep.p80_total_weeks, color=AMBER, linestyle=":", linewidth=1.0, zorder=4)
    ax.text(
        rep.p80_total_weeks + 0.45,
        ymax * 0.82,
        f"P80: {rep.p80_arrival_date}\n({rep.p80_total_weeks:.1f}w)",
        ha="left",
        va="center",
        fontsize=4.5,
        fontweight="bold",
        color=AMBER,
        bbox=dict(boxstyle="round,pad=0.2", facecolor=BG_DARK, edgecolor=AMBER, linewidth=0.5),
    )

    ax.axvline(rep.p95_total_weeks, color=VIOLET, linestyle=":", linewidth=1.0, zorder=4)
    ax.text(
        rep.p95_total_weeks + 0.45,
        ymax * 0.56,
        f"P95: {rep.p95_arrival_date}\n({rep.p95_total_weeks:.1f}w)",
        ha="left",
        va="center",
        fontsize=4.5,
        fontweight="bold",
        color=VIOLET,
        bbox=dict(boxstyle="round,pad=0.2", facecolor=BG_DARK, edgecolor=VIOLET, linewidth=0.5),
    )

    tick_weeks = [45, 50, 55, 60, 65, 70, 75]
    ax.set_xticks(tick_weeks)
    ax.set_xticklabels(
        [f"{w}w\n{(order_dt + timedelta(days=int(round(w * 7)))).strftime('%Y-%m-%d')}" for w in tick_weeks],
        fontsize=4.5,
    )
    ax.set_xlabel("Simulated Total Critical-Path Duration (Weeks ARO & Projected Date)", fontsize=5.3)
    ax.set_ylabel("Monte Carlo Trial Count (N = 10,000)", fontsize=5.3)
    ax.tick_params(axis="y", labelsize=4.8)
    ax.yaxis.grid(True, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    out_path = ASSETS_DIR / "02_monte_carlo_delivery_risk.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=DPI)
    plt.close(fig)
    return out_path


def generate_chart_3() -> Path:
    bench = json.loads(BENCHMARK_JSON.read_text(encoding="utf-8"))
    modes = bench["modes"]
    cal = bench["calibration_and_abstention"]

    fig = plt.figure(figsize=FIGSIZE, dpi=DPI)
    fig.text(
        0.04,
        0.925,
        "Verification Scorecard: Grounded Safety & Cloud/Air-Gap Parity",
        fontsize=7.8,
        fontweight="bold",
        color=TEXT_PRIMARY,
    )
    fig.text(
        0.04,
        0.868,
        f"Measured Calibration, Anti-Hallucination & Mode Telemetry ({bench['generated_at'][:10]} • OLLAMA_KV_CACHE_TYPE={bench['ollama_kv_cache_type']})",
        fontsize=5.0,
        color=TEXT_MUTED,
    )

    # Top row: 4 KPI Cards
    cards = [
        (
            "CITATION GROUNDING",
            f"{cal['citation_grounding_pct']:.1f}%",
            f"{cal['verified_citations']} / {cal['total_citations']} Spans Verified\nRapidFuzz >= 88% + ONNX NLI",
            EMERALD,
        ),
        (
            "ABSTENTION PRECISION",
            f"{cal['abstention_precision_pct']:.1f}%",
            "Unknown Vendors, Fake SKUs,\n& Missing Clauses Gated",
            CYAN,
        ),
        (
            "AUTO-APPROVED VIOLATIONS",
            f"{cal['auto_approved_violation_rate_pct']:.2f}%",
            f"Zero Silent Unsat Passes\n(Trust {cal['mean_auto_approval_trust_flagged']:.2f} < 0.80)",
            AMBER,
        ),
        (
            "EXTRACTION ECE",
            f"{cal['extraction_ece']:.4f}",
            "Target < 0.0800 • Decoupled\nfrom HITL Penalty",
            VIOLET,
        ),
    ]

    for idx, (title, big_val, sub, clr) in enumerate(cards):
        ax_c = fig.add_axes([0.04 + idx * 0.236, 0.56, 0.214, 0.255])
        ax_c.set_facecolor(BG_CARD)
        ax_c.set_xticks([])
        ax_c.set_yticks([])
        for sp in ax_c.spines.values():
            sp.set_edgecolor(clr)
            sp.set_linewidth(0.9)
        ax_c.text(0.07, 0.82, title, fontsize=4.15, fontweight="bold", color=TEXT_MUTED, transform=ax_c.transAxes)
        ax_c.text(0.07, 0.43, big_val, fontsize=10.5, fontweight="bold", color=clr, transform=ax_c.transAxes)
        ax_c.text(0.07, 0.11, sub, fontsize=4.2, color=TEXT_PRIMARY, transform=ax_c.transAxes)

    # Bottom panel: 3 Execution Modes Comparison with wide left label area and right headroom
    ax_m = fig.add_axes([0.235, 0.125, 0.725, 0.355])
    ax_m.set_facecolor(BG_CARD)

    det = modes["deterministic"]
    cld = modes["cloud"]
    prv = modes["private_ollama"]

    entries = [
        (
            f"Deterministic Engine\n({det['model']})",
            float(det.get("latency_ms", 0.0)) / 1000.0,
            "$0.0000",
            float(det.get("field_accuracy", 0.0)) * 100.0,
            EMERALD,
        ),
        (
            f"Cloud Hybrid\n({cld.get('model', 'gemini-3.5-flash-lite')})",
            float(cld.get("latency_ms", 0.0)) / 1000.0,
            f"${float(cld.get('cost_usd', 0.0)):.6f}"
            if 0.0 < float(cld.get("cost_usd", 0.0)) < 0.01
            else f"${float(cld.get('cost_usd', 0.0)):.4f}",
            float(cld.get("field_accuracy", 0.0)) * 100.0,
            CYAN,
        ),
        (
            f"Air-Gapped (0 Egress)\n(ollama/{prv.get('model', 'qwen3:4b')})",
            float(prv.get("latency_ms", 0.0)) / 1000.0,
            "$0.0000",
            float(prv.get("field_accuracy", 0.0)) * 100.0,
            AMBER,
        ),
    ]

    ys = np.arange(len(entries))
    lats = [e[1] for e in entries]
    max_lat = max(max(lats), 1.0)
    ax_m.barh(
        ys,
        lats,
        height=0.52,
        color=[e[4] for e in entries],
        edgecolor=BG_DARK,
        zorder=3,
    )
    ax_m.set_yticks(ys)
    ax_m.set_yticklabels([e[0] for e in entries], fontsize=4.7, color=TEXT_PRIMARY)
    ax_m.invert_yaxis()
    ax_m.set_xlim(0, max_lat * 1.72)
    ax_m.set_xlabel("Measured Probe Latency (Seconds, CPU-Only i7-1355U)", fontsize=5.0)
    ax_m.tick_params(axis="x", labelsize=4.7)
    ax_m.xaxis.grid(True, zorder=0)
    ax_m.set_title("Execution Mode Latency, Cost & 100% Accuracy Parity", fontsize=5.9, fontweight="bold", pad=5)
    ax_m.spines["top"].set_visible(False)
    ax_m.spines["right"].set_visible(False)

    for idx, (_, sec, cost_s, acc, clr) in enumerate(entries):
        ax_m.text(
            sec + max_lat * 0.025,
            idx,
            f"{sec:.1f}s  |  {cost_s}  |  {acc:.0f}% acc",
            va="center",
            ha="left",
            fontsize=4.6,
            fontweight="bold",
            color=clr,
        )

    out_path = ASSETS_DIR / "03_verification_scorecard.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=DPI)
    plt.close(fig)
    return out_path


def main() -> None:
    _apply_dark_theme()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        ledger = ProjectLedger(force_sqlite=True, sqlite_path=Path(td) / "charts.db")
        pack_a_env = run_full_package_audit(
            project_dir=PACK_A_DIR,
            order_date="2026-12-03",
            target_energization_date="2027-12-01",
            daily_delay_cost_usd=500_000.0,
            deployment_mode="private",
            ledger=ledger,
            max_docling_pages=2,
        )

    p1 = generate_chart_1(pack_a_env)
    p2 = generate_chart_2(pack_a_env)
    p3 = generate_chart_3()
    print(json.dumps({"charts": [p1.as_posix(), p2.as_posix(), p3.as_posix()]}, indent=2))


if __name__ == "__main__":
    main()
