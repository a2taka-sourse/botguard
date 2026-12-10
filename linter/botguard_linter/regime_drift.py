"""Online Regime Drift Detector (BotGuard Module #3b).

Detects non-stationary edge decay before losses compound (kokoperi defense),
using pure Python stdlib:
1. Population Stability Index (PSI) between baseline and live return/vol distributions.
2. Reverse Sequential E-Process (anytime-valid test supermartingale for H1: edge < 0).
3. Pluggable DriftBackend interface ready for AIbox Weight-Space (Theta) drift scores.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, Sequence


class DriftBackend(Protocol):
    """Future hook for AIbox Weight-Space Learning (Theta) or MeJA drift backends."""

    def score_drift(self, baseline_meta: dict, live_meta: dict) -> float: ...


@dataclass(frozen=True)
class DriftReport:
    psi: float
    degradation_e_value: float
    external_drift_score: float | None
    status: str  # HEALTHY | WARN | DRIFT_HALT
    reason: str


def compute_psi(baseline: Sequence[float], live: Sequence[float], bins: int = 6) -> float:
    """Compute Laplace-smoothed Population Stability Index between baseline and live series."""
    if len(baseline) < 10 or len(live) < 5:
        return 0.0
    sb = sorted(baseline)
    raw_edges = [sb[int(len(sb) * i / bins)] for i in range(1, bins)]
    edges: list[float] = []
    for e in raw_edges:
        if not edges or e > edges[-1]:
            edges.append(e)
    n_bins = len(edges) + 1
    if n_bins < 2:
        return 0.0

    def _hist(vals: Sequence[float]) -> list[float]:
        counts = [0] * n_bins
        for v in vals:
            idx = 0
            for e in edges:
                if v > e:
                    idx += 1
                else:
                    break
            counts[idx] += 1
        n = len(vals)
        # Jeffreys / Laplace smoothing avoids log(0) blowups on small live windows
        return [(c + 0.5) / (n + 0.5 * n_bins) for c in counts]

    p = _hist(baseline)
    q = _hist(live)
    return sum((qi - pi) * math.log(qi / pi) for pi, qi in zip(p, q))


def compute_degradation_e_process(
    live_returns: Sequence[float],
    expected_edge: float,
    bet_fraction: float = 0.4,
) -> float:
    """Anytime-valid e-process testing whether live edge fell below expected_edge.

    Grows rapidly (> 20.0) when live returns systematically underperform expected_edge.
    """
    if not live_returns:
        return 1.0
    shortfalls = [expected_edge - r for r in live_returns if math.isfinite(r)]
    abs_vals = [abs(x) for x in shortfalls]
    scale = max((sum(abs_vals) / len(abs_vals)) if abs_vals else 1e-4, 1e-6)
    lam = max(0.05, min(0.75, bet_fraction))
    wealth = 1.0
    for s in shortfalls:
        wealth *= max(1e-6, 1.0 + lam * math.tanh(s / (2.0 * scale)))
        if wealth > 1e6:
            wealth = 1e6
    return wealth


class RegimeDriftDetector:
    """Monitors live strategy returns against baseline regime & optional Theta backend."""

    def __init__(
        self,
        psi_warn: float = 0.20,
        psi_halt: float = 0.35,
        e_halt: float = 20.0,
        external_backend: DriftBackend | None = None,
        external_halt_threshold: float = 0.70,
    ) -> None:
        self.psi_warn = psi_warn
        self.psi_halt = psi_halt
        self.e_halt = e_halt
        self.external_backend = external_backend
        self.external_halt_threshold = external_halt_threshold

    def evaluate(
        self,
        baseline_returns: Sequence[float],
        live_returns: Sequence[float],
        expected_edge: float = 0.0,
        baseline_meta: dict | None = None,
        live_meta: dict | None = None,
    ) -> DriftReport:
        psi = compute_psi(baseline_returns, live_returns)
        deg_e = compute_degradation_e_process(live_returns, expected_edge=expected_edge)
        ext_score: float | None = None
        if self.external_backend is not None:
            ext_score = float(self.external_backend.score_drift(baseline_meta or {}, live_meta or {}))

        if deg_e >= self.e_halt:
            status, reason = "DRIFT_HALT", f"degradation_e_process_breach({deg_e:.2f}>={self.e_halt})"
        elif psi >= self.psi_halt and deg_e >= 2.0:
            status, reason = "DRIFT_HALT", f"joint_psi_and_degradation_breach(psi={psi:.3f},e={deg_e:.2f})"
        elif ext_score is not None and ext_score >= self.external_halt_threshold:
            status, reason = "DRIFT_HALT", f"weight_space_drift_breach({ext_score:.3f})"
        elif psi >= self.psi_warn or deg_e >= (self.e_halt * 0.35):
            status, reason = "WARN", f"regime_shift_watch(psi={psi:.3f},e={deg_e:.2f})"
        else:
            status, reason = "HEALTHY", "within_baseline_regime"

        return DriftReport(
            psi=round(psi, 4),
            degradation_e_value=round(deg_e, 4),
            external_drift_score=round(ext_score, 4) if ext_score is not None else None,
            status=status,
            reason=reason,
        )
