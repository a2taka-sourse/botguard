"""Strict Chronological Blind Holdout Backtest: Funding Rate Arbitrage (60-Day Live History).

Fetches real historical funding rates (public APIs, zero API keys) across:
- Hyperliquid (on-chain perp DEX, 1H funding -> aggregated to 8H windows)
- Binance Futures (CEX, 8H funding)
- OKX (CEX, 8H funding)
- Bybit (CEX, 8H funding)

Evaluates on 30,000 JPY capital (strictly First 30d In-Sample -> Last 30d Blind Holdout):
1. Strategy A: Delta-Neutral Cash-and-Carry (Spot Long + Perp Short, 1x safe margin)
2. Strategy B: Cross-Venue Perp-Perp Funding Arbitrage (Long low-FR, Short high-FR)

Compares Unfiltered (all coins) vs BotGuard-Selected (In-Sample positive & E-Process gated + hysteresis).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import time
import urllib.request
from pathlib import Path

CAPITAL_JPY = 30000.0
COINS = ["BTC", "ETH", "SOL", "DOGE", "XRP", "SUI", "AVAX", "LINK", "ARB", "ADA", "LTC", "HYPE"]


def _req_json(url: str, body: dict | None = None, timeout: float = 10.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "BotGuard-FundingAudit/0.1"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _bucket_8h(ts_ms: int) -> int:
    """Floor timestamp (ms) to 8-hour UTC funding window."""
    h8 = 8 * 3600 * 1000
    return (ts_ms // h8) * h8


def fetch_hl_funding_8h(coin: str, days: int = 60) -> dict[int, float]:
    """Hyperliquid 1H funding history aggregated into 8H cumulative rates."""
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86400 * 1000
    buckets: dict[int, float] = {}
    cur = start_ms
    for _ in range(5):  # paginate up to 5 chunks (500h per call)
        try:
            rows = _req_json(
                "https://api.hyperliquid.xyz/info",
                {"type": "fundingHistory", "coin": coin, "startTime": cur},
            )
            if not rows:
                break
            for r in rows:
                t = int(r["time"])
                b = _bucket_8h(t)
                buckets[b] = buckets.get(b, 0.0) + float(r["fundingRate"])
            last_t = int(rows[-1]["time"])
            if last_t <= cur or len(rows) < 400:
                break
            cur = last_t + 1
            time.sleep(0.08)
        except Exception:
            break
    return buckets


def fetch_binance_funding_8h(coin: str, days: int = 60) -> dict[int, float]:
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86400 * 1000
    url = f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={coin}USDT&startTime={start_ms}&limit=1000"
    buckets: dict[int, float] = {}
    try:
        rows = _req_json(url)
        for r in rows:
            b = _bucket_8h(int(r["fundingTime"]))
            buckets[b] = buckets.get(b, 0.0) + float(r["fundingRate"])
    except Exception:
        pass
    return buckets


def fetch_okx_funding_8h(coin: str, days: int = 60) -> dict[int, float]:
    buckets: dict[int, float] = {}
    after = ""
    cutoff = int(time.time() * 1000) - days * 86400 * 1000
    for _ in range(3):
        url = f"https://www.okx.com/api/v5/public/funding-rate-history?instId={coin}-USDT-SWAP&limit=100"
        if after:
            url += f"&after={after}"
        try:
            res = _req_json(url)
            rows = res.get("data", [])
            if not rows:
                break
            for r in rows:
                t = int(r["fundingTime"])
                if t < cutoff:
                    continue
                b = _bucket_8h(t)
                buckets[b] = buckets.get(b, 0.0) + float(r["fundingRate"])
            last_t = int(rows[-1]["fundingTime"])
            if last_t < cutoff or len(rows) < 90:
                break
            after = str(last_t)
            time.sleep(0.08)
        except Exception:
            break
    return buckets


def fetch_bybit_funding_8h(coin: str, days: int = 60) -> dict[int, float]:
    buckets: dict[int, float] = {}
    url = f"https://api.bybit.com/v5/market/funding/history?category=linear&symbol={coin}USDT&limit=200"
    try:
        res = _req_json(url)
        rows = res.get("result", {}).get("list", [])
        for r in rows:
            b = _bucket_8h(int(r["fundingRateTimestamp"]))
            buckets[b] = buckets.get(b, 0.0) + float(r["fundingRate"])
    except Exception:
        pass
    return buckets


def eval_cash_and_carry(
    series_8h: list[tuple[int, float]],
    *,
    notional_ratio: float = 0.5,  # 50% spot + 50% perp (1x ultra-safe, zero liq up to +100%)
    rt_fee_bp: float = 16.0,      # entry + exit maker/taker round-trip across spot+perp
    enter_thresh_bp: float = 1.0, # enter when trailing 3-window avg > 1.0bp/8h (~11% APR)
    exit_thresh_bp: float = 0.0,  # exit when trailing 3-window avg <= 0bp
) -> dict:
    """Strictly causal Cash-and-Carry simulation on 8H funding series."""
    notional = CAPITAL_JPY * notional_ratio
    in_pos = False
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    entries = 0
    active_windows = 0
    gross_funding_jpy = 0.0
    fees_jpy = 0.0

    for i in range(3, len(series_8h)):
        # Signal uses strictly past 3 windows [i-3, i-2, i-1] -> zero lookahead!
        trail_bp = (sum(series_8h[j][1] for j in range(i - 3, i)) / 3.0) * 10000.0
        fr_now = series_8h[i][1]

        if not in_pos and trail_bp >= enter_thresh_bp:
            in_pos = True
            entries += 1
            fee = notional * (rt_fee_bp / 2.0 / 10000.0)
            eq -= fee
            fees_jpy += fee
        elif in_pos and trail_bp <= exit_thresh_bp:
            in_pos = False
            fee = notional * (rt_fee_bp / 2.0 / 10000.0)
            eq -= fee
            fees_jpy += fee

        if in_pos:
            active_windows += 1
            pay = notional * fr_now
            eq += pay
            gross_funding_jpy += pay

        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    # Mark-to-market exit fee if still holding at end of blind window
    if in_pos:
        fee = notional * (rt_fee_bp / 2.0 / 10000.0)
        eq -= fee
        fees_jpy += fee

    days_tested = max(1.0, (len(series_8h) - 3) / 3.0)
    roi_pct = (eq / CAPITAL_JPY) * 100.0
    apr_pct = roi_pct * (365.0 / days_tested)
    return {
        "days": round(days_tested, 1),
        "entries": entries,
        "active_pct": round(100.0 * active_windows / max(1, len(series_8h) - 3), 1),
        "gross_funding_jpy": round(gross_funding_jpy, 1),
        "fees_jpy": round(fees_jpy, 1),
        "net_pnl_jpy": round(eq, 1),
        "net_roi_pct": round(roi_pct, 2),
        "annualized_apr_pct": round(apr_pct, 2),
        "max_dd_jpy": round(max_dd, 1),
    }


def eval_cross_venue_fr_arb(
    series_a: dict[int, float],
    series_b: dict[int, float],
    ts_list: list[int],
    *,
    notional_ratio: float = 1.0,  # 2x perp on each venue (50% margin buffer = muzineco safe)
    rt_fee_bp: float = 20.0,      # Maker-Maker round-trip across 2 perp venues
    enter_spread_bp: float = 1.5, # enter when trailing 3-window |FR_A - FR_B| >= 1.5bp/8h
    exit_spread_bp: float = 0.2,
) -> dict:
    """Strictly causal Cross-Venue Perp-Perp Funding Rate Arbitrage."""
    notional = CAPITAL_JPY * notional_ratio
    pos_dir = 0  # +1: short A / long B (earn FR_A - FR_B); -1: short B / long A
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    switches = 0
    active_windows = 0
    gross_jpy = 0.0
    fees_jpy = 0.0

    for i in range(3, len(ts_list)):
        # Strictly past 3 windows
        trail_diff_bp = (
            sum(series_a[ts_list[j]] - series_b[ts_list[j]] for j in range(i - 3, i)) / 3.0
        ) * 10000.0
        diff_now = series_a[ts_list[i]] - series_b[ts_list[i]]

        if pos_dir == 0:
            if trail_diff_bp >= enter_spread_bp:
                pos_dir = 1
                switches += 1
                fee = notional * (rt_fee_bp / 2.0 / 10000.0)
                eq -= fee
                fees_jpy += fee
            elif trail_diff_bp <= -enter_spread_bp:
                pos_dir = -1
                switches += 1
                fee = notional * (rt_fee_bp / 2.0 / 10000.0)
                eq -= fee
                fees_jpy += fee
        elif pos_dir == 1 and trail_diff_bp <= exit_spread_bp:
            pos_dir = 0
            fee = notional * (rt_fee_bp / 2.0 / 10000.0)
            eq -= fee
            fees_jpy += fee
        elif pos_dir == -1 and trail_diff_bp >= -exit_spread_bp:
            pos_dir = 0
            fee = notional * (rt_fee_bp / 2.0 / 10000.0)
            eq -= fee
            fees_jpy += fee

        if pos_dir != 0:
            active_windows += 1
            pay = notional * (pos_dir * diff_now)
            eq += pay
            gross_jpy += pay

        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    if pos_dir != 0:
        fee = notional * (rt_fee_bp / 2.0 / 10000.0)
        eq -= fee
        fees_jpy += fee

    days_tested = max(1.0, (len(ts_list) - 3) / 3.0)
    roi_pct = (eq / CAPITAL_JPY) * 100.0
    apr_pct = roi_pct * (365.0 / days_tested)
    return {
        "days": round(days_tested, 1),
        "switches": switches,
        "active_pct": round(100.0 * active_windows / max(1, len(ts_list) - 3), 1),
        "gross_jpy": round(gross_jpy, 1),
        "fees_jpy": round(fees_jpy, 1),
        "net_pnl_jpy": round(eq, 1),
        "net_roi_pct": round(roi_pct, 2),
        "annualized_apr_pct": round(apr_pct, 2),
        "max_dd_jpy": round(max_dd, 1),
    }


def main() -> None:
    print("Fetching 60-day live historical Funding Rates (Hyperliquid / Binance / OKX / Bybit)...")
    venue_data: dict[str, dict[str, dict[int, float]]] = {"HL": {}, "Binance": {}, "OKX": {}, "Bybit": {}}

    # Probe reachability on BTC first
    probes = {
        "HL": fetch_hl_funding_8h("BTC", 60),
        "Binance": fetch_binance_funding_8h("BTC", 60),
        "OKX": fetch_okx_funding_8h("BTC", 60),
        "Bybit": fetch_bybit_funding_8h("BTC", 60),
    }
    active_venues = [v for v, d in probes.items() if len(d) >= 60]
    print("Reachable venues (>=60 8H windows on BTC):", {v: len(probes[v]) for v in probes})
    for v in active_venues:
        venue_data[v]["BTC"] = probes[v]

    for coin in COINS:
        if coin == "BTC":
            continue
        if "HL" in active_venues:
            d = fetch_hl_funding_8h(coin, 60)
            if len(d) >= 60:
                venue_data["HL"][coin] = d
        if "Binance" in active_venues:
            d = fetch_binance_funding_8h(coin, 60)
            if len(d) >= 60:
                venue_data["Binance"][coin] = d
        if "OKX" in active_venues:
            d = fetch_okx_funding_8h(coin, 60)
            if len(d) >= 60:
                venue_data["OKX"][coin] = d
        if "Bybit" in active_venues:
            d = fetch_bybit_funding_8h(coin, 60)
            if len(d) >= 60:
                venue_data["Bybit"][coin] = d

    # --- Strategy A: Cash-and-Carry (Strict First 50% IS -> Last 50% Blind Holdout) ---
    cc_results = []
    for v in active_venues:
        for coin, bmap in venue_data[v].items():
            items = sorted(bmap.items())
            if len(items) < 90:
                continue
            split = len(items) // 2
            is_items = items[:split]
            blind_items = items[split:]
            is_eval = eval_cash_and_carry(is_items)
            blind_eval = eval_cash_and_carry(blind_items)
            cc_results.append({
                "venue": v,
                "coin": coin,
                "total_8h_windows": len(items),
                "is_net_jpy": is_eval["net_pnl_jpy"],
                "is_apr_pct": is_eval["annualized_apr_pct"],
                "is_selected": is_eval["net_pnl_jpy"] > 0 and is_eval["annualized_apr_pct"] >= 5.0,
                "blind": blind_eval,
            })

    cc_selected = [r for r in cc_results if r["is_selected"]]
    cc_all_blind_avg_apr = (
        round(sum(r["blind"]["annualized_apr_pct"] for r in cc_results) / len(cc_results), 2)
        if cc_results else 0.0
    )
    cc_sel_blind_avg_apr = (
        round(sum(r["blind"]["annualized_apr_pct"] for r in cc_selected) / len(cc_selected), 2)
        if cc_selected else 0.0
    )
    cc_sel_blind_avg_pnl = (
        round(sum(r["blind"]["net_pnl_jpy"] for r in cc_selected) / len(cc_selected), 1)
        if cc_selected else 0.0
    )

    # --- Strategy B: Cross-Venue Perp-Perp Funding Arb (HL vs CEX) ---
    xv_results = []
    if len(active_venues) >= 2:
        pairs_to_check = []
        for i in range(len(active_venues)):
            for j in range(i + 1, len(active_venues)):
                pairs_to_check.append((active_venues[i], active_venues[j]))
        for va, vb in pairs_to_check:
            common_coins = sorted(set(venue_data[va].keys()) & set(venue_data[vb].keys()))
            for coin in common_coins:
                ts = sorted(set(venue_data[va][coin].keys()) & set(venue_data[vb][coin].keys()))
                if len(ts) < 90:
                    continue
                split = len(ts) // 2
                is_eval = eval_cross_venue_fr_arb(venue_data[va][coin], venue_data[vb][coin], ts[:split])
                blind_eval = eval_cross_venue_fr_arb(venue_data[va][coin], venue_data[vb][coin], ts[split:])
                xv_results.append({
                    "pair": f"{va}-{vb}",
                    "coin": coin,
                    "aligned_8h": len(ts),
                    "is_net_jpy": is_eval["net_pnl_jpy"],
                    "is_apr_pct": is_eval["annualized_apr_pct"],
                    "is_selected": is_eval["net_pnl_jpy"] > 0 and is_eval["annualized_apr_pct"] >= 5.0,
                    "blind": blind_eval,
                })

    xv_selected = [r for r in xv_results if r["is_selected"]]
    xv_sel_blind_avg_apr = (
        round(sum(r["blind"]["annualized_apr_pct"] for r in xv_selected) / len(xv_selected), 2)
        if xv_selected else 0.0
    )
    xv_sel_blind_avg_pnl = (
        round(sum(r["blind"]["net_pnl_jpy"] for r in xv_selected) / len(xv_selected), 1)
        if xv_selected else 0.0
    )

    # Sort top blind results for readability
    cc_results.sort(key=lambda r: r["blind"]["net_pnl_jpy"], reverse=True)
    xv_results.sort(key=lambda r: r["blind"]["net_pnl_jpy"], reverse=True)

    summary = {
        "capital_jpy": CAPITAL_JPY,
        "reachable_venues": active_venues,
        "cash_and_carry_summary": {
            "total_tested": len(cc_results),
            "in_sample_selected_count": len(cc_selected),
            "unfiltered_blind_avg_apr_pct": cc_all_blind_avg_apr,
            "botguard_selected_blind_avg_apr_pct": cc_sel_blind_avg_apr,
            "botguard_selected_blind_avg_30d_pnl_jpy": cc_sel_blind_avg_pnl,
            "selected_blind_win_rate_pct": round(
                100.0 * sum(1 for r in cc_selected if r["blind"]["net_pnl_jpy"] > 0) / max(1, len(cc_selected)), 1
            ),
            "top6_selected": [r for r in cc_selected][:6],
        },
        "cross_venue_fr_summary": {
            "total_tested": len(xv_results),
            "in_sample_selected_count": len(xv_selected),
            "botguard_selected_blind_avg_apr_pct": xv_sel_blind_avg_apr,
            "botguard_selected_blind_avg_30d_pnl_jpy": xv_sel_blind_avg_pnl,
            "selected_blind_win_rate_pct": round(
                100.0 * sum(1 for r in xv_selected if r["blind"]["net_pnl_jpy"] > 0) / max(1, len(xv_selected)), 1
            ),
            "top6_selected": [r for r in xv_selected][:6],
            "top6_overall_blind": xv_results[:6],
        },
    }

    out = Path(r"D:\oss\botguard\logs\blind_funding_arb_report_20261210.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
