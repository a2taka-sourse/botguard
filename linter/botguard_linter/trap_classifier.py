"""Route-Closure Trap & Hedge Liquidation Risk Classifier (BotGuard Module #2).

Defends against the two classic arbitrage blowups documented in fleeting notes:
- dera2774: Huge spread (>10-50%) exists precisely because conversion/withdrawal is halted.
- muzineco: Theoretical spread is real, but hedge short gets liquidated before settlement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class TrapAssessment:
    trap_probability: float
    blocked: bool
    severity: str  # SAFE | CAUTION | ROUTE_CLOSED_TRAP | LIQUIDATION_RISK
    reasons: list[str]


def assess_arbitrage_trap(
    *,
    raw_spread_bp: float,
    spread_persistence_min: float = 0.0,
    depth_ratio_vs_median: float = 1.0,  # < 0.3 indicates orderbook collapse
    route_open: bool = True,
    withdrawal_enabled: bool = True,
    hedge_liq_distance_pct: float | None = None,  # % adverse move until short liquidation
    asset_daily_vol_pct: float = 5.0,
) -> TrapAssessment:
    """Score P(trap) using interpretable structural risk factors."""
    reasons: list[str] = []
    logit = -3.2  # base prior ~4% trap rate

    if not route_open:
        return TrapAssessment(1.0, True, "ROUTE_CLOSED_TRAP", ["exchange_or_bridge_route_closed"])
    if not withdrawal_enabled:
        return TrapAssessment(0.99, True, "ROUTE_CLOSED_TRAP", ["withdrawal_or_conversion_disabled"])

    # Spread magnitude: > 300bp (3%) in liquid spot is highly suspicious
    if raw_spread_bp > 300.0:
        logit += min(5.0, (raw_spread_bp - 300.0) / 150.0 + 2.2)
        reasons.append(f"abnormal_spread_{raw_spread_bp:.0f}bp")
    elif raw_spread_bp > 120.0:
        logit += 1.0
        reasons.append(f"elevated_spread_{raw_spread_bp:.0f}bp")

    # Persistence: real arbs close in seconds/minutes; persistent large spreads signal broken rails
    if raw_spread_bp > 100.0 and spread_persistence_min >= 15.0:
        logit += min(3.0, spread_persistence_min / 15.0)
        reasons.append(f"persistent_spread_{spread_persistence_min:.0f}m")

    # Collapsed depth
    if depth_ratio_vs_median < 0.35:
        logit += 1.8
        reasons.append(f"collapsed_depth_{depth_ratio_vs_median:.2f}x")

    # Hedge liquidation check (muzineco gate): require >= 4x daily vol buffer
    if hedge_liq_distance_pct is not None:
        required_buffer = max(15.0, 4.0 * asset_daily_vol_pct)
        if hedge_liq_distance_pct < required_buffer:
            reasons.append(
                f"insufficient_hedge_margin({hedge_liq_distance_pct:.1f}%<{required_buffer:.1f}%)"
            )
            return TrapAssessment(
                trap_probability=0.95,
                blocked=True,
                severity="LIQUIDATION_RISK",
                reasons=reasons,
            )

    prob = 1.0 / (1.0 + math.exp(-logit))
    if prob >= 0.65:
        return TrapAssessment(round(prob, 4), True, "ROUTE_CLOSED_TRAP", reasons or ["high_trap_score"])
    if prob >= 0.30:
        return TrapAssessment(round(prob, 4), False, "CAUTION", reasons or ["moderate_trap_score"])
    return TrapAssessment(round(prob, 4), False, "SAFE", reasons or ["route_healthy"])
