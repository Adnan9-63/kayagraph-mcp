"""10,000-trial vectorized NumPy PERT/Beta Monte Carlo over a NetworkX CPM DAG."""

from __future__ import annotations

import time
from datetime import date, timedelta

import networkx as nx
import numpy as np

from src.schemas import DeliveryRiskReport, MonteCarloRiskDriver

# 2026 OEM factory lead-time priors (optimistic, most_likely, pessimistic) in weeks
OEM_LEAD_PRIORS_2026: dict[str, tuple[float, float, float]] = {
    "eaton_prlx": (24.0, 28.0, 36.0),
    "eaton_magnum_ds": (28.0, 32.0, 38.0),
    "schneider_qed2": (42.0, 48.0, 58.0),
    "trane_rthd": (20.0, 24.0, 30.0),
    "trane_centravac": (22.0, 26.0, 34.0),
    "cat_3516c": (30.0, 36.0, 44.0),
}


def _match_fab_prior(equipment_family: str, quoted_lead_weeks: float | None) -> tuple[float, float, float]:
    low = equipment_family.lower()
    if quoted_lead_weeks is not None and quoted_lead_weeks > 0:
        m = float(quoted_lead_weeks)
        return (round(max(2.0, m * 0.85), 2), m, round(m * 1.22, 2))
    if "magnum" in low:
        return OEM_LEAD_PRIORS_2026["eaton_magnum_ds"]
    if "prlx" in low or "pow-r-line" in low:
        return OEM_LEAD_PRIORS_2026["eaton_prlx"]
    if "qed" in low or "schneider" in low or "square d" in low:
        return OEM_LEAD_PRIORS_2026["schneider_qed2"]
    if "rthd" in low:
        return OEM_LEAD_PRIORS_2026["trane_rthd"]
    if "centravac" in low:
        return OEM_LEAD_PRIORS_2026["trane_centravac"]
    if "3516" in low or "cat" in low:
        return OEM_LEAD_PRIORS_2026["cat_3516c"]
    return (26.0, 32.0, 40.0)


def _sample_pert(
    rng: np.random.Generator,
    low: float,
    mode: float,
    high: float,
    n_trials: int,
    lambd: float = 4.0,
) -> np.ndarray:
    """Vectorized PERT/Beta sampling returning array of shape (n_trials,)."""
    span = high - low
    if span <= 1e-6:
        return np.full(n_trials, low, dtype=np.float64)
    alpha = 1.0 + lambd * ((mode - low) / span)
    beta = 1.0 + lambd * ((high - mode) / span)
    u = rng.beta(alpha, beta, size=n_trials)
    return low + u * span


def build_procurement_dag(
    *,
    equipment_family: str,
    quoted_lead_weeks: float | None = None,
    include_fwt: bool = True,
) -> nx.DiGraph:
    """Build canonical NetworkX CPM procurement DAG from Submittal Prep to Site Energization."""
    fab_a, fab_m, fab_b = _match_fab_prior(equipment_family, quoted_lead_weeks)
    fat_bounds = (1.5, 2.0, 3.5) if include_fwt else (0.5, 1.0, 2.0)

    g = nx.DiGraph()
    g.add_node("submittal_prep", pert=(2.0, 3.0, 5.0))
    g.add_node("engineer_review", pert=(2.0, 3.0, 5.0))
    g.add_node("afm_release", pert=(1.0, 1.5, 2.5))
    g.add_node("factory_fabrication", pert=(fab_a, fab_m, fab_b))
    g.add_node("fat", pert=fat_bounds)
    g.add_node("transit_rigging", pert=(1.5, 2.0, 4.0))
    g.add_node("site_pad_prep", pert=(4.0, 6.0, 10.0))
    g.add_node("site_energization", pert=(1.5, 2.0, 3.5))

    g.add_edges_from(
        [
            ("submittal_prep", "engineer_review"),
            ("engineer_review", "afm_release"),
            ("afm_release", "factory_fabrication"),
            ("factory_fabrication", "fat"),
            ("fat", "transit_rigging"),
            ("transit_rigging", "site_energization"),
            ("site_pad_prep", "site_energization"),
        ]
    )
    return g


def run_procurement_monte_carlo(
    *,
    vendor_id: str,
    equipment_family: str,
    target_energization_date: str,
    order_date: str = "2026-12-03",
    quoted_lead_weeks: float | None = None,
    p_rr: float = 0.15,
    include_fwt: bool = True,
    daily_delay_cost_usd: float = 500_000.0,
    n_trials: int = 10_000,
    seed: int = 42,
) -> DeliveryRiskReport:
    """Run 10,000-trial vectorized PERT/Beta simulation over the NetworkX procurement DAG."""
    t0 = time.perf_counter()
    order_dt = date.fromisoformat(order_date)
    target_dt = date.fromisoformat(target_energization_date)
    target_days = float((target_dt - order_dt).days)

    dag = build_procurement_dag(
        equipment_family=equipment_family,
        quoted_lead_weeks=quoted_lead_weeks,
        include_fwt=include_fwt,
    )
    rng = np.random.default_rng(seed)

    node_durations: dict[str, np.ndarray] = {}
    for node, attrs in dag.nodes(data=True):
        a, m, b = attrs["pert"]
        dur = _sample_pert(rng, a, m, b, n_trials)
        if node == "engineer_review" and p_rr > 0.0:
            # Revise-and-Resubmit loop penalty (re-submittal prep + second review cycle)
            rr_triggered = rng.random(n_trials) < float(p_rr)
            rr_extra = _sample_pert(rng, 2.0, 4.0, 7.0, n_trials)
            dur = dur + np.where(rr_triggered, rr_extra, 0.0)
        node_durations[node] = dur

    # Vectorized topological forward pass across CPM DAG
    finish_weeks: dict[str, np.ndarray] = {}
    for node in nx.topological_sort(dag):
        preds = list(dag.predecessors(node))
        if not preds:
            start = np.zeros(n_trials, dtype=np.float64)
        elif len(preds) == 1:
            start = finish_weeks[preds[0]]
        else:
            start = np.maximum.reduce([finish_weeks[p] for p in preds])
        finish_weeks[node] = start + node_durations[node]

    total_weeks = finish_weeks["site_energization"]
    total_days = total_weeks * 7.0

    p50_w, p80_w, p95_w = [float(v) for v in np.percentile(total_weeks, [50, 80, 95])]
    p50_dt = order_dt + timedelta(days=round(p50_w * 7.0))
    p80_dt = order_dt + timedelta(days=round(p80_w * 7.0))
    p95_dt = order_dt + timedelta(days=round(p95_w * 7.0))

    p80_days = p80_w * 7.0
    float_days_p80 = round(target_days - p80_days, 2)

    slip_days = np.maximum(0.0, total_days - target_days)
    prob_slip = float(np.mean(total_days > target_days))
    ecod = float(np.mean(slip_days) * float(daily_delay_cost_usd))

    # Sensitivity / risk drivers via correlation with total project duration
    total_std = float(np.std(total_weeks))
    raw_drivers: list[tuple[str, float, float, float, float]] = []
    sq_corr_sum = 0.0
    for node, dur in node_durations.items():
        node_std = float(np.std(dur))
        if total_std > 1e-9 and node_std > 1e-9:
            corr = float(np.corrcoef(dur, total_weeks)[0, 1])
        else:
            corr = 0.0
        corr_pos = max(0.0, corr)
        sq_corr_sum += corr_pos ** 2
        raw_drivers.append(
            (
                node,
                round(float(np.mean(dur)), 2),
                round(float(np.percentile(dur, 80)), 2),
                round(corr, 4),
                corr_pos ** 2,
            )
        )

    drivers: list[MonteCarloRiskDriver] = []
    for node, mean_w, p80_nw, corr, sq in raw_drivers:
        share = round(sq / sq_corr_sum, 4) if sq_corr_sum > 1e-9 else 0.0
        drivers.append(
            MonteCarloRiskDriver(
                node=node,
                mean_weeks=mean_w,
                p80_weeks=p80_nw,
                correlation=corr,
                variance_share=share,
            )
        )
    drivers.sort(key=lambda d: (-d.variance_share, -abs(d.correlation), d.node))

    sim_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return DeliveryRiskReport(
        vendor_id=vendor_id,
        equipment_family=equipment_family,
        order_date=order_date,
        target_energization_date=target_energization_date,
        p50_arrival_date=p50_dt.isoformat(),
        p80_arrival_date=p80_dt.isoformat(),
        p95_arrival_date=p95_dt.isoformat(),
        p50_total_weeks=round(p50_w, 2),
        p80_total_weeks=round(p80_w, 2),
        p95_total_weeks=round(p95_w, 2),
        critical_path_float_days_p80=float_days_p80,
        prob_energization_slip=round(prob_slip, 4),
        expected_cost_of_delay_usd=round(ecod, 2),
        daily_delay_cost_usd=round(float(daily_delay_cost_usd), 2),
        p_rr_used=round(float(p_rr), 4),
        simulation_ms=sim_ms,
        risk_drivers=drivers,
    )
