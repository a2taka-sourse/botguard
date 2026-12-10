#!/usr/bin/env python3
"""
Phase 2 Upgrade: 180-Day Arbitrum Aave v3 Borrower Registry Seed + 30-Day Out-of-Sample Capture Audit
- Scans 180d Borrow events ([T-180d..T-30d] strict pre-window, [T-30d..T] holdout)
- Persists borrower registry to D:\oss\botguard\logs\arb_borrower_registry_180d.json
- Measures 30-day Out-of-Sample pre-liquidation capture rate across all real LiquidationCall events
- Exports top target-niche liquidation replay cases for Phase 3 fork/execution simulation
"""
import json
import os
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta

RPC_URL = "https://arb1.arbitrum.io/rpc"
POOL = "0x794a61358D6845594F94dc1DB02A252b5b4814aD"
WETH = "0x82aF49447D8a07e3bd95BD0d56f35241523fBab1"
TOPIC_BORROW = "0xb3d084820fb1a9decffb176436bd02558d15fac9b0ddfed8c465bc7359d7dce0"
TOPIC_LIQ = "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"
JST = timezone(timedelta(hours=9))


def rpc_call(method, params, timeout=25, retries=4):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                RPC_URL,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-Phase2-180d/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if "error" in data:
                last_err = RuntimeError(str(data["error"]))
                if attempt < retries - 1:
                    time.sleep(0.3 * (2 ** attempt))
                    continue
                raise last_err
            return data["result"]
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (400, 413):
                raise
            time.sleep(0.4 * (2 ** attempt))
        except Exception as e:
            last_err = e
            time.sleep(0.3 * (2 ** attempt))
    raise last_err


def eth_call(to_addr, data_hex):
    return rpc_call("eth_call", [{"to": to_addr, "data": data_hex}, "latest"])


def get_block_ts(bn):
    blk = rpc_call("eth_getBlockByNumber", [hex(bn), False])
    return int(blk["timestamp"], 16)


def find_block_by_ts(latest_bn, latest_ts, target_ts):
    est_diff = int((latest_ts - target_ts) * 4.0)
    lo = max(1, latest_bn - int(est_diff * 1.35))
    hi = latest_bn
    while get_block_ts(lo) > target_ts and lo > 1:
        hi = lo
        lo = max(1, lo - est_diff)
    for _ in range(15):
        if hi - lo <= 200:
            break
        mid = (lo + hi) // 2
        if get_block_ts(mid) < target_ts:
            lo = mid
        else:
            hi = mid
    return lo


def fetch_logs_adaptive(topic0, frm, to, depth=0):
    try:
        return rpc_call(
            "eth_getLogs",
            [{"address": POOL, "topics": [topic0], "fromBlock": hex(frm), "toBlock": hex(to)}],
            timeout=25,
            retries=3,
        )
    except Exception as e:
        if depth >= 6 or to - frm <= 2000:
            raise RuntimeError(f"getLogs failed [{frm}..{to}]: {e}")
        mid = (frm + to) // 2
        return fetch_logs_adaptive(topic0, frm, mid, depth + 1) + fetch_logs_adaptive(
            topic0, mid + 1, to, depth + 1
        )


def scan_logs_parallel(topic0, start_bn, end_bn, chunk=500_000, workers=8):
    chunks = []
    cur = start_bn
    while cur <= end_bn:
        nxt = min(end_bn, cur + chunk - 1)
        chunks.append((cur, nxt))
        cur = nxt + 1
    logs = []
    failed = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_logs_adaptive, topic0, a, b) for a, b in chunks]
        for f in as_completed(futs):
            try:
                res = f.result()
                if res:
                    logs.extend(res)
            except Exception:
                failed += 1
    return logs, failed, len(chunks)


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


def get_token_meta(oracle, addr):
    a = "0x" + addr[-40:].lower()
    pad = a[2:].rjust(64, "0")
    try:
        sym = decode_symbol(eth_call(a, "0x95d89b41"))
    except Exception:
        sym = a[:8]
    try:
        dec = int(eth_call(a, "0x313ce567"), 16)
    except Exception:
        dec = 18
    try:
        price = int(eth_call(oracle, "0xb3596f07" + pad), 16) / 1e8
    except Exception:
        price = 0.0
    try:
        cfg = int(eth_call(POOL, "0xc44b11f7" + pad), 16)
        bps = (cfg >> 32) & 0xFFFF
        bonus = (bps - 10000) / 10000.0 if bps > 10000 else 0.05
    except Exception:
        bonus = 0.05
    return {"address": a, "symbol": sym, "decimals": dec, "price_usd": price, "bonus_rate": bonus}


def main():
    t0 = time.time()
    latest_bn = int(rpc_call("eth_blockNumber", []), 16)
    latest_ts = get_block_ts(latest_bn)

    bn_180d = find_block_by_ts(latest_bn, latest_ts, latest_ts - 180 * 86400)
    bn_90d = find_block_by_ts(latest_bn, latest_ts, latest_ts - 90 * 86400)
    bn_30d = find_block_by_ts(latest_bn, latest_ts, latest_ts - 30 * 86400)

    print(f"Latest: {latest_bn} | 30d: {bn_30d} | 90d: {bn_90d} | 180d: {bn_180d}")

    # 1. Scan 180d Borrow logs
    t_b = time.time()
    borrow_logs, fail_b, n_chunks = scan_logs_parallel(TOPIC_BORROW, bn_180d, latest_bn, chunk=500_000, workers=8)
    first_borrow = {}
    last_borrow = {}
    borrow_pre_180_30 = set()
    borrow_pre_90_30 = set()
    for lg in borrow_logs:
        if len(lg["topics"]) < 3:
            continue
        u = "0x" + lg["topics"][2][-40:].lower()
        bn = int(lg["blockNumber"], 16)
        if u not in first_borrow or bn < first_borrow[u]:
            first_borrow[u] = bn
        if u not in last_borrow or bn > last_borrow[u]:
            last_borrow[u] = bn
        if bn < bn_30d:
            borrow_pre_180_30.add(u)
            if bn >= bn_90d:
                borrow_pre_90_30.add(u)

    print(
        f"180d Borrow scan: {len(borrow_logs)} logs, {len(first_borrow)} unique borrowers "
        f"(chunks={n_chunks}, fail={fail_b}, {time.time()-t_b:.1f}s)"
    )

    # 2. Scan 30d Holdout LiquidationCall events
    t_l = time.time()
    liq_logs, fail_l, _ = scan_logs_parallel(TOPIC_LIQ, bn_30d, latest_bn, chunk=500_000, workers=8)
    seen = set()
    liqs = []
    for lg in liq_logs:
        key = (lg["transactionHash"], lg["logIndex"])
        if key in seen:
            continue
        seen.add(key)
        d = lg["data"][2:]
        liqs.append({
            "tx_hash": lg["transactionHash"],
            "block": int(lg["blockNumber"], 16),
            "tx_index": int(lg["transactionIndex"], 16),
            "collateral_addr": "0x" + lg["topics"][1][-40:].lower(),
            "debt_addr": "0x" + lg["topics"][2][-40:].lower(),
            "user": "0x" + lg["topics"][3][-40:].lower(),
            "debt_raw": int(d[0:64], 16),
            "col_raw": int(d[64:128], 16),
            "liquidator": "0x" + d[128:192][-40:].lower(),
        })
    print(f"30d Holdout Liquidations: {len(liqs)} events (fail={fail_l}, {time.time()-t_l:.1f}s)")

    # 3. Compute Out-of-Sample Capture Rates
    liq_users = sorted({e["user"] for e in liqs})
    cap_strict_90 = sum(1 for u in liq_users if u in borrow_pre_90_30)
    cap_strict_180 = sum(1 for u in liq_users if u in borrow_pre_180_30)
    cap_chrono_users = sum(
        1 for u in liq_users
        if u in first_borrow and first_borrow[u] < min(e["block"] for e in liqs if e["user"] == u)
    )
    cap_chrono_events = sum(
        1 for e in liqs if e["user"] in first_borrow and first_borrow[e["user"]] < e["block"]
    )
    print(
        f"Capture Audit (30d holdout, {len(liq_users)} unique users / {len(liqs)} events):\n"
        f"  Strict pre-window [T-90d..T-30d] : {cap_strict_90}/{len(liq_users)} ({100*cap_strict_90/max(1,len(liq_users)):.1f}%)\n"
        f"  Strict pre-window [T-180d..T-30d]: {cap_strict_180}/{len(liq_users)} ({100*cap_strict_180/max(1,len(liq_users)):.1f}%)\n"
        f"  Chronological pre-borrow (users) : {cap_chrono_users}/{len(liq_users)} ({100*cap_chrono_users/max(1,len(liq_users)):.1f}%)\n"
        f"  Chronological pre-borrow (events): {cap_chrono_events}/{len(liqs)} ({100*cap_chrono_events/max(1,len(liqs)):.1f}%)"
    )

    # 4. Resolve Oracle + Token Meta & export 15 recent target-niche replay cases for Phase 3
    provider = "0x" + eth_call(POOL, "0x0542975c")[-40:]
    oracle = "0x" + eth_call(provider, "0xfca513a8")[-40:]
    eth_price = int(eth_call(oracle, "0xb3596f07" + WETH[2:].lower().rjust(64, "0")), 16) / 1e8

    assets = sorted({e["collateral_addr"] for e in liqs} | {e["debt_addr"] for e in liqs})
    meta = {a: get_token_meta(oracle, a) for a in assets}

    target_cols = {"WBTC", "WETH", "wstETH"}
    replay_candidates = []
    niche_captured = 0
    niche_total = 0
    for e in sorted(liqs, key=lambda x: x["block"], reverse=True):
        cm = meta[e["collateral_addr"]]
        dm = meta[e["debt_addr"]]
        debt_amt = e["debt_raw"] / (10 ** dm["decimals"])
        col_amt = e["col_raw"] / (10 ** cm["decimals"])
        debt_usd = debt_amt * dm["price_usd"]
        if e["tx_index"] >= 5 and 50.0 <= debt_usd <= 2000.0:
            niche_total += 1
            is_cap = e["user"] in first_borrow and first_borrow[e["user"]] < e["block"]
            if is_cap:
                niche_captured += 1
            if cm["symbol"] in target_cols and len(replay_candidates) < 20:
                replay_candidates.append({
                    **e,
                    "collateral_symbol": cm["symbol"],
                    "collateral_decimals": cm["decimals"],
                    "collateral_price_usd": cm["price_usd"],
                    "bonus_rate": cm["bonus_rate"],
                    "debt_symbol": dm["symbol"],
                    "debt_decimals": dm["decimals"],
                    "debt_price_usd": dm["price_usd"],
                    "debt_amount": debt_amt,
                    "col_amount": col_amt,
                    "debt_usd": round(debt_usd, 2),
                    "pre_captured_180d": is_cap,
                })

    print(
        f"Target Niche ($50-$2k & tx>=5) chronological capture: {niche_captured}/{niche_total} "
        f"({100*niche_captured/max(1,niche_total):.1f}%) | Exported {len(replay_candidates)} replay cases"
    )

    # Save persistent borrower registry
    os.makedirs(r"D:\oss\botguard\logs", exist_ok=True)
    reg_path = r"D:\oss\botguard\logs\arb_borrower_registry_180d.json"
    with open(reg_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "updated_jst": datetime.now(JST).isoformat(),
                "chain": "Arbitrum One",
                "seed_start_block": bn_180d,
                "last_synced_block": latest_bn,
                "total_borrowers": len(first_borrow),
                "borrowers_last_block": last_borrow,
            },
            f,
            ensure_ascii=False,
        )

    audit_path = r"D:\oss\botguard\logs\aave_arb_phase2_seed180d_audit_20261210.json"
    with open(audit_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "timestamp_jst": datetime.now(JST).isoformat(),
                "elapsed_sec": round(time.time() - t0, 1),
                "eth_price_usd": round(eth_price, 2),
                "blocks": {"180d": bn_180d, "90d": bn_90d, "30d": bn_30d, "latest": latest_bn},
                "borrower_registry_count": len(first_borrow),
                "holdout_30d_events": len(liqs),
                "holdout_30d_unique_users": len(liq_users),
                "strict_pre_90d_coverage_pct": round(100 * cap_strict_90 / max(1, len(liq_users)), 2),
                "strict_pre_180d_coverage_pct": round(100 * cap_strict_180 / max(1, len(liq_users)), 2),
                "chrono_user_coverage_pct": round(100 * cap_chrono_users / max(1, len(liq_users)), 2),
                "chrono_event_coverage_pct": round(100 * cap_chrono_events / max(1, len(liqs)), 2),
                "niche_chrono_coverage_pct": round(100 * niche_captured / max(1, niche_total), 2),
                "niche_captured": niche_captured,
                "niche_total": niche_total,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    replay_path = r"D:\oss\botguard\logs\arb_phase3_replay_targets.json"
    with open(replay_path, "w", encoding="utf-8") as f:
        json.dump({"eth_price_usd": eth_price, "targets": replay_candidates}, f, indent=2, ensure_ascii=False)

    print(f"Saved registry ({len(first_borrow)} users), audit, and {len(replay_candidates)} Phase 3 replay targets.")


if __name__ == "__main__":
    main()
