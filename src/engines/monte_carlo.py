"""10,000-trial vectorized NumPy PERT/Beta Monte Carlo over a NetworkX CPM DAG."""

from __future__ import annotations

import time
from datetime import date, timedelta

import networkx as nx
import numpy as np

from src.schemas import DeliveryRiskReport, MonteCarloRiskDriver

# Eagerly initialize numpy.random C-extensions at import so first call avoids ~140ms lazy DLL load
_ = np.random.Generator(np.random.SFC64(0)).beta(2.0, 2.0, size=2)
_ = np.percentile(np.array([0.0, 1.0]), [50, 80, 95])

# 2026 OEM factory lead-time priors (optimistic, most_likely, pessimistic) in weeks
OEM_LEAD_PRIORS_2026: dict[str, tuple[float, float, float]] = {
    "eaton_prlx": (24.0, 28.0, 36.0),
    "eaton_magnum_ds": (28.0, 32.0, 38.0),
    "schneider_qed2": (42.0, 48.0, 58.0),
    "trane_rthd": (20.0, 24.0, 30.0),
    "trane_centravac": (22.0, 26.0, 34.0),
    "cat_3516c": (30.0, 36.0, 44.0),
}

_DAG_EDGES: list[tuple[str, str]] = [
    ("submittal_prep", "engineer_review"),
    ("engineer_review", "afm_release"),
    ("afm_release", "factory_fabrication"),
    ("factory_fabrication", "fat"),
    ("fat", "transit_rigging"),
    ("transit_rigging", "site_energization"),
    ("site_pad_prep", "site_energization"),
]

_BASE_DAG = nx.DiGraph(_DAG_EDGES)
_TOPO_ORDER: list[str] = list(nx.topological_sort(_BASE_DAG))
_PREDS: dict[str, list[str]] = {n: list(_BASE_DAG.predecessors(n)) for n in _TOPO_ORDER}
_NODE_INDEX: dict[str, int] = {n: i for i, n in enumerate(_TOPO_ORDER)}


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
    g.add_edges_from(_DAG_EDGES)
    return g


def _pert_params(pert_tuples: list[tuple[float, float, float]], lambd: float = 4.0):
    lows = np.array([t[0] for t in pert_tuples], dtype=np.float64)
    modes = np.array([t[1] for t in pert_tuples], dtype=np.float64)
    highs = np.array([t[2] for t in pert_tuples], dtype=np.float64)
    spans = np.maximum(highs - lows, 1e-6)
    alphas = 1.0 + lambd * ((modes - lows) / spans)
    betas = 1.0 + lambd * ((highs - modes) / spans)
    return lows, spans, alphas, betas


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

    fab_a, fab_m, fab_b = _match_fab_prior(equipment_family, quoted_lead_weeks)
    fat_bounds = (1.5, 2.0, 3.5) if include_fwt else (0.5, 1.0, 2.0)
    node_perts = {
        "submittal_prep": (2.0, 3.0, 5.0),
        "engineer_review": (2.0, 3.0, 5.0),
        "afm_release": (1.0, 1.5, 2.5),
        "factory_fabrication": (fab_a, fab_m, fab_b),
        "fat": fat_bounds,
        "transit_rigging": (1.5, 2.0, 4.0),
        "site_pad_prep": (4.0, 6.0, 10.0),
        "site_energization": (1.5, 2.0, 3.5),
    }

    rng = np.random.Generator(np.random.SFC64(seed))
    pert_list = [node_perts[n] for n in _TOPO_ORDER]
    lows, spans, alphas, betas = _pert_params(pert_list)

    # Single C-level batched PERT/Beta sample of shape (n_trials, n_nodes)
    u_all = rng.beta(alphas, betas, size=(n_trials, len(_TOPO_ORDER)))
    durs = (lows + u_all * spans).T  # shape (n_nodes, n_trials)

    if p_rr > 0.0:
        eng_idx = _NODE_INDEX["engineer_review"]
        rr_mask = rng.random(n_trials) < float(p_rr)
        n_rr = int(np.count_nonzero(rr_mask))
        if n_rr > 0:
            # Revise-and-Resubmit loop penalty (2w..4w..7w PERT)
            a_rr, m_rr, b_rr = 2.0, 4.0, 7.0
            sp_rr = b_rr - a_rr
            alpha_rr = 1.0 + 4.0 * ((m_rr - a_rr) / sp_rr)
            beta_rr = 1.0 + 4.0 * ((b_rr - m_rr) / sp_rr)
            durs[eng_idx, rr_mask] += a_rr + rng.beta(alpha_rr, beta_rr, size=n_rr) * sp_rr

    # Vectorized topological forward pass across CPM DAG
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
            for p_extra in preds[2:]:
                start = np.maximum(start, finish_weeks[_NODE_INDEX[p_extra]])
            finish_weeks[idx] = start + durs[idx]

    total_weeks = finish_weeks[_NODE_INDEX["site_energization"]]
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

    # Sensitivity / risk drivers via single vectorized matrix pass
    means = durs.mean(axis=1)
    p80s = np.percentile(durs, 80, axis=1)
    mat_c = durs - means[:, None]
    tot_c = total_weeks - float(total_weeks.mean())
    tot_ss = float(np.dot(tot_c, tot_c))
    node_ss = np.sum(mat_c * mat_c, axis=1)
    denom = np.sqrt(node_ss * tot_ss)
    corrs = np.where(denom > 1e-9, (mat_c @ tot_c) / np.where(denom > 1e-9, denom, 1.0), 0.0)
    sq_pos = np.square(np.maximum(0.0, corrs))
    sq_corr_sum = float(np.sum(sq_pos))

    drivers: list[MonteCarloRiskDriver] = []
    for idx, node in enumerate(_TOPO_ORDER):
        share = round(float(sq_pos[idx]) / sq_corr_sum, 4) if sq_corr_sum > 1e-9 else 0.0
        drivers.append(
            MonteCarloRiskDriver(
                node=node,
                mean_weeks=round(float(means[idx]), 2),
                p80_weeks=round(float(p80s[idx]), 2),
                correlation=round(float(corrs[idx]), 4),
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
