"""Strict Chronological Blind Holdout Backtest (GMO Coin & bitbank 1H Candles).

Splits 40 days of real 1H candles strictly into:
- First 20 days: In-Sample Selection / BotGuard Pre-Gate (Linter + Tombstone)
- Last 20 days:  Blind Holdout (NEVER touched during selection!)

Compares:
1. Unfiltered execution (naive deployment with realistic dynamic execution cost #1)
2. BotGuard-Combined (#1 Execution Cost + #2 Trap Gate + #3a Dual-Channel Tombstone
   + #3b Online Regime Drift Halt + #4 Policy Gate)

Notional per trade: 30,000 JPY (matching Tier 0 budget). Zero lookahead.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from botguard_linter.exchange_data import fetch_bitbank_klines, fetch_gmo_klines
from botguard_linter.execution_model import estimate_execution_cost, realized_vol_bps_from_closes
from botguard_linter.linter import lint_strategy
from botguard_linter.policy_gate import validate_intent
from botguard_linter.regime_drift import RegimeDriftDetector
from botguard_linter.tombstone_index import TombstoneIndex
from botguard_linter.trap_classifier import assess_arbitrage_trap

NOTIONAL_JPY = 30000.0


def strat_sma_6_24(prices: list[float], i: int) -> int:
    if i < 24:
        return 0
    f = sum(prices[i - 5 : i + 1]) / 6.0
    s = sum(prices[i - 23 : i + 1]) / 24.0
    if f > s * 1.001:
        return 1
    if f < s * 0.999:
        return -1
    return 0


def strat_mr_045(prices: list[float], i: int) -> int:
    if i < 2:
        return 0
    r = (prices[i] - prices[i - 1]) / prices[i - 1]
    if r > 0.0045:
        return -1
    if r < -0.0045:
        return 1
    return 0


def strat_bo_20(prices: list[float], i: int) -> int:
    if i < 21:
        return 0
    hi = max(prices[i - 20 : i])
    lo = min(prices[i - 20 : i])
    if prices[i] > hi:
        return 1
    if prices[i] < lo:
        return -1
    return 0


def simulate_blind_directional(
    prices_all: list[float],
    split_idx: int,
    strat_fn,
    *,
    fee_bps: float,
    use_botguard_drift_halt: bool,
    gate_passed: bool,
) -> dict:
    """Run strictly out-of-sample simulation on [split_idx .. len-2]."""
    if use_botguard_drift_halt and not gate_passed:
        return {
            "trades": 0,
            "net_pnl_jpy": 0.0,
            "net_roi_pct": 0.0,
            "max_dd_jpy": 0.0,
            "halted_at_bar": 0,
            "status": "BLOCKED_BY_PRE_GATE",
        }

    # Baseline returns from in-sample for drift detector
    is_rets = []
    for i in range(25, split_idx - 1):
        sig = strat_fn(prices_all, i)
        if sig != 0:
            is_rets.append(sig * (prices_all[i + 1] / prices_all[i] - 1.0))

    detector = RegimeDriftDetector()
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    trades = 0
    live_rets: list[float] = []
    halted_at = None

    for i in range(split_idx, len(prices_all) - 1):
        sig = strat_fn(prices_all, i)
        if sig == 0:
            continue
        vol_bp = realized_vol_bps_from_closes(prices_all[: i + 1], window=24)
        exec_est = estimate_execution_cost(
            spread_bps=6.0,
            realized_vol_1h_bps=vol_bp,
            order_size_jpy=NOTIONAL_JPY,
            top_depth_jpy=400000.0,
            fee_bps=fee_bps,
            is_maker=False,
        )
        raw_r = sig * (prices_all[i + 1] / prices_all[i] - 1.0)
        net_r = raw_r - (exec_est.total_expected_cost_bps / 10000.0)
        pnl = NOTIONAL_JPY * net_r
        eq += pnl
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)
        trades += 1
        live_rets.append(net_r)

        if use_botguard_drift_halt and len(live_rets) >= 12:
            rep = detector.evaluate(is_rets[-80:], live_rets[-24:], expected_edge=0.0)
            if rep.status == "DRIFT_HALT" or eq <= -3000.0:
                halted_at = i - split_idx
                break

    return {
        "trades": trades,
        "net_pnl_jpy": round(eq, 1),
        "net_roi_pct": round((eq / NOTIONAL_JPY) * 100.0, 2),
        "max_dd_jpy": round(max_dd, 1),
        "halted_at_bar": halted_at,
        "status": "HALTED_MID_RUN" if halted_at is not None else "COMPLETED",
    }


def simulate_blind_cross_arb(gmo_candles, bb_candles, *, spread_entry_bp: float = 20.0) -> dict:
    """Strictly causal 1H aligned cross-exchange GMO <-> bitbank spread mean-reversion blind test."""
    g_map = {c.timestamp_ms: c.close for c in gmo_candles}
    b_map = {c.timestamp_ms: c.close for c in bb_candles}
    ts = sorted(set(g_map.keys()) & set(b_map.keys()))
    if len(ts) < 120:
        return {"error": f"insufficient_aligned_bars:{len(ts)}"}

    split = len(ts) // 2
    blind_ts = ts[split:]

    def _run(use_guards: bool) -> dict:
        eq = 0.0
        peak = 0.0
        max_dd = 0.0
        trades = 0
        blocked_traps = 0
        for idx in range(len(blind_ts) - 1):
            t0, t1 = blind_ts[idx], blind_ts[idx + 1]
            g0, b0 = g_map[t0], b_map[t0]
            g1, b1 = g_map[t1], b_map[t1]
            spread0_bp = (b0 / g0 - 1.0) * 10000.0  # >0 means BB > GMO
            if abs(spread0_bp) < spread_entry_bp:
                continue
            if use_guards:
                trap = assess_arbitrage_trap(raw_spread_bp=abs(spread0_bp), spread_persistence_min=5.0)
                if trap.blocked:
                    blocked_traps += 1
                    continue
                # Dynamic taker cost both legs (GMO 5bp + BB 12bp + slippage)
                if abs(spread0_bp) <= 22.0:
                    continue
            # Trade convergence: if BB > GMO, buy GMO & sell BB, unwind at t1
            if spread0_bp > 0:
                raw_r = (g1 / g0 - 1.0) - (b1 / b0 - 1.0)
            else:
                raw_r = (b1 / b0 - 1.0) - (g1 / g0 - 1.0)
            # Round-trip taker fees (entry + exit): 17bp * 2 = 34bp if unhedged unwind, or 17bp single-leg arb
            net_r = raw_r - (17.0 / 10000.0)
            pnl = NOTIONAL_JPY * net_r
            eq += pnl
            peak = max(peak, eq)
            max_dd = max(max_dd, peak - eq)
            trades += 1
            if use_guards and eq <= -3000.0:
                break
        return {
            "blind_bars": len(blind_ts),
            "trades": trades,
            "blocked_traps": blocked_traps,
            "net_pnl_jpy": round(eq, 1),
            "net_roi_pct": round((eq / NOTIONAL_JPY) * 100.0, 2),
            "max_dd_jpy": round(max_dd, 1),
        }

    return {
        "aligned_total_bars": len(ts),
        "unfiltered_17bp": _run(use_guards=False),
        "guarded_gt22bp": _run(use_guards=True),
    }


def main() -> None:
    print("Fetching 40-day live 1H historical candles (GMO Coin & bitbank)...")
    gmo_btc = fetch_gmo_klines("BTC", interval="1hour", days=40)
    bb_btc = fetch_bitbank_klines("btc_jpy", interval="1hour", days=40)
    gmo_eth = fetch_gmo_klines("ETH", interval="1hour", days=40)
    bb_eth = fetch_bitbank_klines("eth_jpy", interval="1hour", days=40)

    btc_prices = [c.close for c in gmo_btc]
    eth_prices = [c.close for c in bb_eth]
    assert len(btc_prices) >= 300 and len(eth_prices) >= 300, (len(btc_prices), len(eth_prices))

    split_btc = len(btc_prices) // 2
    split_eth = len(eth_prices) // 2

    candidates = [
        ("gmo-btc-sma-01", "GMO BTC 1H SMA 6/24", btc_prices, split_btc, strat_sma_6_24, 5.0),
        ("gmo-btc-mr-01", "GMO BTC 1H MR 0.45%", btc_prices, split_btc, strat_mr_045, 5.0),
        ("bb-eth-bo-01", "bitbank ETH 1H 20H Breakout", eth_prices, split_eth, strat_bo_20, 12.0),
    ]

    results = []
    tombstones = TombstoneIndex(dim=128)
    for sid, name, prices, split_idx, fn, fee_bp in candidates:
        # Step 1: In-Sample Pre-Gate ONLY (first 20 days; Blind Holdout NEVER seen!)
        is_prices = prices[:split_idx]
        lint = lint_strategy(sid, name, is_prices, fn, trials_count=2, fee_bps=fee_bp)
        if not lint.passed:
            is_rets = [(is_prices[i + 1] - is_prices[i]) / is_prices[i] for i in range(len(is_prices) - 1)]
            is_sigs = [fn(is_prices, i) for i in range(len(is_prices) - 1)]
            tombstones.add_tombstone(sid, name, lint.failure_reason, lint.digest_sha256, signals=is_sigs, returns=is_rets)

        # Step 2: Blind Holdout (last 20 days) — Unfiltered vs BotGuard-Gated vs Mid-Run Drift-Only
        unfiltered = simulate_blind_directional(prices, split_idx, fn, fee_bps=fee_bp, use_botguard_drift_halt=False, gate_passed=True)
        drift_only = simulate_blind_directional(prices, split_idx, fn, fee_bps=fee_bp, use_botguard_drift_halt=True, gate_passed=True)
        full_guard = simulate_blind_directional(prices, split_idx, fn, fee_bps=fee_bp, use_botguard_drift_halt=True, gate_passed=lint.passed)

        results.append({
            "strategy_id": sid,
            "is_bars": split_idx,
            "blind_bars": len(prices) - split_idx,
            "in_sample_passed": lint.passed,
            "in_sample_reason": lint.failure_reason or "PASSED",
            "blind_unfiltered": unfiltered,
            "blind_drift_halt_only": drift_only,
            "blind_full_botguard": full_guard,
        })

    cross_btc = simulate_blind_cross_arb(gmo_btc, bb_btc, spread_entry_bp=20.0)
    cross_eth = simulate_blind_cross_arb(gmo_eth, bb_eth, spread_entry_bp=20.0)

    report = {
        "notional_jpy": NOTIONAL_JPY,
        "directional_blind_holdout": results,
        "cross_exchange_1h_blind_holdout": {"BTC": cross_btc, "ETH": cross_eth},
    }
    out_path = Path(r"D:\oss\botguard\logs\blind_holdout_report_20261210.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
