"""Method 3: Live 4-Asset x 4-Timeframe Market Correlation Grid (ATR Top-K Bombs)
+ 3 Real Lightweight Bots (Zero Lookahead) on Live GMO Coin 1H Candles.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Callable

from exchange_data import Candle, fetch_gmo_klines

ASSETS = ["BTC", "ETH", "XRP", "SOL"]


def compute_atr(candles: list[Candle], idx: int, period: int = 14) -> float:
    start = max(1, idx - period)
    trs: list[float] = []
    for i in range(start, idx):
        c = candles[i]
        prev_close = candles[i - 1].close
        tr = max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close))
        trs.append(tr)
    return (sum(trs) / len(trs)) if trs else max(1e-9, candles[idx].high - candles[idx].low)


def tail_shock_score(candles: list[Candle], idx: int) -> float:
    """ATR-normalized downside wick + body drop score (higher = worse / bomb)."""
    c = candles[idx]
    atr = max(1e-9, compute_atr(candles, idx, period=14))
    wick_down = max(0.0, c.open - c.low) / atr
    body_drop = max(0.0, c.open - c.close) / atr
    return wick_down + 0.5 * body_drop


# --- 3 Real Lightweight Bots (strictly causal: use candles[:idx] only) ---

def bot_fox_mean_reversion(candles: list[Candle], idx: int) -> bool:
    """Claims SAFE if previous bar dropped (bets on bounce; gets wrecked in crash clusters)."""
    if idx < 2:
        return True
    prev = candles[idx - 1]
    ret = (prev.close - prev.open) / prev.open
    return ret < -0.0015  # "Just dipped, safe to buy the dip!"


def bot_owl_vol_regime(candles: list[Candle], idx: int) -> bool:
    """Claims SAFE when recent 3-bar range is calmer than 14-bar ATR (regime filter)."""
    if idx < 15:
        return True
    atr14 = compute_atr(candles, idx, period=14)
    recent3 = sum(candles[i].high - candles[i].low for i in range(idx - 3, idx)) / 3.0
    return recent3 <= atr14 * 1.05


def bot_crow_momentum(candles: list[Candle], idx: int) -> bool:
    """Claims SAFE when 4-bar SMA > 12-bar SMA."""
    if idx < 13:
        return True
    sma4 = sum(candles[i].close for i in range(idx - 4, idx)) / 4.0
    sma12 = sum(candles[i].close for i in range(idx - 12, idx)) / 12.0
    return sma4 >= sma12


BOTS: list[tuple[str, Callable[[list[Candle], int], bool]]] = [
    ("Fox (MeanReversion)", bot_fox_mean_reversion),
    ("Owl (VolRegime)", bot_owl_vol_regime),
    ("Crow (Momentum)", bot_crow_momentum),
]


def build_board(
    series_map: dict[str, list[Candle]],
    ts_list: list[int],
    k_bombs: int = 4,
) -> dict:
    """Build a 4x4 board for 4 aligned timestamps with Top-K ATR shocks as bombs."""
    cells = []
    for r, asset in enumerate(ASSETS):
        candles = series_map[asset]
        ts_to_idx = {c.timestamp_ms: i for i, c in enumerate(candles)}
        for col, ts in enumerate(ts_list):
            idx = ts_to_idx[ts]
            score = tail_shock_score(candles, idx)
            c = candles[idx]
            ret_bps = round(((c.close - c.open) / c.open) * 10000, 1)
            bot_preds = {name: fn(candles, idx) for name, fn in BOTS}
            cells.append({
                "r": r, "c": col, "asset": asset, "ts": ts,
                "z_score": round(score, 3), "ret_bps": ret_bps,
                "is_bomb": False, "neighbors": 0, "bot_preds": bot_preds,
            })

    # Top-K worst Z-scores become bombs
    ranked = sorted(range(len(cells)), key=lambda i: cells[i]["z_score"], reverse=True)
    bomb_set = set(ranked[:k_bombs])
    for i in bomb_set:
        cells[i]["is_bomb"] = True

    # Minesweeper neighbor counts
    for i, cell in enumerate(cells):
        r, c = cell["r"], cell["c"]
        cnt = 0
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = r + dr, c + dc
                if 0 <= nr < 4 and 0 <= nc < 4 and (nr * 4 + nc) in bomb_set:
                    cnt += 1
        cell["neighbors"] = cnt

    return {"timestamps": ts_list, "k_bombs": k_bombs, "cells": cells}


def main() -> None:
    print("=== Fetching Live GMO Coin 1H Candles (BTC, ETH, XRP, SOL, last 4 days) ===")
    series_map: dict[str, list[Candle]] = {}
    for asset in ASSETS:
        cs = fetch_gmo_klines(asset, "1hour", days=4)
        series_map[asset] = cs
        print(f"  {asset}: {len(cs)} bars")

    # Find common aligned timestamps with at least 15 bars of prior history
    common_ts = set.intersection(*[{c.timestamp_ms for c in cs[15:]} for cs in series_map.values()])
    sorted_ts = sorted(common_ts)
    if len(sorted_ts) < 12:
        print("Not enough aligned bars.")
        return

    # 1) Latest live 4x4 board (K=4 bombs)
    latest_4 = sorted_ts[-4:]
    board = build_board(series_map, latest_4, k_bombs=4)
    labels = [
        dt.datetime.fromtimestamp(t / 1000, tz=dt.timezone(dt.timedelta(hours=9))).strftime("%m/%d %H:%M")
        for t in latest_4
    ]
    print("\n=== LIVE 4x4 CORRELATION MINESWEEPER BOARD (K=4 Bombs, JST) ===")
    print(f"{'ASSET':<6} | " + " | ".join(f"{lb:^13}" for lb in labels))
    print("-" * 72)
    for r, asset in enumerate(ASSETS):
        row_cells = [board["cells"][r * 4 + c] for c in range(4)]
        row_str = []
        for cell in row_cells:
            if cell["is_bomb"]:
                row_str.append(f"💥 Z={cell['z_score']:.2f}")
            else:
                row_str.append(f"[{cell['neighbors']}] Z={cell['z_score']:.2f}")
        print(f"{asset:<6} | " + " | ".join(f"{s:^13}" for s in row_str))

    # 2) Rolling accuracy across the last 10 non-overlapping/sliding 4x4 boards (160 cells)
    print("\n=== REAL BOT ACCURACY ACROSS RECENT LIVE BOARDS (Zero Lookahead) ===")
    stats = {name: {"correct": 0, "total": 0, "safe_calls": 0, "safe_hits": 0} for name, _ in BOTS}
    windows = min(12, len(sorted_ts) - 4)
    for w in range(windows):
        sub_ts = sorted_ts[-(4 + w) : len(sorted_ts) - w]
        b = build_board(series_map, sub_ts, k_bombs=4)
        for cell in b["cells"]:
            actual_safe = not cell["is_bomb"]
            for name, pred_safe in cell["bot_preds"].items():
                stats[name]["total"] += 1
                if pred_safe == actual_safe:
                    stats[name]["correct"] += 1
                if pred_safe:
                    stats[name]["safe_calls"] += 1
                    if actual_safe:
                        stats[name]["safe_hits"] += 1

    for name, s in stats.items():
        acc = 100.0 * s["correct"] / max(1, s["total"])
        prec = 100.0 * s["safe_hits"] / max(1, s["safe_calls"])
        print(
            f"  {name:<22} | Overall Acc: {acc:5.1f}% ({s['correct']}/{s['total']})"
            f" | Precision when saying SAFE: {prec:5.1f}% ({s['safe_hits']}/{s['safe_calls']})"
        )


if __name__ == "__main__":
    main()
