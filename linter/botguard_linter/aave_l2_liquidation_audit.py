"""Real On-Chain Aave v3 L2 Liquidation Log Audit (Base & Arbitrum).

Fetches actual `LiquidationCall` event logs & transaction receipts from public L2 RPCs
(zero API keys, pure Python stdlib) to measure:
1. Real liquidation frequency & ticket-size distribution (including $10-$500 long-tail)
2. Real L2 gas cost (ETH & USD) from `eth_getTransactionReceipt`
3. Real competition intensity: unique liquidators, top-3 share, and `transactionIndex`
   (top-of-block MEV war vs slow-lane uncontested liquidations)
4. Estimated net profit after gas, 0.05% flashloan fee (or 0% Balancer/Morpho), and DEX slippage.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections import Counter
from pathlib import Path

# keccak256("LiquidationCall(address,address,address,uint256,uint256,address,bool)")
LIQ_TOPIC0 = "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"

CHAINS = {
    "Base": {
        "rpcs": [
            "https://mainnet.base.org",
            "https://base.llamarpc.com",
            "https://base-rpc.publicnode.com",
        ],
        "pool": "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5",
        "block_time_s": 2.0,
        "chunk_blocks": 9500,
        "chunks": 12,  # ~114,000 blocks (~2.6 days on Base)
        "tokens": {
            "0x4200000000000000000000000000000000000006": ("WETH", 18, "ETH"),
            "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": ("USDC", 6, "USD"),
            "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca": ("USDbC", 6, "USD"),
            "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": ("cbBTC", 8, "BTC"),
            "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22": ("cbETH", 18, "ETH"),
            "0xc1cba3fcea344f92d9239c08c0568f6f2f0ee452": ("wstETH", 18, "ETH"),
            "0x04c0599ae5a44757c0af6f9ec3b93da8976c150a": ("weETH", 18, "ETH"),
            "0x940181a94a35a4569e4529a3cdfb74e38fd98631": ("AERO", 18, "AERO"),
        },
    },
    "Arbitrum": {
        "rpcs": [
            "https://arb1.arbitrum.io/rpc",
            "https://arbitrum-one-rpc.publicnode.com",
            "https://arbitrum.llamarpc.com",
        ],
        "pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
        "block_time_s": 0.25,
        "chunk_blocks": 45000,
        "chunks": 10,  # ~450,000 blocks (~1.3 days on Arbitrum)
        "tokens": {
            "0x82af49447d8a07e3bd95bd0d56f35241523fbab1": ("WETH", 18, "ETH"),
            "0xaf88d065e77c8cc2239327c5edb3a432268e5831": ("USDC", 6, "USD"),
            "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8": ("USDC.e", 6, "USD"),
            "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9": ("USDT", 6, "USD"),
            "0xda10009cbd5d07dd0cecc66161fc93d7c9000da1": ("DAI", 18, "USD"),
            "0x2f2a2543b76a4166549f7aaab2e75bef0aefC5b0".lower(): ("WBTC", 8, "BTC"),
            "0x5979d7b546e38e414f7e9822514be443a4800529": ("wstETH", 18, "ETH"),
            "0x912ce59144191c1204e64559fe8253a0e49e6548": ("ARB", 18, "ARB"),
        },
    },
}


def rpc_call(rpcs: list[str], method: str, params: list, timeout: float = 12.0):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for url in rpcs:
        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-LiqAudit/0.1"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if "result" in data and data["result"] is not None:
                    return data["result"], url
                last_err = data.get("error")
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"All RPCs failed for {method}: {last_err}")


def fetch_spot_prices() -> dict[str, float]:
    """Fetch live USD prices from Hyperliquid `allMids` (zero API key)."""
    prices = {"USD": 1.0, "ETH": 3000.0, "BTC": 95000.0, "ARB": 0.5, "AERO": 1.0}
    try:
        req = urllib.request.Request(
            "https://api.hyperliquid.xyz/info",
            data=json.dumps({"type": "allMids"}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "BotGuard-LiqAudit/0.1"},
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            mids = json.loads(resp.read().decode("utf-8"))
            for k in ("ETH", "BTC", "ARB", "AERO"):
                if k in mids:
                    prices[k] = float(mids[k])
    except Exception:
        pass
    return prices


def decode_addr(hex32: str) -> str:
    return "0x" + hex32[-40:].lower()


def audit_chain(chain_name: str, cfg: dict, spot: dict[str, float]) -> dict:
    head_hex, active_rpc = rpc_call(cfg["rpcs"], "eth_blockNumber", [])
    head = int(head_hex, 16)
    rpcs = [active_rpc] + [u for u in cfg["rpcs"] if u != active_rpc]

    logs = []
    cur_to = head
    scanned_blocks = 0
    for _ in range(cfg["chunks"]):
        cur_from = max(0, cur_to - cfg["chunk_blocks"])
        try:
            chunk_logs, _ = rpc_call(
                rpcs,
                "eth_getLogs",
                [{
                    "address": cfg["pool"],
                    "fromBlock": hex(cur_from),
                    "toBlock": hex(cur_to),
                    "topics": [LIQ_TOPIC0],
                }],
            )
            logs.extend(chunk_logs)
            scanned_blocks += (cur_to - cur_from)
        except Exception:
            pass
        cur_to = cur_from - 1
        time.sleep(0.08)

    hours_scanned = round((scanned_blocks * cfg["block_time_s"]) / 3600.0, 2)
    liquidators: Counter = Counter()
    pairs: Counter = Counter()
    parsed = []

    for lg in logs:
        topics = lg.get("topics", [])
        data_hex = lg.get("data", "0x")[2:]
        if len(topics) < 4 or len(data_hex) < 256:
            continue
        col_addr = decode_addr(topics[1])
        debt_addr = decode_addr(topics[2])
        debt_raw = int(data_hex[0:64], 16)
        col_raw = int(data_hex[64:128], 16)
        liq_addr = "0x" + data_hex[128 + 24 : 192].lower()

        liquidators[liq_addr] += 1
        debt_info = cfg["tokens"].get(debt_addr)
        col_info = cfg["tokens"].get(col_addr)
        debt_sym = debt_info[0] if debt_info else debt_addr[:8]
        col_sym = col_info[0] if col_info else col_addr[:8]
        pairs[f"{col_sym}/{debt_sym}"] += 1

        debt_usd = None
        if debt_info:
            _, dec, px_key = debt_info
            debt_usd = (debt_raw / (10 ** dec)) * spot.get(px_key, 0.0)
        elif col_info:
            _, dec, px_key = col_info
            debt_usd = (col_raw / (10 ** dec)) * spot.get(px_key, 0.0) / 1.05

        parsed.append({
            "tx": lg["transactionHash"],
            "block": int(lg["blockNumber"], 16),
            "pair": f"{col_sym}/{debt_sym}",
            "liquidator": liq_addr,
            "debt_usd": round(debt_usd, 2) if debt_usd is not None else None,
        })

    # Sample up to 20 receipts to measure REAL L2 gas cost & block transactionIndex
    gas_usd_samples = []
    tx_idx_samples = []
    net_profit_samples = []  # Assuming 5% Aave bonus - 0.15% swap/flashloan - real gas
    slow_lane_profitable = 0
    small_ticket_profitable = 0

    for item in parsed[:20]:
        try:
            rcpt, _ = rpc_call(rpcs, "eth_getTransactionReceipt", [item["tx"]])
            gas_used = int(rcpt["gasUsed"], 16)
            eff_price = int(rcpt.get("effectiveGasPrice", "0x0"), 16)
            tx_idx = int(rcpt.get("transactionIndex", "0x0"), 16)
            gas_eth = (gas_used * eff_price) / 1e18
            gas_usd = gas_eth * spot["ETH"]
            gas_usd_samples.append(gas_usd)
            tx_idx_samples.append(tx_idx)

            if item["debt_usd"] is not None:
                # Conservative 5.0% liquidation bonus, 0.15% DEX slippage + 0.05% flashloan = 4.80% net gross
                est_net_usd = item["debt_usd"] * 0.048 - gas_usd
                net_profit_samples.append({
                    "pair": item["pair"],
                    "debt_usd": item["debt_usd"],
                    "tx_index": tx_idx,
                    "gas_usd": round(gas_usd, 4),
                    "est_net_usd": round(est_net_usd, 2),
                })
                if tx_idx >= 5 and est_net_usd > 0.50:
                    slow_lane_profitable += 1
                if 10.0 <= item["debt_usd"] <= 500.0 and est_net_usd > 0.50:
                    small_ticket_profitable += 1
            time.sleep(0.05)
        except Exception:
            continue

    total = len(parsed)
    top3_share = (
        round(100.0 * sum(c for _, c in liquidators.most_common(3)) / total, 1)
        if total > 0 else 0.0
    )
    sized = [p["debt_usd"] for p in parsed if p["debt_usd"] is not None]
    tiers = {
        "<$50": sum(1 for x in sized if x < 50),
        "$50-$500": sum(1 for x in sized if 50 <= x < 500),
        "$500-$5k": sum(1 for x in sized if 500 <= x < 5000),
        ">=$5k": sum(1 for x in sized if x >= 5000),
    }
    med_gas = round(sorted(gas_usd_samples)[len(gas_usd_samples) // 2], 4) if gas_usd_samples else None
    med_idx = sorted(tx_idx_samples)[len(tx_idx_samples) // 2] if tx_idx_samples else None

    return {
        "chain": chain_name,
        "rpc_used": active_rpc,
        "hours_scanned": hours_scanned,
        "total_liquidations": total,
        "events_per_day": round(total / max(0.01, hours_scanned / 24.0), 1),
        "unique_liquidators": len(liquidators),
        "top3_liquidator_share_pct": top3_share,
        "top_pairs": pairs.most_common(5),
        "size_tiers_usd": tiers,
        "receipt_sample_count": len(gas_usd_samples),
        "median_gas_usd": med_gas,
        "median_tx_index_in_block": med_idx,
        "slow_lane_txIdx_ge5_profitable": slow_lane_profitable,
        "small_ticket_10_to_500_profitable": small_ticket_profitable,
        "sample_events": net_profit_samples[:8],
    }


def main() -> None:
    spot = fetch_spot_prices()
    print(f"Live spot prices: {spot}")
    results = {}
    for name, cfg in CHAINS.items():
        print(f"Auditing Aave v3 on {name}...")
        try:
            results[name] = audit_chain(name, cfg, spot)
        except Exception as e:
            results[name] = {"error": str(e)}

    out = Path(r"D:\oss\botguard\logs\aave_l2_liquidation_audit_20261210.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"spot_usd": spot, "chains": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"spot_usd": spot, "chains": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
