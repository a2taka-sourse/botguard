#!/usr/bin/env python3
"""
Track B: Hyperliquid Perp-Index Basis Spike (3x-5x) Strict Blind Holdout Backtest
Tests whether extreme negative/positive Perp-Oracle basis (`premium` in fundingHistory)
after liquidation cascades yields positive out-of-sample alpha at 3x-5x leverage,
with realistic Hyperliquid fees (taker 0.045% / maker 0.015%), slippage, funding cost,
and BotGuard RegimeDriftDetector + estimate_execution_cost guards.
"""
import json
import math
import os
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from regime_drift import RegimeDriftDetector
from execution_model import estimate_execution_cost, realized_vol_bps_from_closes

HL_URL = "https://api.hyperliquid.xyz/info"
JST = timezone(timedelta(hours=9))

COINS = ["BTC", "ETH", "SOL", "SUI", "DOGE", "XRP", "AVAX", "ARB", "LINK", "AAVE", "HYPE", "LTC"]
DAYS = 60
TAKER_FEE_BPS = 4.5   # 4.5 bps per side
MAKER_FEE_BPS = 1.5   # 1.5 bps per side
INITIAL_CAPITAL_USD = 200.0
USD_JPY = 150.0


def hl_post(payload, retries=4):
    data = json.dumps(payload).encode()
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                HL_URL,
                data=data,
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-HL-Basis/1.0"},
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.4 * (2 ** attempt))
            else:
                raise


def fetch_coin_series(coin, start_ms, end_ms):
    f_rows = []
    cur = start_ms
    while cur < end_ms:
        batch = hl_post({"type": "fundingHistory", "coin": coin, "startTime": cur, "endTime": end_ms})
        if not batch:
            break
        f_rows.extend(batch)
        last_t = batch[-1]["time"]
        if last_t <= cur or len(batch) < 400:
            break
        cur = last_t + 1

    candles = hl_post({
        "type": "candleSnapshot",
        "req": {"coin": coin, "interval": "1h", "startTime": start_ms, "endTime": end_ms},
    })

    f_by_hr = {}
    for r in f_rows:
        hr = int(r["time"]) // 3_600_000
        f_by_hr[hr] = {
            "premium": float(r["premium"]),
            "funding": float(r["fundingRate"]),
            "time": int(r["time"]),
        }

    aligned = []
    for c in candles:
        hr = int(c["t"]) // 3_600_000
        if hr in f_by_hr:
            aligned.append({
                "hr": hr,
                "ts": int(c["t"]),
                "open": float(c["o"]),
                "high": float(c["h"]),
                "low": float(c["l"]),
                "close": float(c["c"]),
                "vol": float(c["v"]),
                "premium": f_by_hr[hr]["premium"],
                "funding": f_by_hr[hr]["funding"],
            })
    aligned.sort(key=lambda x: x["hr"])
    return aligned


def simulate_strategy(
    bars,
    prem_thresh_bp,
    hold_hours,
    leverage,
    direction_mode,
    fee_bps_per_side,
    use_botguard=True,
    stop_loss_pct=0.06,
    baseline_trade_rets=None,
):
    equity = INITIAL_CAPITAL_USD
    peak_eq = equity
    max_dd = 0.0
    trades = []
    drift_det = RegimeDriftDetector(psi_warn=0.25, psi_halt=0.45, e_halt=20.0)
    halted_signals = 0

    i = 25
    while i < len(bars) - hold_hours - 1:
        b = bars[i]
        prem_bp = b["premium"] * 10000.0

        signal = 0
        if prem_bp <= -prem_thresh_bp:
            signal = 1
        elif direction_mode == "both" and prem_bp >= prem_thresh_bp:
            signal = -1

        if signal == 0:
            i += 1
            continue

        # BotGuard #3b: RegimeDriftDetector on live trade returns vs baseline
        if use_botguard and baseline_trade_rets and len(trades) >= 4:
            live_rets = [t["raw_ret"] for t in trades[-12:]]
            rep = drift_det.evaluate(baseline_trade_rets, live_rets, expected_edge=0.001)
            if rep.status == "DRIFT_HALT":
                halted_signals += 1
                i += 1
                continue

        # BotGuard #1: ExecutionModel cost & adverse selection filter
        closes_win = [bars[k]["close"] for k in range(i - 24, i + 1)]
        vol_1h_bps = realized_vol_bps_from_closes(closes_win, window=24)
        order_jpy = equity * leverage * USD_JPY
        top_depth_jpy = max(500_000.0, b["vol"] * b["close"] * 0.02 * USD_JPY)
        ex = estimate_execution_cost(
            spread_bps=4.0,
            realized_vol_1h_bps=vol_1h_bps,
            order_size_jpy=order_jpy,
            top_depth_jpy=top_depth_jpy,
            fee_bps=fee_bps_per_side,
            is_maker=(fee_bps_per_side <= 2.0),
        )
        if use_botguard and ex.total_expected_cost_bps > 35.0:
            halted_signals += 1
            i += 1
            continue

        entry_px = bars[i + 1]["open"]
        exit_px = bars[i + 1 + hold_hours]["open"]
        liq_dist = 0.85 / leverage
        liquidated = False
        for k in range(i + 1, i + 1 + hold_hours):
            dd_move = ((bars[k]["low"] - entry_px) / entry_px) if signal == 1 else ((entry_px - bars[k]["high"]) / entry_px)
            if dd_move <= -liq_dist:
                liquidated = True
                break
            if dd_move <= -stop_loss_pct:
                exit_px = entry_px * (1.0 - stop_loss_pct) if signal == 1 else entry_px * (1.0 + stop_loss_pct)
                break

        if liquidated:
            roe = -0.90
            raw_ret = -0.90 / leverage
        else:
            raw_ret = ((exit_px - entry_px) / entry_px) * signal
            fund_sum = sum(bars[k]["funding"] for k in range(i + 1, i + 1 + hold_hours))
            fund_cost = fund_sum * signal
            round_trip_cost = (2.0 * ex.total_expected_cost_bps / 10000.0) + fund_cost
            roe = (raw_ret - round_trip_cost) * leverage

        equity = max(1.0, equity + equity * roe)
        peak_eq = max(peak_eq, equity)
        max_dd = max(max_dd, (peak_eq - equity) / peak_eq)
        trades.append({"ts": b["ts"], "prem_bp": round(prem_bp, 2), "signal": signal, "raw_ret": raw_ret, "roe_pct": round(roe * 100, 2), "liq": liquidated})
        i += hold_hours + 1

    total_ret_pct = (equity / INITIAL_CAPITAL_USD - 1.0) * 100.0
    win_rate = (100.0 * sum(1 for t in trades if t["roe_pct"] > 0) / len(trades)) if trades else 0.0
    return {
        "trades": len(trades),
        "win_rate_pct": round(win_rate, 1),
        "total_ret_pct": round(total_ret_pct, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "final_equity_usd": round(equity, 2),
        "liquidations": sum(1 for t in trades if t["liq"]),
        "halted_signals": halted_signals,
        "trade_raw_rets": [t["raw_ret"] for t in trades],
    }


def main():
    t0 = time.time()
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - DAYS * 86400 * 1000

    print(f"Fetching {DAYS}d Hyperliquid 1h candles + premium history for {len(COINS)} coins...")
    dataset = {}
    for c in COINS:
        try:
            bars = fetch_coin_series(c, start_ms, end_ms)
            if len(bars) >= 400:
                dataset[c] = bars
                prems = [abs(b["premium"]) * 10000 for b in bars]
                print(f"  {c:5s}: {len(bars)} bars | p95 |prem|={sorted(prems)[int(0.95*len(prems))]:.1f}bp | max={max(prems):.1f}bp")
        except Exception as e:
            print(f"  {c:5s}: ERR {e}")

    param_grid = [
        (thresh, hold, mode)
        for thresh in (6.0, 10.0, 15.0, 20.0)
        for hold in (1, 3, 6, 12)
        for mode in ("neg_only", "both")
    ]

    passed_3x = []
    passed_5x = []
    all_coin_results = []

    for coin, bars in dataset.items():
        mid = len(bars) // 2
        is_bars = bars[:mid]
        oos_bars = bars[mid:]

        best_is = None
        best_cfg = None
        for thresh, hold, mode in param_grid:
            res_is = simulate_strategy(is_bars, thresh, hold, 3.0, mode, TAKER_FEE_BPS, use_botguard=True)
            if res_is["trades"] >= 4 and res_is["total_ret_pct"] > 5.0 and res_is["max_dd_pct"] < 25.0:
                score = res_is["total_ret_pct"] - 0.5 * res_is["max_dd_pct"]
                if best_is is None or score > best_is[0]:
                    best_is = (score, res_is)
                    best_cfg = (thresh, hold, mode)

        if best_cfg is None:
            all_coin_results.append({"coin": coin, "status": "IS_REJECTED"})
            continue

        thresh, hold, mode = best_cfg
        base_rets = best_is[1]["trade_raw_rets"]
        oos_3x_bg = simulate_strategy(oos_bars, thresh, hold, 3.0, mode, TAKER_FEE_BPS, use_botguard=True, baseline_trade_rets=base_rets)
        oos_3x_raw = simulate_strategy(oos_bars, thresh, hold, 3.0, mode, TAKER_FEE_BPS, use_botguard=False)
        oos_5x_bg = simulate_strategy(oos_bars, thresh, hold, 5.0, mode, TAKER_FEE_BPS, use_botguard=True, baseline_trade_rets=base_rets)

        # strip raw list before saving
        is_clean = {k: v for k, v in best_is[1].items() if k != "trade_raw_rets"}
        for d in (oos_3x_bg, oos_3x_raw, oos_5x_bg):
            d.pop("trade_raw_rets", None)

        row = {
            "coin": coin,
            "status": "IS_SELECTED",
            "cfg": {"thresh_bp": thresh, "hold_h": hold, "mode": mode},
            "is_3x": is_clean,
            "oos_3x_botguard": oos_3x_bg,
            "oos_3x_unfiltered": oos_3x_raw,
            "oos_5x_botguard": oos_5x_bg,
        }
        all_coin_results.append(row)
        if oos_3x_bg["total_ret_pct"] > 0 and oos_3x_bg["trades"] >= 2:
            passed_3x.append(row)
        if oos_5x_bg["total_ret_pct"] > 0 and oos_5x_bg["trades"] >= 2:
            passed_5x.append(row)

    print("\n=== BLIND HOLDOUT RESULTS (Second 30d OOS) ===")
    for r in all_coin_results:
        if r["status"] == "IS_REJECTED":
            print(f"  {r['coin']:5s}: IS_REJECTED (no qualifying basis-spike edge in first 30d)")
        else:
            c = r["cfg"]
            o3 = r["oos_3x_botguard"]
            o3u = r["oos_3x_unfiltered"]
            o5 = r["oos_5x_botguard"]
            print(
                f"  {r['coin']:5s} cfg=({c['thresh_bp']}bp,{c['hold_h']}h,{c['mode']:8s}) | "
                f"IS_3x={r['is_3x']['total_ret_pct']:+6.2f}% ({r['is_3x']['trades']}tr) | "
                f"OOS_3x_BG={o3['total_ret_pct']:+6.2f}% (tr={o3['trades']}, DD={o3['max_dd_pct']}%, halt={o3['halted_signals']}) | "
                f"OOS_3x_RAW={o3u['total_ret_pct']:+6.2f}% | "
                f"OOS_5x_BG={o5['total_ret_pct']:+6.2f}% (liq={o5['liquidations']})"
            )

    summary = {
        "timestamp_jst": datetime.now(JST).isoformat(),
        "elapsed_sec": round(time.time() - t0, 1),
        "days": DAYS,
        "coins_tested": len(dataset),
        "is_selected_count": sum(1 for r in all_coin_results if r["status"] == "IS_SELECTED"),
        "oos_3x_passed_count": len(passed_3x),
        "oos_5x_passed_count": len(passed_5x),
        "results": all_coin_results,
    }
    out_path = r"D:\oss\botguard\logs\hl_basis_spike_blind_holdout_20261210.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    print(
        f"\nSummary: IS_selected={summary['is_selected_count']}/{len(dataset)} | "
        f"Blind OOS 3x PASS={len(passed_3x)} | Blind OOS 5x PASS={len(passed_5x)} | "
        f"Saved to {out_path}"
    )


if __name__ == "__main__":
    main()
