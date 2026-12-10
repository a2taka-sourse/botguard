"""Read-only Dry-Run for Layer 1-3: Structural Arbitrage Funnel + BotGuard Sanity Checks.
Zero API keys, zero orders, pure Python stdlib. Does not modify Gnome Tavern assets.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import time
import urllib.request
from pathlib import Path

GMO_TAKER_BP = 5.0    # 0.05% spot taker
GMO_MAKER_BP = -1.0   # -0.01% spot maker rebate
BB_TAKER_BP = 12.0    # 0.12% taker
BB_MAKER_BP = -2.0    # -0.02% maker rebate
TRAP_THRESHOLD_BP = 300.0  # >3% spread triggers route-closure suspicion (dera2774 gate)


def _get_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "BotGuard-DryRun/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _vwap_for_jpy(levels: list[tuple[float, float]], target_jpy: float) -> tuple[float | None, float]:
    """Walk orderbook levels [(price, size), ...] to fill target_jpy. Returns (vwap, filled_jpy)."""
    rem = target_jpy
    cost = 0.0
    qty = 0.0
    for price, size in levels:
        if price <= 0 or size <= 0:
            continue
        lvl_jpy = price * size
        take_jpy = min(rem, lvl_jpy)
        take_qty = take_jpy / price
        cost += take_jpy
        qty += take_qty
        rem -= take_jpy
        if rem <= 1e-6:
            break
    if qty <= 0 or rem > 1e-3:
        return None, cost
    return cost / qty, cost


def eval_direction(buy_px: float, sell_px: float, buy_fee_bp: float, sell_fee_bp: float) -> dict:
    raw_bp = (sell_px / buy_px - 1.0) * 10000.0
    net_bp = raw_bp - buy_fee_bp - sell_fee_bp
    trap = raw_bp > TRAP_THRESHOLD_BP
    passed = (net_bp > 0.0) and (not trap)
    return {"raw_bp": round(raw_bp, 2), "net_bp": round(net_bp, 2), "trap": trap, "pass": passed}


def run_kokoperi_sanity_checks() -> dict:
    """Automated break-it sanity tests (kokoperi gate): verify evaluator rejects bad/inverted inputs."""
    # Test A: Inverted spread (buy > sell) must fail
    inv = eval_direction(buy_px=101.0, sell_px=100.0, buy_fee_bp=GMO_TAKER_BP, sell_fee_bp=BB_TAKER_BP)
    # Test B: +500bp adverse slippage shock on a +30bp raw spread must fail
    shock = eval_direction(buy_px=100.0 * 1.05, sell_px=100.3, buy_fee_bp=GMO_TAKER_BP, sell_fee_bp=BB_TAKER_BP)
    # Test C: +25% (2500bp) abnormal spread must trigger SUSPECT_ROUTE_CLOSED_TRAP and NOT pass
    trap = eval_direction(buy_px=100.0, sell_px=125.0, buy_fee_bp=GMO_TAKER_BP, sell_fee_bp=BB_TAKER_BP)
    checks = {
        "inverse_input_rejected": (not inv["pass"]) and (inv["net_bp"] < 0),
        "shock_500bp_rejected": (not shock["pass"]) and (shock["net_bp"] < 0),
        "route_trap_25pct_blocked": (not trap["pass"]) and trap["trap"],
    }
    checks["all_passed"] = all(checks.values())
    return checks


def main() -> None:
    ts_utc = dt.datetime.now(dt.timezone.utc).isoformat()
    code_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]

    # Layer 3 pre-check: sanity checks before touching live data
    sanity = run_kokoperi_sanity_checks()
    if not sanity["all_passed"]:
        raise RuntimeError(f"Sanity check failed: {sanity}")

    # Layer 1 & 2: Exchange status + all spot tickers
    gmo_status_raw = _get_json("https://api.coin.z.com/public/v1/status")
    gmo_status = gmo_status_raw.get("data", {}).get("status", "UNKNOWN")

    gmo_tickers_raw = _get_json("https://api.coin.z.com/public/v1/ticker")
    gmo_spot: dict[str, dict] = {}
    for row in gmo_tickers_raw.get("data", []):
        sym = row.get("symbol", "")
        if "_" not in sym and row.get("bid") and row.get("ask"):
            gmo_spot[sym] = {
                "bid": float(row["bid"]),
                "ask": float(row["ask"]),
                "last": float(row.get("last") or 0.0),
                "volume": float(row.get("volume") or 0.0),
            }

    bb_tickers_raw = _get_json("https://public.bitbank.cc/tickers_jpy")
    bb_spot: dict[str, dict] = {}
    for row in bb_tickers_raw.get("data", []):
        pair = row.get("pair", "")
        if pair.endswith("_jpy") and row.get("buy") and row.get("sell"):
            sym = pair[:-4].upper()
            bb_spot[sym] = {
                "pair": pair,
                "bid": float(row["buy"]),
                "ask": float(row["sell"]),
                "last": float(row.get("last") or 0.0),
                "vol": float(row.get("vol") or 0.0),
            }

    overlap = sorted(set(gmo_spot.keys()) & set(bb_spot.keys()))
    rows = []
    for sym in overlap:
        g = gmo_spot[sym]
        b = bb_spot[sym]
        if g["ask"] <= 0 or b["ask"] <= 0 or g["bid"] <= 0 or b["bid"] <= 0:
            continue
        # Direction 1: Buy GMO -> Sell bitbank
        d_g2b_taker = eval_direction(g["ask"], b["bid"], GMO_TAKER_BP, BB_TAKER_BP)
        d_g2b_maker = eval_direction(g["bid"], b["ask"], GMO_MAKER_BP, BB_MAKER_BP)
        # Direction 2: Buy bitbank -> Sell GMO
        d_b2g_taker = eval_direction(b["ask"], g["bid"], BB_TAKER_BP, GMO_TAKER_BP)
        d_b2g_maker = eval_direction(b["bid"], g["ask"], BB_MAKER_BP, GMO_MAKER_BP)

        best_taker_dir = "GMO->BB" if d_g2b_taker["raw_bp"] >= d_b2g_taker["raw_bp"] else "BB->GMO"
        best_taker = d_g2b_taker if best_taker_dir == "GMO->BB" else d_b2g_taker
        best_maker = d_g2b_maker if d_g2b_maker["net_bp"] >= d_b2g_maker["net_bp"] else d_b2g_maker
        best_maker_dir = "GMO->BB" if d_g2b_maker["net_bp"] >= d_b2g_maker["net_bp"] else "BB->GMO"

        rows.append({
            "symbol": sym,
            "gmo_bid": g["bid"], "gmo_ask": g["ask"],
            "bb_bid": b["bid"], "bb_ask": b["ask"],
            "best_taker_dir": best_taker_dir,
            "taker_raw_bp": best_taker["raw_bp"],
            "taker_net_bp": best_taker["net_bp"],
            "taker_pass": best_taker["pass"],
            "trap_flag": best_taker["trap"],
            "best_maker_dir": best_maker_dir,
            "maker_net_bp": best_maker["net_bp"],
        })

    rows.sort(key=lambda r: r["taker_raw_bp"], reverse=True)

    # Layer 2 Orderbook Depth Check on top 6 by taker_raw_bp (for 10,000 JPY & 30,000 JPY ticket)
    depth_checks = []
    for r in rows[:6]:
        sym = r["symbol"]
        pair = bb_spot[sym]["pair"]
        try:
            g_ob = _get_json(f"https://api.coin.z.com/public/v1/orderbooks?symbol={sym}").get("data", {})
            b_ob = _get_json(f"https://public.bitbank.cc/{pair}/depth").get("data", {})
            g_asks = [(float(x["price"]), float(x["size"])) for x in g_ob.get("asks", [])]
            g_bids = [(float(x["price"]), float(x["size"])) for x in g_ob.get("bids", [])]
            b_asks = [(float(x[0]), float(x[1])) for x in b_ob.get("asks", [])]
            b_bids = [(float(x[0]), float(x[1])) for x in b_ob.get("bids", [])]

            d_res = {"symbol": sym, "dir": r["best_taker_dir"]}
            for jpy in (10000, 30000):
                if r["best_taker_dir"] == "GMO->BB":
                    buy_vwap, _ = _vwap_for_jpy(g_asks, jpy)
                    sell_vwap, _ = _vwap_for_jpy(b_bids, jpy)
                else:
                    buy_vwap, _ = _vwap_for_jpy(b_asks, jpy)
                    sell_vwap, _ = _vwap_for_jpy(g_bids, jpy)
                if buy_vwap and sell_vwap:
                    ev = eval_direction(buy_vwap, sell_vwap, GMO_TAKER_BP, BB_TAKER_BP)
                    d_res[f"vwap_{jpy//1000}k_raw_bp"] = ev["raw_bp"]
                    d_res[f"vwap_{jpy//1000}k_net_bp"] = ev["net_bp"]
                    d_res[f"vwap_{jpy//1000}k_pass"] = ev["pass"]
                else:
                    d_res[f"vwap_{jpy//1000}k_net_bp"] = None
                    d_res[f"vwap_{jpy//1000}k_pass"] = False
            depth_checks.append(d_res)
            time.sleep(0.15)
        except Exception as exc:
            depth_checks.append({"symbol": sym, "error": str(exc)})

    snapshot_sha = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
    record = {
        "ts_utc": ts_utc,
        "code_sha": code_sha,
        "snapshot_sha": snapshot_sha,
        "gmo_status": gmo_status,
        "sanity_checks": sanity,
        "overlap_count": len(overlap),
        "taker_pass_count": sum(1 for r in rows if r["taker_pass"]),
        "trap_count": sum(1 for r in rows if r["trap_flag"]),
        "top8_tickers": rows[:8],
        "top6_depth_vwap": depth_checks,
    }

    log_dir = Path(r"D:\oss\botguard\logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "dryrun_arb_ledger.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(f"=== BotGuard Dry-Run Complete ({ts_utc}) ===")
    print(f"code_sha={code_sha} snapshot_sha={snapshot_sha} gmo_status={gmo_status}")
    print(f"kokoperi_sanity={sanity}")
    print(f"overlap_pairs={len(overlap)} taker_pass={record['taker_pass_count']} trap_flags={record['trap_count']}")
    print("\n--- Top 8 Overlap Pairs (Top-of-Book) ---")
    for r in rows[:8]:
        print(
            f"{r['symbol']:5s} | {r['best_taker_dir']:7s} | raw={r['taker_raw_bp']:+7.2f}bp | "
            f"taker_net={r['taker_net_bp']:+7.2f}bp | maker_net({r['best_maker_dir']})={r['maker_net_bp']:+7.2f}bp | "
            f"trap={r['trap_flag']}"
        )
    print("\n--- Top 6 Orderbook VWAP Depth Check (10k / 30k JPY) ---")
    for d in depth_checks:
        print(json.dumps(d, ensure_ascii=False))
    print(f"\nLogged to: {log_path}")


if __name__ == "__main__":
    main()
