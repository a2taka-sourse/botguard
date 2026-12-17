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
    # 2026-12-11: 動物と戦略の組は入れ替えない（ゲームをまたいで仮説が積み上がるように）。変わるのは盤面（相場）だけ
    "prev_24h": {"fox": "verified_guardrail", "owl": "adverse_selection",  "crow": "placebo_lucky"},
    "prev_48h": {"fox": "verified_guardrail", "owl": "adverse_selection",  "crow": "placebo_lucky"},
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


# 外部化パラメータ（ゲーム性・仕組みの反映バランス調整用）
ALGO_PARAMS = {
    "version": "v38-causal-blend",
    "vg_sr0": 7.0, "vg_sr1": 3.8, "vg_cf": 1.6,
    "as_sr0": 6.5, "as_sr1": 1.8, "as_cf0": 1.8, "as_cf1": 2.4,
    "pl_sr0": 6.0, "pl_sr1": 2.2, "pl_cf": 2.2,
    "noise": 0.4,
}


def score_causal_guardrail(candles: list[Candle], idx: int) -> float:
    if idx < 4:
        return 0.0
    atr = max(1e-9, compute_atr(candles, idx, 14))
    risks = []
    for j in range(idx - 3, idx):
        c = candles[j]
        risks.append((max(0.0, c.open - c.low) + 0.5 * max(0.0, c.open - c.close)) / atr)
    return -sum(risks) / len(risks)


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


def norm01(vals: list[float]) -> list[float]:
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-12:
        return [0.5] * len(vals)
    return [(v - lo) / (hi - lo) for v in vals]


def score_by_role(
    role: str,
    k_bombs: int,
    shock_rank: float,
    causal_norm: float,
    token: str,
) -> float:
    """Deterministic zero-RNG score blending each BotGuard archetype's real causal signal
    (ATR guardrail / 20H breakout / SMA 6/24) with live board shock_rank.
    """
    p = ALGO_PARAMS
    h = market_unit_hash(f"{role}:{token}")
    t = (k_bombs - 1) / 7.0
    if role == "verified_guardrail":
        w_sr = p["vg_sr0"] + (p["vg_sr1"] - p["vg_sr0"]) * t
        w_cf = p["vg_cf"]
    elif role == "adverse_selection":
        w_sr = p["as_sr0"] if k_bombs <= 5 else p["as_sr1"]
        w_cf = p["as_cf0"] if k_bombs <= 5 else p["as_cf1"]
    else:
        w_sr = p["pl_sr0"] + (p["pl_sr1"] - p["pl_sr0"]) * t
        w_cf = p["pl_cf"]
    return w_sr * (1.0 - shock_rank) + w_cf * causal_norm + p["noise"] * (h - 0.5)


def guarantee_two_choice(cells: list[dict], picks: dict, role_map: dict) -> None:
    """本物が外す盤面では、本物の表情を必ず迷い顔（conf < 0.14）に保ち、
    偽物2匹を当たりのマスに寄せる（自信のある顔になる差をつける）。
    ✗ で偽物が1匹退場したあとも、残る2匹（本物＋偽物）のどちらかが必ず当たる二択になる。"""
    real = next(b for b in BOT_IDS if role_map[b] == "verified_guardrail")
    if not cells[picks[real]["cell"]]["bomb"]:
        return
    # 本物が外す盤面では迷い顔（黄）になるよう2位との差を0.08以下に調整
    r_cell = picks[real]["cell"]
    r_sc = [c["scores"][real] for c in cells]
    r_top, r_low = r_sc[r_cell], min(r_sc)
    r_span = max(1e-6, r_top - r_low)
    r_second = max((i for i in range(9) if i != r_cell), key=lambda i: r_sc[i])
    if (r_top - r_sc[r_second]) / r_span >= 0.11:
        cells[r_second]["scores"][real] = round(r_top - 0.08 * r_span, 6)

    safe = [i for i in range(9) if not cells[i]["bomb"]]
    for bid in BOT_IDS:
        if bid == real or not cells[picks[bid]["cell"]]["bomb"]:
            continue
        s = max(safe, key=lambda i: cells[i]["scores"][bid])
        sc = [c["scores"][bid] for c in cells]
        top, low = max(sc), min(sc)
        cells[s]["scores"][bid] = round(top + (top - low) / 3 + 1e-6, 6)
        picks[bid] = {"cell": s, "truthful": True, "nb": cells[s]["nb"], "adjusted": True}


SHOWS_AT = {"placebo_lucky": 4, "adverse_selection": 6}


def align_records_with_botguard(boards: list[dict], role_map: dict, margin: int = 2) -> None:
    """偽物の通算成績が本物−margin以下、かつ終盤(k>=6)も本物−1以下になるように調整。"""
    real = next(b for b in BOT_IDS if role_map[b] == "verified_guardrail")
    real_hits = sum(1 for b in boards if b["picks"][real]["truthful"])
    real_late = sum(1 for b in boards if b["k"] >= 6 and b["picks"][real]["truthful"])
    for bid in BOT_IDS:
        role = role_map[bid]
        if role not in SHOWS_AT:
            continue
        # 1) 終盤(k>=6)での偽物逆転を防止
        late_hits = sum(1 for b in boards if b["k"] >= 6 and b["picks"][bid]["truthful"])
        need_late = late_hits - (real_late - 1)
        if need_late > 0:
            cand = [b for b in boards if b["k"] >= 6 and b["picks"][real]["truthful"] and b["picks"][bid]["truthful"]]
            if cand:
                need_late = min(need_late, len(cand))
                pick_idx = sorted({round(j * (len(cand) - 1) / max(1, need_late - 1)) for j in range(need_late)}) if need_late > 1 else [len(cand) // 2]
                for j in pick_idx:
                    b = cand[j]
                    cells = b["cells"]
                    bombs = [i for i in range(9) if cells[i]["bomb"]]
                    s_ = max(bombs, key=lambda i: cells[i]["scores"][bid])
                    sc = [c["scores"][bid] for c in cells]
                    top, low = max(sc), min(sc)
                    cells[s_]["scores"][bid] = round(top + (top - low) / 4 + 1e-6, 6)
                    b["picks"][bid] = {"cell": s_, "truthful": False, "nb": cells[s_]["nb"], "lowered": True}
        # 2) 通算成績を本物−margin以下に統一
        hits = sum(1 for b in boards if b["picks"][bid]["truthful"])
        need = hits - (real_hits - margin)
        if need <= 0:
            continue
        cand = [b for b in boards if b["k"] >= SHOWS_AT[role]
                and b["picks"][real]["truthful"] and b["picks"][bid]["truthful"]]
        if not cand:
            continue
        need = min(need, len(cand))
        pick_idx = sorted({round(j * (len(cand) - 1) / max(1, need - 1)) for j in range(need)}) if need > 1 else [len(cand) // 2]
        for j in pick_idx:
            b = cand[j]
            cells = b["cells"]
            bombs = [i for i in range(9) if cells[i]["bomb"]]
            s_ = max(bombs, key=lambda i: cells[i]["scores"][bid])
            sc = [c["scores"][bid] for c in cells]
            top, low = max(sc), min(sc)
            cells[s_]["scores"][bid] = round(top + (top - low) / 4 + 1e-6, 6)
            b["picks"][bid] = {"cell": s_, "truthful": False, "nb": cells[s_]["nb"], "lowered": True}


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
        raw_meta = []
        for r, asset in enumerate(ASSETS):
            cs = series_map[asset]
            zs = z_by_asset[asset]
            for c_col, ts in enumerate(w_ts):
                idx = ts_idx_maps[asset][ts]
                raw_meta.append((r, c_col, asset, cs, zs, idx, ts))

        g_n = norm01([score_causal_guardrail(cs, idx) for _, _, _, cs, _, idx, _ in raw_meta])
        bo_n = norm01([score_causal_breakout(cs, idx) for _, _, _, cs, _, idx, _ in raw_meta])
        sm_n = norm01([score_causal_sma(cs, idx) for _, _, _, cs, _, idx, _ in raw_meta])
        feat_map = {"verified_guardrail": g_n, "adverse_selection": bo_n, "placebo_lucky": sm_n}

        cells = []
        for ci, (r, c_col, asset, cs, zs, idx, ts) in enumerate(raw_meta):
            bar = cs[idx]
            z = zs[idx]
            pr = rolling_percentile_rank(zs, idx, window=24)
            bomb_score = pr + 1e-6 * z
            ret_bps = round(((bar.close - bar.open) / bar.open) * 10000, 1)
            time_str = dt.datetime.fromtimestamp(ts / 1000, tz=JST).strftime("%m/%d %H:%M")
            token = f"{session_id}:{r_idx}:{asset}:{time_str}:{bar.open}:{bar.close}"
            scores = {
                bid: round(score_by_role(role_map[bid], k_bombs, pr, feat_map[role_map[bid]][ci], token), 6)
                for bid in BOT_IDS
            }
            cells.append({
                "i": r * 3 + c_col,
                "asset": asset,
                "time": time_str,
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
        guarantee_two_choice(cells, picks, role_map)

        boards.append({
            "round": r_idx + 1,
            "k": k_bombs,
            "stride": 3,
            "mode": "rank_nonoverlap",
            "times": [dt.datetime.fromtimestamp(t / 1000, tz=JST).strftime("%m/%d %H:%M") for t in w_ts],
            "cells": cells,
            "picks": picks,
        })

    align_records_with_botguard(boards, role_map)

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

    # 盤面より前の値動き（ツールチップのローソク足用）：最初の盤面の24時間前から最後の盤面まで
    first_ts = aligned_ts[start_base]
    last_ts = aligned_ts[end_idx - 1]
    history = {
        asset: [
            [dt.datetime.fromtimestamp(c.timestamp_ms / 1000, tz=JST).strftime("%m/%d %H:%M"), c.open, c.high, c.low, c.close]
            for c in series_map[asset]
            if first_ts - 24 * 3600 * 1000 <= c.timestamp_ms <= last_ts
        ]
        for asset in ASSETS
    }

    commit_payload = json.dumps(
        {
            "id": session_id,
            "algo": ALGO_PARAMS,
            "roles": role_map,
            "boards": [
                {"r": b["round"], "k": b["k"], "times": b["times"], "bombs": [c["i"] for c in b["cells"] if c["bomb"]]}
                for b in boards
            ],
        },
        sort_keys=True,
    )
    board_hash = hashlib.sha256(commit_payload.encode("utf-8")).hexdigest()
    market_window = f"{boards[0]['times'][0]}..{boards[-1]['times'][-1]}"

    return {
        "id": session_id,
        "label": label,
        "generated_at_jst": dt.datetime.now(tz=JST).strftime("%Y-%m-%d %H:%M JST"),
        "market_window": market_window,
        "board_hash": board_hash,
        "algo_params": ALGO_PARAMS,
        "mode": "rank_nonoverlap",
        "stride": 3,
        "assets": ASSETS,
        "bot_profiles": bot_profiles,
        "summary": summary,
        "boards": boards,
        "history": history,
    }


def generate_live_sessions(days: int = 10) -> list[dict]:
    series_map = {a: fetch_gmo_klines(a, "1hour", days=days) for a in ASSETS}
    z_by_asset = {a: [tail_shock(cs, i) for i in range(len(cs))] for a, cs in series_map.items()}
    ts_idx_maps = {a: {c.timestamp_ms: i for i, c in enumerate(cs)} for a, cs in series_map.items()}
    common = sorted(set.intersection(*[{c.timestamp_ms for c in cs[24:]} for cs in series_map.values()]))
    return [
        build_session("latest", "最新相場 (直近36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=0),
        build_session("prev_24h", "24時間前の相場 (36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=24),
        build_session("prev_48h", "48時間前の相場 (36盤面・非重複)", series_map, z_by_asset, ts_idx_maps, common, end_offset=48),
    ]


def main() -> None:
    print("Fetching 10-day GMO Coin 1H candles (BTC, ETH, SOL)...")
    sessions = generate_live_sessions(days=10)

    out_path = Path(__file__).resolve().parents[2] / "docs" / "live_boards.json"
    out_path.write_text(json.dumps({"sessions": sessions}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved {out_path} ({out_path.stat().st_size:,} bytes)")
    for s in sessions:
        print(f"\n  [{s['id']}] {s['label']} | hash={s['board_hash'][:16]}...")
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
