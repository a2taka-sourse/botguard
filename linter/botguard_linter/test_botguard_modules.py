"""End-to-End Verification Suite for all 4 BotGuard ML/Audit Modules.

Tests Modules #1-#4 on real GMO Coin 1H BTC candles + adversarial scenarios:
- #3a: Dual-Channel (Text + Behavioral) 4-bit TurboQuant Tombstone catches LLM paraphrase clones
- #3b: Online Regime Drift Detector (PSI + Reverse E-Process + Theta backend hook)
- #1:  Data-Driven Execution Quality & Adverse Selection Estimator
- #2:  Route-Closure Trap & Hedge Liquidation Classifier
- #4:  Zero-Key-Exposure Intent Gate & Property-Based Legal Filter
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from botguard_linter.exchange_data import fetch_gmo_klines
from botguard_linter.execution_model import estimate_execution_cost, realized_vol_bps_from_closes
from botguard_linter.policy_gate import validate_intent
from botguard_linter.regime_drift import RegimeDriftDetector
from botguard_linter.tombstone_index import TombstoneIndex
from botguard_linter.trap_classifier import assess_arbitrage_trap


def sma_6_24(prices: list[float], idx: int) -> int:
    if idx < 24:
        return 0
    fast = sum(prices[idx - 5 : idx + 1]) / 6.0
    slow = sum(prices[idx - 23 : idx + 1]) / 24.0
    if fast > slow * 1.001:
        return 1
    if fast < slow * 0.999:
        return -1
    return 0


def main() -> None:
    candles = fetch_gmo_klines("BTC", interval="1hour", days=10)
    prices = [c.close for c in candles]
    assert len(prices) >= 60, f"Expected >=60 live GMO candles, got {len(prices)}"
    returns = [(prices[i + 1] - prices[i]) / prices[i] for i in range(len(prices) - 1)]
    signals = [sma_6_24(prices, i) for i in range(len(prices) - 1)]

    # --- TEST #3a: Dual-Channel 4-bit Tombstone (Paraphrase Clone Defense) ---
    idx = TombstoneIndex(dim=128)
    idx.add_tombstone(
        strategy_id="gmo-btc-sma-01",
        description="GMO BTC 1H SMA 6/24 trend crossover",
        failure_reason="negative_fill_conditioned_edge",
        digest_sha256="b10210b26c9608583c5d310a3171676dc1d7411fb8eff6df49e649c7659bd703",
        signals=signals,
        returns=returns,
    )
    # Completely paraphrased name/description, same underlying signal behavior
    paraphrase = idx.check_duplicate(
        "Quantum Adaptive Harvester Alpha v9 (completely novel architecture)",
        signals=signals,
        returns=returns,
    )
    assert paraphrase["blocked"] is True, f"Paraphrase clone bypassed: {paraphrase}"
    assert paraphrase["match_channel"] == "behavioral_clone", paraphrase
    assert paraphrase["max_similarity"] < 0.30, paraphrase
    assert paraphrase["behavior_similarity"] >= 0.95, paraphrase

    # Truly distinct behavior (inverted signals) should NOT be blocked as behavioral clone
    inv_signals = [-s for s in signals]
    distinct = idx.check_duplicate("Opposite Counter-Trend Experimental", signals=inv_signals, returns=returns)
    assert distinct["blocked"] is False, f"Distinct strategy falsely blocked: {distinct}"

    # --- TEST #3b: Online Regime Drift Detector (+ Theta backend hook) ---
    detector = RegimeDriftDetector()
    # Use actual live GMO BTC returns split chronologically (in-regime vs degraded shock)
    mid = len(returns) // 2
    baseline_r = returns[:mid]
    healthy_live = returns[mid : mid + 40]
    collapsed_live = [r - 0.005 for r in returns[mid : mid + 40]]
    r_ok = detector.evaluate(baseline_r, healthy_live, expected_edge=0.0)
    r_halt = detector.evaluate(baseline_r, collapsed_live, expected_edge=0.0)
    assert r_ok.status in ("HEALTHY", "WARN"), r_ok
    assert r_halt.status == "DRIFT_HALT", r_halt

    # --- TEST #1: Data-Driven Execution Quality Estimator on Real GMO Vol ---
    real_vol_bp = realized_vol_bps_from_closes(prices, window=24)
    calm = estimate_execution_cost(
        spread_bps=4.0, realized_vol_1h_bps=real_vol_bp, order_size_jpy=10000, top_depth_jpy=500000, fee_bps=-1.0
    )
    stressed = estimate_execution_cost(
        spread_bps=25.0, realized_vol_1h_bps=real_vol_bp * 3.0, order_size_jpy=30000, top_depth_jpy=40000, book_imbalance=-0.8, fee_bps=-1.0
    )
    assert stressed.adverse_selection_bps > calm.adverse_selection_bps, (calm, stressed)
    assert stressed.fill_probability < calm.fill_probability, (calm, stressed)

    # --- TEST #2: Route-Closure Trap & Hedge Liquidation Classifier ---
    safe_arb = assess_arbitrage_trap(raw_spread_bp=28.0, spread_persistence_min=1.0, depth_ratio_vs_median=0.95)
    dera_trap = assess_arbitrage_trap(raw_spread_bp=1800.0, spread_persistence_min=45.0, depth_ratio_vs_median=0.15)
    muzineco_liq = assess_arbitrage_trap(raw_spread_bp=65.0, hedge_liq_distance_pct=8.0, asset_daily_vol_pct=5.0)
    assert safe_arb.blocked is False and safe_arb.severity == "SAFE", safe_arb
    assert dera_trap.blocked is True and dera_trap.severity == "ROUTE_CLOSED_TRAP", dera_trap
    assert muzineco_liq.blocked is True and muzineco_liq.severity == "LIQUIDATION_RISK", muzineco_liq

    # --- TEST #4: Zero-Key Intent Gate & Property-Based Legal Filter ---
    ok_intent = validate_intent(
        {
            "venue": "gmo_coin",
            "symbol": "BTC",
            "side": "BUY",
            "notional_jpy": 5000,
            "strategy_digest_sha256": "abc123approved",
            "note": "domestic spot maker",
        },
        allowed_venues={"gmo_coin", "bitbank"},
        approved_strategy_hashes={"abc123approved"},
    )
    bad_clone = validate_intent(
        {
            "venue": "gmo_coin",
            "symbol": "EVENT_YES",
            "notional_jpy": 5000,
            "strategy_digest_sha256": "abc123approved",
            "note": "renamed binary outcome yes/no market mirror",
        },
        allowed_venues={"gmo_coin"},
        approved_strategy_hashes={"abc123approved"},
    )
    assert ok_intent.approved is True and len(ok_intent.intent_hash) == 64, ok_intent
    assert bad_clone.approved is False and "prohibited_binary_wager_clone" in bad_clone.violations, bad_clone

    summary = {
        "live_gmo_btc_bars": len(prices),
        "live_24h_vol_bps": real_vol_bp,
        "module_3a_paraphrase_clone": paraphrase,
        "module_3b_drift_healthy": r_ok.status,
        "module_3b_drift_collapsed": {"status": r_halt.status, "psi": r_halt.psi, "deg_e": r_halt.degradation_e_value},
        "module_1_exec_calm_vs_stressed": {"calm_cost_bp": calm.total_expected_cost_bps, "stressed_cost_bp": stressed.total_expected_cost_bps},
        "module_2_traps": {"safe": safe_arb.severity, "dera_trap": dera_trap.severity, "muzineco_liq": muzineco_liq.severity},
        "module_4_policy_gate": {"ok_approved": ok_intent.approved, "clone_blocked": not bad_clone.approved, "clone_violations": bad_clone.violations},
    }
    print("ALL 4 BOTGUARD MODULES PASSED!")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
