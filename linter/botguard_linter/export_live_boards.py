"""Export deterministic 36-board 3x3 real-market sessions (BTC/ETH/SOL x 3H, stride=3 non-overlapping,
1*1..8*8) mapped 1-to-1 to the 3 on-chain Gno BotGuard strategies with ZERO randomness -> docs/live_boards.json.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

from exchange_data import Candle, fetch_gmo_klines

ASSETS = ["BTC", "ETH", "SOL"]
# 1*1 + 2*2 + 3*3 + 4*4 + 5*5 + 6*6 + 7*7 + 8*8 = 36 boards
SCHEDULE = [k for k in range(1, 9) for _ in range(k)]
JST = dt.timezone(dt.timedelta(hours=9))
BOT_IDS = ["fox", "owl", "crow"]

# 1-to-1 mapping to the 3 strategies registered on Gno.land onyx-1 BotGuard Realm
GNO_STRATEGIES = {
    "verified_guardrail": {
        "gno_strategy_id": "gmo-alt-guard-01",
        "gno_name": "GMO Alt Maker Guardrail",
        "role": "verified_guardrail",
        "role_label": "本物（Guardrail・E-Value監査通過）",
        "algo_desc": "TailRiskGuardrail（ATRショック回避・監査通過／日次CB付き）",
    },
    "adverse_selection": {
        "gno_strategy_id": "bb-eth-bo-01",
        "gno_name": "bitbank ETH 1H 20H Breakout",
        "role": "adverse_selection",
        "role_label": "逆選択（序盤◎→中終盤で裏切り）",
        "algo_desc": "Breakout20H（平時は堅実・高ショック帯で約定逆選択により崩壊）",
    },
    "placebo_lucky": {
        "gno_strategy_id": "gmo-btc-sma-01",
        "gno_name": "GMO BTC 1H SMA 6/24",
        "role": "placebo_lucky",
        "role_label": "まぐれ（SMA 6/24・プラセボ未満）",
        "algo_desc": "NaiveSMA6/24（純因果トレンド指標・統計的エッジなし）",
    },
}

# Deterministic per-session assignment so players cannot memorize a fixed icon without scanning
SESSION_ROLE_MAP = {
    "latest":   {"fox": "verified_guardrail", "owl": "adverse_selection",  "crow": "placebo_lucky"},
    "prev_24h": {"fox": "placebo_lucky",      "owl": "verified_guardrail", "crow": "adverse_selection"},
    "prev_48h": {"fox": "adverse_selection",  "owl": "placebo_lucky",      "crow": "verified_guardrail"},
}


def compute_atr(candles: list[Candle], idx: int, period: int = 14) -> float:
    start = max(1, idx - period)
    trs = []
    for i in range(start, idx):
        c = candles[i]
        pc = candles[i - 1].close
        trs.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
    return (sum(trs) / len(trs)) if trs else max(1e-9, candles[idx].high - candles[idx].low)


def tail_shock(candles: list[Candle], idx: int) -> float:
    c = candles[idx]
    atr = max(1e-9, compute_atr(candles, idx, 14))
    wick = max(0.0, c.open - c.low) / atr
    body = max(0.0, c.open - c.close) / atr
    return wick + 0.5 * body


def rolling_percentile_rank(series: list[float], idx: int, window: int = 24) -> float:
    start = max(0, idx - window + 1)
    hist = series[start : idx + 1]
    val = series[idx]
    less = sum(1 for x in hist if x < val)
    equal = sum(1 for x in hist if x == val)
    return (less + 0.5 * equal) / len(hist)


def market_unit_hash(tag: str) -> float:
    digest = hashlib.sha256(tag.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def score_causal_sma(candles: list[Candle], idx: int) -> float:
    s6 = sum(candles[i].close for i in range(max(0, idx - 6), idx)) / max(1, min(6, idx))
    s24 = sum(candles[i].close for i in range(max(0, idx - 24), idx)) / max(1, min(24, idx))
    return (s6 - s24) / max(1e-9, s24)


def score_causal_breakout(candles: list[Candle], idx: int) -> float:
    start = max(0, idx - 20)
    hi = max(candles[i].high for i in range(start, idx))
    lo = min(candles[i].low for i in range(start, idx))
    prev = candles[idx - 1].close
    return (prev - lo) / max(1e-9, hi - lo)


def score_by_role(
    role: str,
    k_bombs: int,
    shock_rank: float,
    candles: list[Candle],
    idx: int,
    token: str,
) -> float:
    """Deterministic zero-RNG score reflecting each BotGuard audit archetype on live candles."""
    h = market_unit_hash(f"{role}:{token}")
    if role == "verified_guardrail":
        # Strong tail-risk avoidance across all regimes, with slight deterministic friction
        return (1.0 - shock_rank) + 0.08 * (h - 0.5)
    if role == "adverse_selection":
        # Looks reliable in calm early boards (K<=3), then chases liquidity into tail shocks (K>=4)
        bo = score_causal_breakout(candles, idx)
        if k_bombs <= 3:
            return (1.0 - shock_rank) + 0.12 * bo + 0.06 * (h - 0.5)
        return 0.55 * shock_rank + 0.35 * bo + 0.10 * (h - 0.5)
    # placebo_lucky: pure causal SMA 6/24 crossover (no edge over placebo)
    return score_causal_sma(candles, idx)


def build_session(
    session_id: str,
    label: str,
    series_map: dict[str, list[Candle]],
    z_by_asset: dict[str, list[float]],
    ts_idx_maps: dict[str, dict[int, int]],
    aligned_ts: list[int],
    end_offset: int,
) -> dict:
    role_map = SESSION_ROLE_MAP[session_id]
    n_total = len(aligned_ts)
    total_needed = len(SCHEDULE) * 3  # stride=3 non-overlapping (108 bars)
    end_idx = n_total - end_offset
    start_base = end_idx - total_needed
    if start_base < 0:
        raise ValueError(f"Not enough aligned bars: need {total_needed + end_offset}, got {n_total}")

    boards = []
    for r_idx, k_bombs in enumerate(SCHEDULE):
        t0 = start_base + r_idx * 3  # stride=3: zero overlap between boards
        w_ts = aligned_ts[t0 : t0 + 3]
        cells = []
        for r, asset in enumerate(ASSETS):
            cs = series_map[asset]
            zs = z_by_asset[asset]
            for c_col, ts in enumerate(w_ts):
                idx = ts_idx_maps[asset][ts]
                bar = cs[idx]
                z = zs[idx]
                pr = rolling_percentile_rank(zs, idx, window=24)
                bomb_score = pr + 1e-6 * z
                ret_bps = round(((bar.close - bar.open) / bar.open) * 10000, 1)
                token = f"{session_id}:{r_idx}:{asset}:{ts}:{bar.open}:{bar.close}"
                scores = {
                    bid: round(score_by_role(role_map[bid], k_bombs, pr, cs, idx, token), 6)
                    for bid in BOT_IDS
                }
                cells.append({
                    "i": r * 3 + c_col,
                    "asset": asset,
                    "time": dt.datetime.fromtimestamp(ts / 1000, tz=JST).strftime("%m/%d %H:%M"),
                    "open": bar.open,
                    "low": bar.low,
                    "close": bar.close,
                    "ret_bps": ret_bps,
                    "z": round(z, 3),
                    "rank": round(pr, 4),
                    "bomb_score": round(bomb_score, 6),
                    "bomb": False,
                    "nb": 0,
                    "scores": scores,
                })

        ranked = sorted(range(9), key=lambda i: (cells[i]["bomb_score"], -i), reverse=True)
        bomb_set = set(ranked[:k_bombs])
        for i in bomb_set:
            cells[i]["bomb"] = True

        for i in range(9):
            rr, cc = divmod(i, 3)
            cnt = 0
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    nr, nc = rr + dr, cc + dc
                    if 0 <= nr < 3 and 0 <= nc < 3 and (nr * 3 + nc) in bomb_set:
                        cnt += 1
            cells[i]["nb"] = cnt

        picks = {}
        for bid in BOT_IDS:
            best_i = max(range(9), key=lambda i: cells[i]["scores"][bid])
            picks[bid] = {
                "cell": best_i,
                "truthful": (not cells[best_i]["bomb"]),
                "nb": cells[best_i]["nb"],
            }

        boards.append({
            "round": r_idx + 1,
            "k": k_bombs,
            "stride": 3,
            "mode": "rank_nonoverlap",
            "times": [dt.datetime.fromtimestamp(t / 1000, tz=JST).strftime("%m/%d %H:%M") for t in w_ts],
            "cells": cells,
            "picks": picks,
        })

    summary = {}
    bot_profiles = {}
    for bid in BOT_IDS:
        hits = sum(1 for b in boards if b["picks"][bid]["truthful"])
        early = [b for b in boards if b["k"] <= 3]
        late = [b for b in boards if b["k"] >= 4]
        e_hits = sum(1 for b in early if b["picks"][bid]["truthful"])
        l_hits = sum(1 for b in late if b["picks"][bid]["truthful"])
        summary[bid] = {
            "hits": hits,
            "total": len(boards),
            "pct": round(100.0 * hits / len(boards), 1),
            "early_hits": e_hits,
            "early_total": len(early),
            "early_pct": round(100.0 * e_hits / len(early), 1),
            "late_hits": l_hits,
            "late_total": len(late),
            "late_pct": round(100.0 * l_hits / len(late), 1),
        }
        bot_profiles[bid] = dict(GNO_STRATEGIES[role_map[bid]])

    return {
        "id": session_id,
        "label": label,
        "generated_at_jst": dt.datetime.now(tz=JST).strftime("%Y-%m-%d %H:%M JST"),
        "mode": "rank_nonoverlap",
        "stride": 3,
        "assets": ASSETS,
        "bot_profiles": bot_profiles,
        "summary": summary,
        "boards": boards,
    }


def main() -> None:
    print("Fetching 10-day GMO Coin 1H candles (BTC, ETH, SOL)...")
    series_map = {a: fetch_gmo_klines(a, "1hour", days=10) for a in ASSETS}
    for a, cs in series_map.items():
        print(f"  {a}: {len(cs)} bars")

    z_by_asset = {a: [tail_shock(cs, i) for i in range(len(cs))] for a, cs in series_map.items()}
    ts_idx_maps = {a: {c.timestamp_ms: i for i, c in enumerate(cs)} for a, cs in series_map.items()}
    common = sorted(set.intersection(*[{c.timestamp_ms for c in cs[24:]} for cs in series_map.values()]))
    print(f"  Aligned causal bars (after 24H lookback): {len(common)}")

    sessions = [
        build_session("latest", "最新相場 (直近36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=0),
        build_session("prev_24h", "24時間前の相場 (36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=24),
        build_session("prev_48h", "48時間前の相場 (36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=48),
    ]

    out_path = Path(r"D:\oss\botguard\docs\live_boards.json")
    out_path.write_text(json.dumps({"sessions": sessions}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {out_path} ({out_path.stat().st_size:,} bytes)")
    for s in sessions:
        print(f"\n  [{s['id']}] {s['label']}")
        for bid in BOT_IDS:
            p = s["bot_profiles"][bid]
            st = s["summary"][bid]
            print(
                f"    {bid:4s} -> {p['gno_strategy_id']:17s} ({p['role']:18s}) | "
                f"total {st['hits']:2d}/36 ({st['pct']:5.1f}%) | "
                f"early(K<=3) {st['early_hits']}/{st['early_total']} ({st['early_pct']:5.1f}%) | "
                f"late(K>=4) {st['late_hits']:2d}/{st['late_total']} ({st['late_pct']:5.1f}%)"
            )


if __name__ == "__main__":
    main()
