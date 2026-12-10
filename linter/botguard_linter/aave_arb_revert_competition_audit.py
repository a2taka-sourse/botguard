#!/usr/bin/env python3
"""
Phase 3.5: Arbitrum Aave v3 Hidden Revert Competition & Real Win-Rate Audit
For each real target-niche liquidation in arb_phase3_replay_targets.json:
  - Scans all transactions in blocks [liq_block - 1 .. liq_block + 4] (~1.25s window)
  - Detects competing bot txs targeting the SAME borrower (via calldata match) or Aave Pool liquidationCall
  - Fetches receipts for every matching tx to separate WINNERS (status=1) vs REVERTED LOSERS (status=0)
  - Measures exact loser count, revert gas cost (USD), same-block vs delayed-block race, and implied EV
"""
import json
import os
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

RPC_URL = "https://arb1.arbitrum.io/rpc"
AAVE_POOL = "0x794a61358d6845594f94dc1db02a252b5b4814ad"
JST = timezone(timedelta(hours=9))


def rpc_call(method, params, timeout=20, retries=3):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                RPC_URL,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-RevertAudit/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if "error" in data:
                raise RuntimeError(str(data["error"]))
            return data["result"]
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.3 * (2 ** attempt))
    raise last_err


def audit_target(target, eth_price, block_cache):
    liq_blk = int(target["block"])
    win_hash = target["tx_hash"].lower()
    borrower_no0x = target["user"][2:].lower()

    # Fetch blocks [liq_blk - 1 .. liq_blk + 4]
    matched_txs = []
    block_total_reverts = 0

    for b in range(liq_blk - 1, liq_blk + 5):
        if b not in block_cache:
            block_cache[b] = rpc_call("eth_getBlockByNumber", [hex(b), True])
        blk_obj = block_cache[b]
        if not blk_obj:
            continue
        for tx in blk_obj.get("transactions", []):
            txh = tx["hash"].lower()
            inp = (tx.get("input") or "").lower()
            to_addr = (tx.get("to") or "").lower()
            # Direct match: tx calldata references this exact borrower OR is the winning tx
            if txh == win_hash or borrower_no0x in inp:
                matched_txs.append({
                    "block": b,
                    "block_offset": b - liq_blk,
                    "tx_index": int(tx["transactionIndex"], 16),
                    "tx_hash": txh,
                    "from": tx["from"].lower(),
                    "to": to_addr,
                    "is_winner_tx": (txh == win_hash),
                })

    # Fetch receipts for all matched txs
    winners = []
    losers = []
    same_block_losers = 0
    for m in matched_txs:
        rcpt = rpc_call("eth_getTransactionReceipt", [m["tx_hash"]])
        if not rcpt:
            continue
        status = int(rcpt.get("status", "0x0"), 16)
        gu = int(rcpt.get("gasUsed", "0x0"), 16)
        egp = int(rcpt.get("effectiveGasPrice", "0x0"), 16)
        gas_usd = (gu * egp / 1e18) * eth_price
        m["status"] = status
        m["gas_used"] = gu
        m["gas_usd"] = round(gas_usd, 4)
        if m["is_winner_tx"]:
            winners.append(m)
        elif status == 0:
            losers.append(m)
            if m["block_offset"] == 0:
                same_block_losers += 1
        else:
            # Another successful tx touching same borrower (e.g. partial liquidation or repay)
            winners.append(m)

    total_racers = 1 + len(losers)
    implied_win_rate = 1.0 / total_racers
    avg_loser_gas = statistics.mean([x["gas_usd"] for x in losers]) if losers else 0.0
    win_gas = winners[0]["gas_usd"] if winners else 0.25

    return {
        "block": liq_blk,
        "tx_index": target["tx_index"],
        "pair": f"{target['collateral_symbol']}->{target['debt_symbol']}",
        "debt_usd": target["debt_usd"],
        "borrower": target["user"],
        "win_gas_usd": win_gas,
        "reverted_losers_total": len(losers),
        "reverted_losers_same_block": same_block_losers,
        "reverted_losers_plus1_4_blk": len(losers) - same_block_losers,
        "total_racers": total_racers,
        "implied_equal_win_rate_pct": round(implied_win_rate * 100, 1),
        "avg_loser_revert_gas_usd": round(avg_loser_gas, 4),
        "loser_offsets": [x["block_offset"] for x in losers],
    }


def main():
    t0 = time.time()
    with open(r"D:\oss\botguard\logs\arb_phase3_replay_targets.json", "r", encoding="utf-8") as f:
        data = json.load(f)
    with open(r"D:\oss\botguard\logs\aave_arb_phase3_paper_replay_20261210.json", "r", encoding="utf-8") as f:
        p3 = json.load(f)

    eth_price = data["eth_price_usd"]
    net_map = {r["tx_hash"].lower(): r["net_profit_usd"] for r in p3["replays"]}
    exec_map = {r["tx_hash"].lower(): r["final_execute"] for r in p3["replays"]}
    targets = [t for t in data["targets"][:15] if exec_map.get(t["tx_hash"].lower(), False)]

    block_cache = {}
    results = []
    for idx, t in enumerate(targets, 1):
        res = audit_target(t, eth_price, block_cache)
        net_p = net_map.get(t["tx_hash"].lower(), 0.0)
        res["phase3_net_usd"] = net_p
        p_win = 1.0 / res["total_racers"]
        rev_cost = res["avg_loser_revert_gas_usd"] if res["reverted_losers_total"] > 0 else 0.05
        # Conservative EV assuming equal speed among racers (and also 50% slower = 1/(total_racers+1))
        res["ev_equal_speed_usd"] = round(p_win * net_p - (1.0 - p_win) * rev_cost, 2)
        p_entry = 1.0 / (res["total_racers"] + 1)
        res["ev_new_entrant_usd"] = round(p_entry * net_p - (1.0 - p_entry) * rev_cost, 2)
        results.append(res)
        print(
            f"#{idx:02d} blk={res['block']} idx={res['tx_index']:2d} {res['pair']:14s} "
            f"net=${net_p:6.2f} | racers={res['total_racers']:2d} (same_blk_rev={res['reverted_losers_same_block']}, "
            f"+1..4blk_rev={res['reverted_losers_plus1_4_blk']}) | rev_gas=${res['avg_loser_revert_gas_usd']:.4f} | "
            f"EV(new_entrant)=${res['ev_new_entrant_usd']:+6.2f}"
        )

    uncontested = sum(1 for r in results if r["reverted_losers_total"] == 0)
    all_rev_gas = [r["avg_loser_revert_gas_usd"] for r in results if r["reverted_losers_total"] > 0]
    med_racers = statistics.median([r["total_racers"] for r in results])
    med_rev_gas = statistics.median(all_rev_gas) if all_rev_gas else 0.0
    tot_ev = round(sum(r["ev_new_entrant_usd"] for r in results), 2)
    med_ev = round(statistics.median([r["ev_new_entrant_usd"] for r in results]), 2)

    summary = {
        "timestamp_jst": datetime.now(JST).isoformat(),
        "elapsed_sec": round(time.time() - t0, 1),
        "audited_exec_pass_events": len(results),
        "uncontested_zero_revert_events": uncontested,
        "uncontested_pct": round(100.0 * uncontested / max(1, len(results)), 1),
        "median_racers_per_event": med_racers,
        "max_racers_per_event": max(r["total_racers"] for r in results),
        "median_loser_revert_gas_usd": round(med_rev_gas, 4),
        "total_new_entrant_ev_usd": tot_ev,
        "median_new_entrant_ev_usd": med_ev,
        "events": results,
    }

    out_path = r"D:\oss\botguard\logs\aave_arb_revert_competition_20261210.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print(
        f"\n=== REVERT COMPETITION SUMMARY ({len(results)} EXEC_PASS events) ===\n"
        f"Uncontested (0 reverts in [-1..+4] blk): {uncontested}/{len(results)} ({summary['uncontested_pct']}%)\n"
        f"Median Racers: {med_racers} (Max: {summary['max_racers_per_event']}) | "
        f"Median Loser Revert Gas: ${med_rev_gas:.4f}\n"
        f"Total New-Entrant EV: ${tot_ev:+,.2f} (Median: ${med_ev:+.2f}/event) | elapsed={summary['elapsed_sec']}s"
    )


if __name__ == "__main__":
    main()
