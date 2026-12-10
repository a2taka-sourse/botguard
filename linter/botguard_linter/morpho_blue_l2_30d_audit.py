#!/usr/bin/env python3
"""
Track A: Morpho Blue (Arbitrum) 30-Day Real Liquidation & Competition Scan
(Note: Base free public RPCs restrict eth_getLogs to 0-50 blocks or return 429/403; Arbitrum official RPC supports 500k blocks.)
"""
import json
import os
import statistics
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta

TOPIC_LIQUIDATE = "0xa4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41"
JST = timezone(timedelta(hours=9))
FLASH_SLIP_RATE = 0.0020
DAYS = 30

RPC_URL = "https://arb1.arbitrum.io/rpc"
MORPHO = "0x6c247b1F6182318877311737BaC0844bAa518F5e"
WETH = "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1"
AAVE_ORACLE = "0xb56c2F0B653B2e0b10C9b928C8580Ac5Df02C7C7"


def rpc_call(method, params, timeout=20, retries=4):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                RPC_URL,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-MorphoAudit/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if "error" in data:
                last_err = RuntimeError(str(data["error"]))
                time.sleep(0.3 * (2 ** attempt))
                continue
            return data["result"]
        except Exception as e:
            last_err = e
            time.sleep(0.3 * (2 ** attempt))
    raise last_err


def get_block_ts(bn):
    return int(rpc_call("eth_getBlockByNumber", [hex(bn), False])["timestamp"], 16)


def find_block_by_ts(latest_bn, latest_ts, target_ts):
    est_diff = int((latest_ts - target_ts) * 4.0)
    lo = max(1, latest_bn - int(est_diff * 1.35))
    hi = latest_bn
    while get_block_ts(lo) > target_ts and lo > 1:
        hi = lo
        lo = max(1, lo - est_diff)
    for _ in range(14):
        if hi - lo <= 200:
            break
        mid = (lo + hi) // 2
        if get_block_ts(mid) < target_ts:
            lo = mid
        else:
            hi = mid
    return lo, get_block_ts(lo)


def fetch_logs(frm, to):
    return rpc_call("eth_getLogs", [{"address": MORPHO, "topics": [TOPIC_LIQUIDATE], "fromBlock": hex(frm), "toBlock": hex(to)}])


def decode_symbol(hex_str):
    if not hex_str or hex_str == "0x":
        return "UNKNOWN"
    raw = bytes.fromhex(hex_str[2:])
    if len(raw) == 32:
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace") or "UNKNOWN"
    if len(raw) >= 64:
        off = int.from_bytes(raw[0:32], "big")
        if off + 32 <= len(raw):
            ln = int.from_bytes(raw[off : off + 32], "big")
            return raw[off + 32 : off + 32 + ln].decode("utf-8", errors="replace").strip("\x00") or "UNKNOWN"
    return "UNKNOWN"


def get_market_params(market_id):
    res = rpc_call("eth_call", [{"to": MORPHO, "data": "0x2c3c9157" + market_id[2:].lower().rjust(64, "0")}, "latest"])
    raw = bytes.fromhex(res[2:])
    loan_token = "0x" + raw[12:32].hex()
    col_token = "0x" + raw[44:64].hex()
    lltv = int.from_bytes(raw[128:160], "big") / 1e18
    lif = min(1.15, 1.0 / (0.3 * lltv + 0.7)) if lltv > 0 else 1.0
    return {
        "market_id": market_id,
        "loan_token": loan_token.lower(),
        "collateral_token": col_token.lower(),
        "lltv": round(lltv, 4),
        "bonus_rate": round(lif - 1.0, 4),
    }


def get_token_info(addr):
    a = addr.lower()
    pad = a[2:].rjust(64, "0")
    try:
        sym = decode_symbol(rpc_call("eth_call", [{"to": a, "data": "0x95d89b41"}, "latest"]))
    except Exception:
        sym = a[:8]
    try:
        dec = int(rpc_call("eth_call", [{"to": a, "data": "0x313ce567"}, "latest"]), 16)
    except Exception:
        dec = 18
    price_usd = 0.0
    try:
        p = int(rpc_call("eth_call", [{"to": AAVE_ORACLE, "data": "0xb3596f07" + pad}, "latest"]), 16)
        if p > 0:
            price_usd = p / 1e8
    except Exception:
        pass
    if price_usd == 0.0 and sym in ("USDC", "USDT", "USD₮0", "USDbC", "DAI", "EURC"):
        price_usd = 1.0
    return {"address": a, "symbol": sym, "decimals": dec, "price_usd": price_usd}


def compute_hhi(weights):
    tot = sum(weights.values())
    return sum((v / tot) ** 2 for v in weights.values()) if tot > 0 else 0.0


def main():
    t0 = time.time()
    latest_bn = int(rpc_call("eth_blockNumber", []), 16)
    latest_ts = get_block_ts(latest_bn)
    start_bn, start_ts = find_block_by_ts(latest_bn, latest_ts, latest_ts - DAYS * 86400)
    eth_price = int(rpc_call("eth_call", [{"to": AAVE_ORACLE, "data": "0xb3596f07" + WETH[2:].lower().rjust(64, "0")}, "latest"]), 16) / 1e8

    chunks = []
    cur = start_bn
    while cur <= latest_bn:
        nxt = min(latest_bn, cur + 500_000 - 1)
        chunks.append((cur, nxt))
        cur = nxt + 1

    raw_logs = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for f in as_completed([ex.submit(fetch_logs, a, b) for a, b in chunks]):
            res = f.result()
            if res:
                raw_logs.extend(res)

    seen = set()
    logs = []
    for lg in raw_logs:
        k = (lg["transactionHash"], lg["logIndex"])
        if k not in seen:
            seen.add(k)
            logs.append(lg)

    market_ids = sorted({lg["topics"][1].lower() for lg in logs})
    markets = {mid: get_market_params(mid) for mid in market_ids}
    tokens = sorted({m["loan_token"] for m in markets.values()} | {m["collateral_token"] for m in markets.values()})
    token_meta = {a: get_token_info(a) for a in tokens}

    events = []
    for lg in logs:
        mid = lg["topics"][1].lower()
        caller = "0x" + lg["topics"][2][-40:].lower()
        d = lg["data"][2:]
        repaid_assets = int(d[0:64], 16)
        seized_assets = int(d[128:192], 16)
        m = markets[mid]
        lm = token_meta[m["loan_token"]]
        cm = token_meta[m["collateral_token"]]
        repaid_usd = (repaid_assets / (10 ** lm["decimals"])) * lm["price_usd"]
        if repaid_usd == 0.0 and cm["price_usd"] > 0:
            repaid_usd = ((seized_assets / (10 ** cm["decimals"])) * cm["price_usd"]) / (1.0 + m["bonus_rate"])
        events.append({
            "tx_hash": lg["transactionHash"],
            "tx_index": int(lg["transactionIndex"], 16),
            "pair": f"{cm['symbol']}/{lm['symbol']}",
            "bonus_rate": m["bonus_rate"],
            "caller": caller,
            "repaid_usd": repaid_usd,
            "gross_bonus_usd": repaid_usd * m["bonus_rate"],
        })

    unique_txs = list({e["tx_hash"] for e in events})[:100]
    tx_gas = {}

    def fetch_gas(txh):
        rcpt = rpc_call("eth_getTransactionReceipt", [txh])
        if not rcpt:
            return txh, None
        return txh, (int(rcpt.get("gasUsed", "0x0"), 16) * int(rcpt.get("effectiveGasPrice", "0x0"), 16) / 1e18) * eth_price

    with ThreadPoolExecutor(max_workers=6) as ex:
        for txh, g in ex.map(fetch_gas, unique_txs):
            if g is not None:
                tx_gas[txh] = g

    med_gas = statistics.median(tx_gas.values()) if tx_gas else 0.04
    for e in events:
        g = tx_gas.get(e["tx_hash"], med_gas)
        e["net_profit_usd"] = e["gross_bonus_usd"] - e["repaid_usd"] * FLASH_SLIP_RATE - g

    actual_days = max(0.01, (latest_ts - start_ts) / 86400.0)
    callers = Counter(e["caller"] for e in events)
    niche = [e for e in events if e["tx_index"] >= 5 and 50.0 <= e["repaid_usd"] <= 2000.0]
    niche_callers = Counter(e["caller"] for e in niche)

    pair_stats = defaultdict(lambda: {"count": 0, "repaid_usd": 0.0, "niche_count": 0, "niche_net_usd": 0.0, "bonus_rate": 0.0})
    for e in events:
        ps = pair_stats[e["pair"]]
        ps["count"] += 1
        ps["repaid_usd"] += e["repaid_usd"]
        ps["bonus_rate"] = e["bonus_rate"]
        if e["tx_index"] >= 5 and 50.0 <= e["repaid_usd"] <= 2000.0:
            ps["niche_count"] += 1
            ps["niche_net_usd"] += e["net_profit_usd"]

    out = {
        "timestamp_jst": datetime.now(JST).isoformat(),
        "Arbitrum": {
            "actual_days": round(actual_days, 2),
            "elapsed_sec": round(time.time() - t0, 1),
            "total_events": len(events),
            "events_per_day": round(len(events) / actual_days, 2),
            "unique_markets": len(markets),
            "unique_liquidators": len(callers),
            "hhi_count": round(compute_hhi(callers), 4),
            "total_repaid_usd": round(sum(e["repaid_usd"] for e in events), 2),
            "median_tx_index": round(statistics.median([e["tx_index"] for e in events]), 1) if events else None,
            "slow_lane_pct": round(100.0 * sum(1 for e in events if e["tx_index"] >= 5) / len(events), 1) if events else 0.0,
            "median_gas_usd": round(med_gas, 4),
            "niche_count": len(niche),
            "niche_total_net_usd": round(sum(e["net_profit_usd"] for e in niche), 2),
            "niche_median_net_usd": round(statistics.median([e["net_profit_usd"] for e in niche]), 2) if niche else 0.0,
            "niche_hhi": round(compute_hhi(niche_callers), 4),
            "top_pairs": sorted([{"pair": k, **v} for k, v in pair_stats.items()], key=lambda x: x["niche_net_usd"], reverse=True)[:8],
        },
        "Base": {
            "status": "skipped_public_rpc_limit",
            "reason": "Free Base public RPCs cap eth_getLogs at 0-50 blocks or return 429/403; requires paid RPC (Alchemy/QuickNode) for 30d scan.",
        },
    }
    out_path = r"D:\oss\botguard\logs\morpho_blue_l2_30d_audit_20261210.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print("Saved Morpho Blue audit cleanly:", out["Arbitrum"]["total_events"], "events, niche net=$", out["Arbitrum"]["niche_total_net_usd"])


if __name__ == "__main__":
    main()
