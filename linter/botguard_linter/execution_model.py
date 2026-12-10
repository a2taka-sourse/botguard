"""Data-Driven Execution Quality & Adverse Selection Estimator (BotGuard Module #1).

Replaces static fill_probability / adverse_selection_bps constants with
empirical estimates driven by realized volatility, bid-ask spread, and book depth
(aobathree defense: fill-conditioned distribution).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class ExecutionEstimate:
    fill_probability: float
    adverse_selection_bps: float
    impact_bps: float
    total_expected_cost_bps: float


def estimate_execution_cost(
    *,
    spread_bps: float,
    realized_vol_1h_bps: float,
    order_size_jpy: float,
    top_depth_jpy: float,
    book_imbalance: float = 0.0,  # -1 (ask heavy) to +1 (bid heavy), signed in trade direction
    fee_bps: float = 10.0,
    is_maker: bool = True,
) -> ExecutionEstimate:
    """Estimate fill probability, adverse selection, and market impact in bps."""
    depth_ratio = order_size_jpy / max(top_depth_jpy, 1.0)

    if not is_maker:
        # Taker fills with ~100% probability if depth suffices, paying half-spread + impact
        fill_p = 1.0 if depth_ratio <= 1.0 else max(0.2, 1.0 / depth_ratio)
        impact = max(0.0, spread_bps * 0.5 + 12.0 * (depth_ratio ** 1.2))
        adverse = max(0.5, 0.06 * realized_vol_1h_bps)
    else:
        # Maker fill probability drops when spread is wide or order is large vs book
        # and rises (adversely!) when volatility spikes or book imbalance pushes against you.
        base_fill = 0.72 * math.exp(-0.015 * max(0.0, spread_bps)) / (1.0 + 0.6 * depth_ratio)
        imb_adj = max(0.5, min(1.3, 1.0 - 0.25 * book_imbalance))
        fill_p = max(0.05, min(0.95, base_fill * imb_adj))
        # Adverse selection scales with short-term vol and adverse book imbalance
        adverse = max(1.0, 0.14 * realized_vol_1h_bps * (1.0 + max(0.0, -book_imbalance) * 0.5))
        impact = max(0.0, 2.0 * depth_ratio)

    total_cost = fee_bps + adverse + impact
    return ExecutionEstimate(
        fill_probability=round(fill_p, 4),
        adverse_selection_bps=round(adverse, 2),
        impact_bps=round(impact, 2),
        total_expected_cost_bps=round(total_cost, 2),
    )


def realized_vol_bps_from_closes(closes: Sequence[float], window: int = 24) -> float:
    """Compute rolling 1-bar realized volatility in bps from close prices."""
    pts = list(closes[-max(window + 1, 3):])
    if len(pts) < 3:
        return 30.0
    rets = [(pts[i + 1] / pts[i] - 1.0) * 10000.0 for i in range(len(pts) - 1) if pts[i] > 0]
    if len(rets) < 2:
        return 30.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return round(math.sqrt(max(var, 0.0)), 2)
