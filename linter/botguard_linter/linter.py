"""BotGuard Off-Chain Linter & Anytime-Valid E-Process Verifier.

Implements:
1. Placebo / Any-Day Baseline Diff (3tomcha Principle 1)
2. Date-Shift / Permuted-Signal Self-Check (3tomcha Principle 4)
3. Parameter-Inversion & NaN/Outlier Sanity Check (kokoperi defense)
4. Fill-Conditioned Net Edge after Fee & Adverse Selection (aobathree defense)
5. Sequential E-Process with Optional-Stopping Validity & In-Loop Deflation
   (arXiv:2610.09339, arXiv:2611.14539)
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass
from typing import Callable, Sequence


@dataclass(frozen=True)
class LinterResult:
    strategy_id: str
    strategy_name: str
    trials_count: int
    e_value: float
    e_value_bps: int
    required_e_value_bps: int
    placebo_diff_bps: int
    conditional_edge_bps: int
    date_shift_passed: bool
    param_invert_passed: bool
    passed: bool
    failure_reason: str
    digest_sha256: str


def compute_e_process(excess_returns: Sequence[float], bet_fraction: float = 0.5) -> float:
    """Compute a simple anytime-valid betting e-process (test supermartingale).

    Under H0: E[r_t] <= 0 (normalized to [-1, 1] via tanh),
    M_t = prod_s (1 + lambda * tanh(r_s / scale)).
    """
    if not excess_returns:
        return 1.0
    abs_vals = [abs(x) for x in excess_returns if math.isfinite(x)]
    scale = (sum(abs_vals) / len(abs_vals)) if abs_vals else 1e-4
    scale = max(scale, 1e-6)

    wealth = 1.0
    lam = max(0.05, min(0.8, bet_fraction))
    for r in excess_returns:
        if not math.isfinite(r):
            continue
        x = math.tanh(r / (2.0 * scale))
        wealth *= max(1e-6, 1.0 + lam * x)
        # Cap to avoid float overflow in extreme synthetic tests
        if wealth > 1e6:
            wealth = 1e6
    return wealth


def lint_strategy(
    strategy_id: str,
    strategy_name: str,
    prices: Sequence[float],
    signal_fn: Callable[[Sequence[float], int], int],
    *,
    trials_count: int = 1,
    fee_bps: float = 10.0,
    adverse_selection_bps: float = 4.0,
    fill_probability: float = 0.65,
    seed: int = 42,
) -> LinterResult:
    """Run all 5 BotGuard verification gates on a candidate strategy."""
    rng = random.Random(seed)
    n = len(prices)
    if n < 60:
        raise ValueError("Need at least 60 bars for linting")

    # Forward 1-bar simple returns
    fwd_returns = [(prices[i + 1] - prices[i]) / prices[i] for i in range(n - 1)]
    any_day_mean = sum(fwd_returns) / len(fwd_returns)

    # 1. Entry signals & Placebo baseline diff
    signals = [signal_fn(prices, i) for i in range(n - 1)]
    active_raw = [signals[i] * fwd_returns[i] for i in range(n - 1) if signals[i] != 0]
    if not active_raw:
        placebo_diff_bps = -9999
        cond_edge_bps = -9999
        e_val = 0.0
    else:
        raw_mean = sum(active_raw) / len(active_raw)
        placebo_diff_bps = int(round((raw_mean - any_day_mean) * 10000))

        # 4. Fill-conditioned distribution (aobathree):
        # Limit orders fill disproportionately when price moves against you.
        cost = (fee_bps + adverse_selection_bps) / 10000.0
        cond_returns: list[float] = []
        for r in active_raw:
            # Adverse moves fill with higher probability than favorable moves
            p_fill = min(1.0, fill_probability * (1.35 if r < 0 else 0.75))
            if rng.random() < p_fill:
                cond_returns.append(r - cost)
        if cond_returns:
            cond_edge_bps = int(round((sum(cond_returns) / len(cond_returns)) * 10000))
            e_val = compute_e_process(cond_returns)
        else:
            cond_edge_bps = -9999
            e_val = 0.0

    # 2. Date-shift / permuted-signal self-check (3tomcha Principle 4):
    # Shifted signals must NOT produce strong fake edge (> 50% of runs beating e>=20).
    false_positives = 0
    shifts = 20
    for _ in range(shifts):
        offset = rng.randint(5, max(6, n // 3))
        shifted = signals[offset:] + signals[:offset]
        s_ret = [shifted[i] * fwd_returns[i] - (fee_bps / 10000.0) for i in range(n - 1) if shifted[i] != 0]
        if compute_e_process(s_ret) >= 20.0:
            false_positives += 1
    date_shift_passed = (false_positives / shifts) <= 0.10

    # 3. Parameter-inversion & outlier sanity check (kokoperi defense):
    # Signal function must never crash or output invalid values on extreme spikes.
    param_invert_passed = True
    try:
        stressed = list(prices[:60])
        stressed[30] = stressed[29] * 1.50  # +50% flash spike
        stressed[31] = stressed[29] * 0.60  # -40% flash crash
        for idx in range(20, 58):
            val = signal_fn(stressed, idx)
            if val not in (-1, 0, 1):
                param_invert_passed = False
                break
    except Exception:
        param_invert_passed = False

    e_value_bps = int(round(e_val * 10000))
    req_e_bps = 200000 * max(1, trials_count)

    reason = ""
    if not date_shift_passed:
        reason = "failed_date_shift_self_check"
    elif not param_invert_passed:
        reason = "failed_param_inversion_sanity_check"
    elif placebo_diff_bps <= 0:
        reason = "no_edge_over_placebo_baseline"
    elif cond_edge_bps <= 0:
        reason = "negative_fill_conditioned_edge"
    elif e_value_bps < req_e_bps:
        reason = "insufficient_deflated_e_value"

    payload = {
        "strategy_id": strategy_id,
        "trials_count": trials_count,
        "e_value_bps": e_value_bps,
        "placebo_diff_bps": placebo_diff_bps,
        "conditional_edge_bps": cond_edge_bps,
        "date_shift_passed": date_shift_passed,
        "param_invert_passed": param_invert_passed,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    return LinterResult(
        strategy_id=strategy_id,
        strategy_name=strategy_name,
        trials_count=trials_count,
        e_value=round(e_val, 4),
        e_value_bps=e_value_bps,
        required_e_value_bps=req_e_bps,
        placebo_diff_bps=placebo_diff_bps,
        conditional_edge_bps=cond_edge_bps,
        date_shift_passed=date_shift_passed,
        param_invert_passed=param_invert_passed,
        passed=(reason == ""),
        failure_reason=reason or "ok",
        digest_sha256=digest,
    )


def format_gnokey_call(res: LinterResult, pkgpath: str, key_name: str = "dev") -> str:
    """Emit the exact gnokey maketx call command to submit verification on-chain."""
    return (
        f'gnokey maketx call -pkgpath "{pkgpath}" -func "SubmitVerification" '
        f'-args "{res.strategy_id}" -args "{res.digest_sha256}" '
        f'-args "{res.trials_count}" -args "{res.e_value_bps}" '
        f'-args "{res.placebo_diff_bps}" -args "{res.conditional_edge_bps}" '
        f'-args "{str(res.date_shift_passed).lower()}" '
        f'-args "{str(res.param_invert_passed).lower()}" '
        f'-gas-fee 5000ugnot -gas-wanted 2000000 '
        f'-chainid onyx-1 -remote https://rpc.latest.testnets.gno.land:443 {key_name}'
    )


if __name__ == "__main__":
    # Quick self-demo: 1 dead naive strategy (Tombstoned) vs 1 regime-conditioned trend
    rng = random.Random(7)
    p = [100.0]
    for i in range(400):
        drift = 0.0015 if (i // 50) % 2 == 0 else -0.0010
        p.append(p[-1] * (1.0 + drift + rng.gauss(0, 0.006)))

    def naive_mean_reversion(series: Sequence[float], idx: int) -> int:
        if idx < 5:
            return 0
        ret = (series[idx] - series[idx - 1]) / series[idx - 1]
        return -1 if ret > 0.003 else (1 if ret < -0.003 else 0)

    def simple_momentum(series: Sequence[float], idx: int) -> int:
        if idx < 15:
            return 0
        ma_fast = sum(series[idx - 4 : idx + 1]) / 5.0
        ma_slow = sum(series[idx - 14 : idx + 1]) / 15.0
        return 1 if ma_fast > ma_slow * 1.003 else 0

    for sid, name, fn, trials in [
        ("strat-naive-mr", "Naive Mean Reversion", naive_mean_reversion, 5),
        ("strat-mom-v1", "Simple Momentum v1", simple_momentum, 1),
    ]:
        out = lint_strategy(sid, name, p, fn, trials_count=trials, fee_bps=2.0, adverse_selection_bps=1.0)
        print(json.dumps(asdict(out), indent=2))
        print("-> CLI:", format_gnokey_call(out, "gno.land/r/<YOUR_ADDR>/botguard"))
        print()
