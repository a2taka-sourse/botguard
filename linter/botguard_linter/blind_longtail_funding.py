"""Long-Tail Funding Rate Blind Holdout Scanner (Hyperliquid Universe vs Binance/Bybit).

Tests the xhibiking / 2 hypothesis empirically:
Majors (BTC/ETH/SOL) are arbed out -> do long-tail perp coins exhibit persistent,
fee-surviving Funding Rate arbitrage in strict chronological Blind Holdout?

Method (Zero Lookahead):
1. Fetch full Hyperliquid asset universe (`metaAndAssetCtxs`), pick 25 liquid-enough
   mid/long-tail coins (excluding BTC/ETH/SOL) by current open interest / funding activity.
2. Fetch 60-day 8H funding history on Hyperliquid AND Binance Futures.
3. Strictly split chronologically: First 30d = In-Sample Selection -> Last 30d = Blind Holdout.
4. Evaluate BOTH:
   - Static Buy-and-Hold Cash-and-Carry (1 entry + 1 exit = 16bp total fee over 30d, 1x safe margin)
   - Cross-Venue Perp-Perp (HL vs Binance, static direction chosen strictly from In-Sample mean diff!)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from botguard_linter.blind_funding_arb import (
    CAPITAL_JPY,
    _req_json,
    fetch_binance_funding_8h,
    fetch_hl_funding_8h,
)

MAJORS = {"BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "ADA", "LTC", "LINK", "AVAX"}


def get_longtail_candidates(limit: int = 25) -> list[str]:
    meta, ctxs = _req_json("https://api.hyperliquid.xyz/info", {"type": "metaAndAssetCtxs"})
    universe = meta["universe"]
    scored = []
    for u, c in zip(universe, ctxs):
        name = u["name"]
        if name in MAJORS or name.startswith("k"):
            continue
        try:
            oi = float(c.get("openInterest", 0)) * float(c.get("markPx", 0))
            fr = abs(float(c.get("funding", 0)))
            vol = float(c.get("dayNtlVlm", 0))
            # Filter for tradable mid/long-tail: $1M <= 24h vol <= $200M
            if 1_000_000 <= vol <= 200_000_000 and oi >= 1_000_000:
                scored.append((fr, vol, name))
        except Exception:
            continue
    scored.sort(reverse=True)
    return [x[2] for x in scored[:limit]]


def eval_static_hold(rates_8h: list[float], direction: int, notional_ratio: float, rt_fee_bp: float) -> dict:
    """Enter once at start of window, hold to end, pay 1 round-trip fee."""
    notional = CAPITAL_JPY * notional_ratio
    gross_r = sum(direction * r for r in rates_8h)
    net_r = gross_r - (rt_fee_bp / 10000.0)
    pnl = notional * net_r
    eq = -notional * (rt_fee_bp / 2.0 / 10000.0)
    peak = eq
    max_dd = 0.0
    for r in rates_8h:
        eq += notional * (direction * r)
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)
    days = max(1.0, len(rates_8h) / 3.0)
    roi_pct = (pnl / CAPITAL_JPY) * 100.0
    apr_pct = roi_pct * (365.0 / days)
    return {
        "days": round(days, 1),
        "gross_bp": round(gross_r * 10000.0, 2),
        "net_bp": round(net_r * 10000.0, 2),
        "net_pnl_jpy": round(pnl, 1),
        "net_roi_pct": round(roi_pct, 2),
        "annualized_apr_pct": round(apr_pct, 2),
        "max_dd_jpy": round(max_dd, 1),
    }


def main() -> None:
    coins = get_longtail_candidates(limit=22)
    print(f"Scanning {len(coins)} Hyperliquid long-tail coins: {coins}")

    cc_rows = []
    xv_rows = []
    for coin in coins:
        hl = fetch_hl_funding_8h(coin, days=60)
        if len(hl) < 90:
            continue
        hl_items = sorted(hl.items())
        split = len(hl_items) // 2
        is_r = [v for _, v in hl_items[:split]]
        bl_r = [v for _, v in hl_items[split:]]

        # Strategy A: Cash-and-Carry (only short perp if IS mean > 0)
        is_cc = eval_static_hold(is_r, direction=1, notional_ratio=0.5, rt_fee_bp=16.0)
        bl_cc = eval_static_hold(bl_r, direction=1, notional_ratio=0.5, rt_fee_bp=16.0)
        cc_rows.append({
            "coin": coin,
            "is_net_jpy": is_cc["net_pnl_jpy"],
            "is_apr_pct": is_cc["annualized_apr_pct"],
            "selected": is_cc["annualized_apr_pct"] >= 8.0,
            "blind": bl_cc,
        })

        # Strategy B: Cross-Venue HL vs Binance (direction chosen strictly from In-Sample!)
        bn = fetch_binance_funding_8h(coin, days=60)
        common_ts = sorted(set(hl.keys()) & set(bn.keys()))
        if len(common_ts) >= 90:
            sp = len(common_ts) // 2
            is_diff = [hl[t] - bn[t] for t in common_ts[:sp]]
            bl_diff = [hl[t] - bn[t] for t in common_ts[sp:]]
            is_dir = 1 if sum(is_diff) >= 0 else -1  # +1: short HL / long BN, -1: short BN / long HL
            is_xv = eval_static_hold(is_diff, direction=is_dir, notional_ratio=1.0, rt_fee_bp=20.0)
            bl_xv = eval_static_hold(bl_diff, direction=is_dir, notional_ratio=1.0, rt_fee_bp=20.0)
            xv_rows.append({
                "coin": coin,
                "dir_chosen_in_sample": "Short_HL/Long_BN" if is_dir == 1 else "Short_BN/Long_HL",
                "is_net_jpy": is_xv["net_pnl_jpy"],
                "is_apr_pct": is_xv["annualized_apr_pct"],
                "selected": is_xv["annualized_apr_pct"] >= 8.0,
                "blind": bl_xv,
            })
        time.sleep(0.05)

    cc_sel = [r for r in cc_rows if r["selected"]]
    xv_sel = [r for r in xv_rows if r["selected"]]

    summary = {
        "capital_jpy": CAPITAL_JPY,
        "scanned_coins": len(cc_rows),
        "longtail_cash_and_carry": {
            "in_sample_selected": len(cc_sel),
            "blind_win_rate_pct": round(100.0 * sum(1 for r in cc_sel if r["blind"]["net_pnl_jpy"] > 0) / max(1, len(cc_sel)), 1),
            "blind_avg_30d_pnl_jpy": round(sum(r["blind"]["net_pnl_jpy"] for r in cc_sel) / max(1, len(cc_sel)), 1),
            "blind_avg_apr_pct": round(sum(r["blind"]["annualized_apr_pct"] for r in cc_sel) / max(1, len(cc_sel)), 2),
            "selected_details": sorted(cc_sel, key=lambda x: x["blind"]["net_pnl_jpy"], reverse=True),
        },
        "longtail_cross_venue_HL_vs_Binance": {
            "total_overlap": len(xv_rows),
            "in_sample_selected": len(xv_sel),
            "blind_win_rate_pct": round(100.0 * sum(1 for r in xv_sel if r["blind"]["net_pnl_jpy"] > 0) / max(1, len(xv_sel)), 1),
            "blind_avg_30d_pnl_jpy": round(sum(r["blind"]["net_pnl_jpy"] for r in xv_sel) / max(1, len(xv_sel)), 1),
            "blind_avg_apr_pct": round(sum(r["blind"]["annualized_apr_pct"] for r in xv_sel) / max(1, len(xv_sel)), 2),
            "selected_details": sorted(xv_sel, key=lambda x: x["blind"]["net_pnl_jpy"], reverse=True),
        },
    }

    out = Path(r"D:\oss\botguard\logs\blind_longtail_funding_20261210.json")
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
