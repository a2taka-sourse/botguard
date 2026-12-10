#!/usr/bin/env python3
"""
Phase 2: Arbitrum Aave v3 Read-Only Health Factor Monitor & Pre-Liquidation Capture Audit
- Builds active borrower registry from Borrow events (strictly prior to holdout liquidation window)
- Measures Out-of-Sample pre-liquidation capture rate on real Arbitrum liquidations
- Tests pre-block archive HF lookup (10s / 60s before actual liquidation)
- Runs Multicall3 batched getUserAccountData to build live 1.00 < HF < 1.08 watchlist & 2-pass latency check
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
MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"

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
                headers={"Content-Type": "application/json", "User-Agent": "BotGuard-Phase2/1.0"},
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
    for _ in range(14):
        if hi - lo <= 100:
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
        if depth >= 6 or to - frm <= 1000:
            raise RuntimeError(f"getLogs failed [{frm}..{to}]: {e}")
        mid = (frm + to) // 2
        return fetch_logs_adaptive(topic0, frm, mid, depth + 1) + fetch_logs_adaptive(
            topic0, mid + 1, to, depth + 1
        )


def scan_logs_parallel(topic0, start_bn, end_bn, chunk=250_000, workers=6):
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
    return logs, failed


def encode_multicall_user_data(users):
    # aggregate3((address,bool,bytes)[]) selector = 0x82ad56cb
    n = len(users)
    pool_word = POOL[2:].lower().rjust(64, "0")
    allow_word = "1".rjust(64, "0")
    cd_off_word = hex(96)[2:].rjust(64, "0")
    cd_len_word = hex(36)[2:].rjust(64, "0")

    parts = [
        "0x82ad56cb",
        hex(32)[2:].rjust(64, "0"),
        hex(n)[2:].rjust(64, "0"),
    ]
    for i in range(n):
        off = n * 32 + i * 192
        parts.append(hex(off)[2:].rjust(64, "0"))
    for u in users:
        u_clean = u[2:].lower().rjust(64, "0")
        calldata = ("bf92857c" + u_clean).ljust(128, "0")  # 36 bytes padded to 64 bytes
        parts.extend([pool_word, allow_word, cd_off_word, cd_len_word, calldata])
    return "".join(parts)


def decode_multicall_user_data(hex_res, users):
    raw = bytes.fromhex(hex_res[2:])
    arr_off = int.from_bytes(raw[0:32], "big")
    n = int.from_bytes(raw[arr_off : arr_off + 32], "big")
    base_offs = arr_off + 32
    out = []
    for i in range(min(n, len(users))):
        elem_rel = int.from_bytes(raw[base_offs + i * 32 : base_offs + (i + 1) * 32], "big")
        elem_pos = base_offs + elem_rel
        success = int.from_bytes(raw[elem_pos : elem_pos + 32], "big") != 0
        bytes_rel = int.from_bytes(raw[elem_pos + 32 : elem_pos + 64], "big")
        bytes_pos = elem_pos + bytes_rel
        blen = int.from_bytes(raw[bytes_pos : bytes_pos + 32], "big")
        ret = raw[bytes_pos + 32 : bytes_pos + 32 + blen]
        if success and len(ret) >= 192:
            col_usd = int.from_bytes(ret[0:32], "big") / 1e8
            debt_usd = int.from_bytes(ret[32:64], "big") / 1e8
            avail_usd = int.from_bytes(ret[64:96], "big") / 1e8
            lt = int.from_bytes(ret[96:128], "big") / 10000.0
            hf_raw = int.from_bytes(ret[160:192], "big")
            hf = float("inf") if hf_raw > 10**30 else hf_raw / 1e18
            out.append({
                "user": users[i],
                "collateral_usd": round(col_usd, 2),
                "debt_usd": round(debt_usd, 2),
                "avail_borrows_usd": round(avail_usd, 2),
                "liq_threshold": lt,
                "hf": round(hf, 6) if hf != float("inf") else None,
            })
    return out


def batch_get_user_data(users, block_tag="latest", batch_size=150, workers=6):
    batches = [users[i : i + batch_size] for i in range(0, len(users), batch_size)]

    def run_batch(b):
        data = encode_multicall_user_data(b)
        res = rpc_call("eth_call", [{"to": MULTICALL3, "data": data}, block_tag], timeout=25, retries=3)
        return decode_multicall_user_data(res, b)

    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(run_batch, batches):
            results.extend(res)
    return results


def main():
    t0 = time.time()
    latest_bn = int(rpc_call("eth_blockNumber", []), 16)
    latest_ts = get_block_ts(latest_bn)

    # Strict chronological split:
    # Registry Discovery Window: [T-14d .. T-3d] (11 days)
    # Out-of-Sample Liquidation Holdout Window: [T-3d .. T] (3 days)
    bn_14d = find_block_by_ts(latest_bn, latest_ts, latest_ts - 14 * 86400)
    bn_3d = find_block_by_ts(latest_bn, latest_ts, latest_ts - 3 * 86400)

    print(f"Latest block: {latest_bn} ({datetime.fromtimestamp(latest_ts, JST).strftime('%Y-%m-%d %H:%M JST')})")
    print(f"Discovery window [T-14d..T-3d]: {bn_14d} .. {bn_3d}")
    print(f"Holdout window   [T-3d..T]    : {bn_3d} .. {latest_bn}")

    # 1. Collect Borrowers in Discovery Window [T-14d .. T-3d]
    t_b0 = time.time()
    borrow_pre, fail_bp = scan_logs_parallel(TOPIC_BORROW, bn_14d, bn_3d - 1, chunk=200_000, workers=6)
    borrow_recent, fail_br = scan_logs_parallel(TOPIC_BORROW, bn_3d, latest_bn, chunk=200_000, workers=6)

    pre_borrowers = set()
    for lg in borrow_pre:
        if len(lg["topics"]) >= 3:
            pre_borrowers.add("0x" + lg["topics"][2][-40:].lower())

    recent_borrowers = set()
    for lg in borrow_recent:
        if len(lg["topics"]) >= 3:
            recent_borrowers.add("0x" + lg["topics"][2][-40:].lower())

    all_borrowers = sorted(pre_borrowers | recent_borrowers)
    print(
        f"Borrow logs: pre={len(borrow_pre)} ({len(pre_borrowers)} users, fail={fail_bp}), "
        f"recent={len(borrow_recent)} ({len(recent_borrowers)} users, fail={fail_br}), "
        f"union={len(all_borrowers)} users in {time.time()-t_b0:.1f}s"
    )

    # 2. Collect Real LiquidationCall events in Holdout Window [T-3d .. T]
    liq_logs, fail_lq = scan_logs_parallel(TOPIC_LIQ, bn_3d, latest_bn, chunk=250_000, workers=6)
    liq_events = []
    seen_tx = set()
    for lg in liq_logs:
        key = (lg["transactionHash"], lg["logIndex"])
        if key in seen_tx:
            continue
        seen_tx.add(key)
        user = "0x" + lg["topics"][3][-40:].lower()
        bn = int(lg["blockNumber"], 16)
        tx_idx = int(lg["transactionIndex"], 16)
        liq_events.append({"user": user, "block": bn, "tx_index": tx_idx, "tx_hash": lg["transactionHash"]})

    liq_users_all = sorted({e["user"] for e in liq_events})
    # Also check if liquidated user borrowed strictly BEFORE their own liquidation block (even within T-3d..T)
    first_borrow_block = {}
    for lg in borrow_pre + borrow_recent:
        if len(lg["topics"]) >= 3:
            u = "0x" + lg["topics"][2][-40:].lower()
            bn = int(lg["blockNumber"], 16)
            if u not in first_borrow_block or bn < first_borrow_block[u]:
                first_borrow_block[u] = bn

    captured_strict_pre = [u for u in liq_users_all if u in pre_borrowers]
    captured_before_liq = [
        e for e in liq_events if e["user"] in first_borrow_block and first_borrow_block[e["user"]] < e["block"]
    ]
    cov_strict = 100.0 * len(captured_strict_pre) / len(liq_users_all) if liq_users_all else 0.0
    cov_event = 100.0 * len(captured_before_liq) / len(liq_events) if liq_events else 0.0
    print(
        f"Holdout Liquidations [T-3d..T]: {len(liq_events)} events ({len(liq_users_all)} unique users) | "
        f"Pre-window coverage: {len(captured_strict_pre)}/{len(liq_users_all)} ({cov_strict:.1f}%) | "
        f"Event-level pre-borrow coverage: {len(captured_before_liq)}/{len(liq_events)} ({cov_event:.1f}%)"
    )

    # 3. Test Archive Historical Pre-Block HF Check (10s = 40 blocks before liquidation)
    archive_supported = False
    pre_hf_samples = []
    test_events = liq_events[:25]
    if test_events:
        try:
            probe_bn = hex(max(1, test_events[0]["block"] - 40))
            _ = batch_get_user_data([test_events[0]["user"]], block_tag=probe_bn, batch_size=1, workers=1)
            archive_supported = True
        except Exception as e:
            archive_supported = False
            print(f"Historical pre-block eth_call not supported on public RPC: {str(e)[:120]}")

    if archive_supported:
        for ev in test_events:
            try:
                pre_bn = hex(max(1, ev["block"] - 40))
                res = batch_get_user_data([ev["user"]], block_tag=pre_bn, batch_size=1, workers=1)
                if res:
                    pre_hf_samples.append({
                        "user": ev["user"],
                        "liq_block": ev["block"],
                        "pre_40blk_hf": res[0]["hf"],
                        "pre_40blk_debt_usd": res[0]["debt_usd"],
                    })
            except Exception:
                pass
        below_105 = sum(1 for x in pre_hf_samples if x["pre_40blk_hf"] is not None and x["pre_40blk_hf"] < 1.05)
        print(
            f"Archive Pre-Block HF (-40 blocks / ~10s before liq): {below_105}/{len(pre_hf_samples)} had HF < 1.05"
        )

    # 4. Live Multicall3 Snapshot across all discovered borrowers
    t_m0 = time.time()
    live_rows = batch_get_user_data(all_borrowers, block_tag="latest", batch_size=150, workers=6)
    mc_sec = round(time.time() - t_m0, 2)

    active_debtors = [r for r in live_rows if r["debt_usd"] >= 50.0 and r["hf"] is not None]
    liq_now = sorted([r for r in active_debtors if r["hf"] < 1.00], key=lambda x: x["hf"])
    red_zone = sorted([r for r in active_debtors if 1.00 <= r["hf"] < 1.05], key=lambda x: x["hf"])
    yellow_zone = sorted([r for r in active_debtors if 1.05 <= r["hf"] < 1.08], key=lambda x: x["hf"])
    watchlist = red_zone + yellow_zone

    print(
        f"Live Multicall3 Snapshot: {len(all_borrowers)} users in {mc_sec}s ({mc_sec/max(1,len(all_borrowers))*1000:.2f} ms/user) | "
        f"Active (>=$50 debt): {len(active_debtors)} | HF<1.00: {len(liq_now)} | "
        f"1.00<=HF<1.05: {len(red_zone)} | 1.05<=HF<1.08: {len(yellow_zone)}"
    )

    # 5. Live 2-Pass Watchlist Re-Poll Latency & Drift Check
    watch_users = [r["user"] for r in (liq_now + watchlist)[:150]]
    repoll_ms = None
    drift_examples = []
    if watch_users:
        time.sleep(5)
        t_p0 = time.time()
        pass2 = batch_get_user_data(watch_users, block_tag="latest", batch_size=150, workers=2)
        repoll_ms = round((time.time() - t_p0) * 1000, 1)
        p1_map = {r["user"]: r["hf"] for r in (liq_now + watchlist)}
        for r in pass2:
            old_hf = p1_map.get(r["user"])
            if old_hf is not None and r["hf"] is not None:
                diff = round(r["hf"] - old_hf, 6)
                if abs(diff) > 0:
                    drift_examples.append({"user": r["user"], "hf_p1": old_hf, "hf_p2": r["hf"], "delta": diff, "debt_usd": r["debt_usd"]})
        print(f"Live Watchlist Re-Poll ({len(watch_users)} users): {repoll_ms} ms | HF changed: {len(drift_examples)} users")

    # Summary print of top 12 watchlist positions
    print("\nTop Closest-to-Liquidation Live Positions (debt >= $50):")
    for r in (liq_now + watchlist)[:12]:
        tag = "TARGET($50-$2k)" if 50.0 <= r["debt_usd"] <= 2000.0 else "WHALE(>$2k)"
        print(
            f"  {r['user']} | HF={r['hf']:.4f} | debt=${r['debt_usd']:10,.2f} | col=${r['collateral_usd']:10,.2f} | {tag}"
        )

    report = {
        "timestamp_jst": datetime.now(JST).isoformat(),
        "chain": "Arbitrum One",
        "pool": POOL,
        "latest_block": latest_bn,
        "discovery_blocks": [bn_14d, bn_3d - 1],
        "holdout_blocks": [bn_3d, latest_bn],
        "elapsed_sec": round(time.time() - t0, 1),
        "borrower_registry": {
            "pre_window_users": len(pre_borrowers),
            "recent_window_users": len(recent_borrowers),
            "union_users": len(all_borrowers),
        },
        "holdout_capture_audit": {
            "holdout_liq_events": len(liq_events),
            "holdout_liq_unique_users": len(liq_users_all),
            "strict_pre_window_captured_users": len(captured_strict_pre),
            "strict_pre_window_coverage_pct": round(cov_strict, 2),
            "event_pre_borrow_captured": len(captured_before_liq),
            "event_pre_borrow_coverage_pct": round(cov_event, 2),
            "archive_pre_block_supported": archive_supported,
            "archive_pre_hf_samples": pre_hf_samples[:15],
        },
        "live_multicall_snapshot": {
            "users_scanned": len(all_borrowers),
            "scan_sec": mc_sec,
            "active_debtors_ge_50": len(active_debtors),
            "hf_lt_1_00_count": len(liq_now),
            "hf_1_00_to_1_05_count": len(red_zone),
            "hf_1_05_to_1_08_count": len(yellow_zone),
            "watchlist_target_50_2000_count": sum(1 for r in (liq_now + watchlist) if 50.0 <= r["debt_usd"] <= 2000.0),
            "repoll_users": len(watch_users),
            "repoll_ms": repoll_ms,
            "repoll_hf_drifted_count": len(drift_examples),
            "top_watchlist": (liq_now + watchlist)[:25],
        },
    }

    out_path = r"D:\oss\botguard\logs\aave_arb_phase2_hf_monitor_20261210.json"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"\nSaved Phase 2 report to {out_path}")


if __name__ == "__main__":
    main()
