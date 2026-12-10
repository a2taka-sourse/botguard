"""End-to-end real-market BotGuard audit on live GMO Coin & bitbank candles."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Sequence

from exchange_data import fetch_bitbank_klines, fetch_gmo_klines
from linter import format_gnokey_call, lint_strategy
from tombstone_index import TombstoneIndex


def naive_mean_reversion(series: Sequence[float], idx: int) -> int:
    if idx < 2:
        return 0
    ret = (series[idx] - series[idx - 1]) / series[idx - 1]
    return -1 if ret > 0.004 else (1 if ret < -0.004 else 0)


def sma_crossover(series: Sequence[float], idx: int) -> int:
    if idx < 24:
        return 0
    fast = sum(series[idx - 5 : idx + 1]) / 6.0
    slow = sum(series[idx - 23 : idx + 1]) / 24.0
    if fast > slow * 1.002:
        return 1
    if fast < slow * 0.998:
        return -1
    return 0


def breakout_20h(series: Sequence[float], idx: int) -> int:
    if idx < 20:
        return 0
    window = series[idx - 20 : idx]
    if series[idx] > max(window):
        return 1
    if series[idx] < min(window):
        return -1
    return 0


def main() -> None:
    print("=== Fetching Live 1H Candles (Last 10 Days) ===")
    gmo_btc = fetch_gmo_klines("BTC", "1hour", days=10)
    bb_eth = fetch_bitbank_klines("eth_jpy", "1hour", days=10)
    print(f"GMO Coin BTC/JPY bars: {len(gmo_btc)}")
    print(f"bitbank  ETH/JPY bars: {len(bb_eth)}\n")

    tombstones = TombstoneIndex(dim=128, duplicate_threshold=0.80)

    audits = [
        (
            "gmo-btc-mr-01",
            "GMO BTC 1H Naive Mean Reversion",
            "gmo_coin BTC 1h naive mean reversion short after 0.4pct spike maker -1bp",
            [c.close for c in gmo_btc],
            naive_mean_reversion,
            3,
            -1.0,  # GMO Maker -0.01%
            3.0,   # adverse selection
        ),
        (
            "gmo-btc-sma-01",
            "GMO BTC 1H SMA 6/24 Crossover",
            "gmo_coin BTC 1h simple moving average 6 24 crossover taker 5bp",
            [c.close for c in gmo_btc],
            sma_crossover,
            2,
            5.0,   # GMO Taker 0.05%
            2.0,
        ),
        (
            "bb-eth-bo-01",
            "bitbank ETH 1H 20H Breakout",
            "bitbank eth_jpy 1h 20-hour Donchian channel breakout maker -2bp",
            [c.close for c in bb_eth],
            breakout_20h,
            2,
            -2.0,  # bitbank Alt Maker -0.02%
            4.0,
        ),
    ]

    for sid, name, desc, closes, fn, trials, fee_bps, adv_bps in audits:
        if len(closes) < 60:
            print(f"[SKIP] {sid}: insufficient candles ({len(closes)})")
            continue
        res = lint_strategy(
            sid,
            name,
            closes,
            fn,
            trials_count=trials,
            fee_bps=fee_bps,
            adverse_selection_bps=adv_bps,
        )
        print(f"--- {sid} ({name}) ---")
        print(json.dumps(asdict(res), indent=2))
        if not res.passed:
            tombstones.add_tombstone(sid, desc, res.failure_reason, res.digest_sha256)
        print("gnokey:", format_gnokey_call(res, "gno.land/r/<YOUR_ADDR>/botguard"))
        print()

    # Demonstrate TurboQuant 4-bit Tombstone duplicate blocking
    clone_desc = "gmo_coin BTC 1h naive mean reversion short after 0.45pct spike maker -1bp"
    dup_check = tombstones.check_duplicate(clone_desc)
    print("=== TurboQuant 4-bit Tombstone Duplicate Gate ===")
    print("Candidate:", clone_desc)
    print(json.dumps(dup_check, indent=2))
    print("\n=== Compression & KL-UOT Bridge Stats ===")
    print(json.dumps(tombstones.compression_stats(), indent=2))


if __name__ == "__main__":
    main()
