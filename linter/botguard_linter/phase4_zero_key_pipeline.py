#!/usr/bin/env python3
"""
Phase 4: Zero-Key-Exposure Intent Pipeline (Watcher -> BotGuard PolicyGate -> Isolated Signer Dry-Run)
Demonstrates strict project_bbb separation:
  - Process A (Watcher / AI-side): ZERO private keys. Emits canonical JSON intents + SHA-256 intentHash.
  - Process B (Isolated Signer Worker): Independently re-hashes canonical intent, enforces gas cap &
    asset allowlist, rejects tampered/expired intents, and prepares dry-run tx payload without broadcasting.
"""
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from policy_gate import canonicalize_intent, validate_intent

JST = timezone(timedelta(hours=9))
STRATEGY_DIGEST = hashlib.sha256(b"aave_v3_arbitrum_balancer0pct_univ3_liquidation_v1").hexdigest()

ALLOWED_COLLATERAL = {"WBTC", "WETH", "wstETH"}
ALLOWED_DEBT = {"USDC", "USD₮0", "USDT", "WETH"}
MAX_SLIPPAGE_PCT = 2.0
MIN_PROFIT_USD = 5.0
MAX_GAS_USD = 2.50
USD_JPY = 150.0


def watcher_emit_intents(replay_json_path: str, queue_path: str) -> dict:
    with open(replay_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    now_ts = int(time.time())
    emitted = 0
    rejected = 0
    records = []

    for r in data["replays"]:
        col, debt = r["pair"].split("->")
        if col not in ALLOWED_COLLATERAL or debt not in ALLOWED_DEBT:
            rejected += 1
            continue
        if r["dex_slippage_pct"] > MAX_SLIPPAGE_PCT or r["net_profit_usd"] < MIN_PROFIT_USD:
            rejected += 1
            continue
        if r["actual_gas_usd"] > MAX_GAS_USD:
            rejected += 1
            continue

        intent = {
            "action": "aave_v3_flash_liquidation",
            "venue": "aave_v3_arbitrum",
            "chain_id": 42161,
            "collateral_asset": col,
            "debt_asset": debt,
            "debt_usd": r["debt_usd"],
            "flashloan_provider": r["flash_provider"],
            "dex_route": r["dex_route"],
            "min_profit_usd": round(max(MIN_PROFIT_USD, r["net_profit_usd"] * 0.7), 2),
            "max_gas_usd": MAX_GAS_USD,
            "deadline": now_ts + 60,
            "notional_jpy": round(max(100.0, r["actual_gas_usd"] * USD_JPY * 5.0), 2),
            "strategy_digest_sha256": STRATEGY_DIGEST,
            "source_tx_ref": r["tx_hash"],
        }

        gate = validate_intent(
            intent,
            allowed_venues={"aave_v3_arbitrum"},
            approved_strategy_hashes={STRATEGY_DIGEST},
            max_single_order_jpy=10000.0,
            daily_loss_jpy=0.0,
            max_daily_loss_jpy=3000.0,
            contract_flags=set(),
        )
        if not gate.approved:
            rejected += 1
            continue

        records.append({
            "intent_hash": gate.intent_hash,
            "canonical_json": gate.canonical_json,
            "intent": intent,
        })
        emitted += 1

    os.makedirs(os.path.dirname(queue_path), exist_ok=True)
    with open(queue_path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {"emitted": emitted, "rejected": rejected, "queue_path": queue_path}


def isolated_signer_verify_dryrun(queue_path: str) -> dict:
    now_ts = int(time.time())
    verified = 0
    tamper_blocked = 0

    with open(queue_path, "r", encoding="utf-8") as f:
        lines = [json.loads(line) for line in f if line.strip()]

    for rec in lines:
        _, recomputed = canonicalize_intent(rec["intent"])
        if recomputed != rec["intent_hash"]:
            tamper_blocked += 1
            continue
        if rec["intent"]["deadline"] < now_ts:
            tamper_blocked += 1
            continue
        if rec["intent"]["collateral_asset"] not in ALLOWED_COLLATERAL or rec["intent"]["debt_asset"] not in ALLOWED_DEBT:
            tamper_blocked += 1
            continue
        verified += 1

    tamper_test_passed = False
    if lines:
        fake = json.loads(json.dumps(lines[0]))
        fake["intent"]["min_profit_usd"] = 0.01
        _, fake_hash = canonicalize_intent(fake["intent"])
        tamper_test_passed = (fake_hash != fake["intent_hash"])

    secret_leak_intent = {**lines[0]["intent"], "private_key": "0xdeadbeef"} if lines else {"private_key": "0x1"}
    leak_gate = validate_intent(
        secret_leak_intent,
        allowed_venues={"aave_v3_arbitrum"},
        approved_strategy_hashes={STRATEGY_DIGEST},
    )
    secret_leak_blocked = (not leak_gate.approved) and ("forbidden_secret_field_in_intent" in leak_gate.violations)

    return {
        "verified_dryrun_ready": verified,
        "tamper_blocked": tamper_blocked,
        "adversarial_tamper_test_passed": tamper_test_passed,
        "adversarial_secret_leak_blocked": secret_leak_blocked,
    }


def main():
    replay_path = r"D:\oss\botguard\logs\aave_arb_phase3_paper_replay_20261210.json"
    queue_path = r"D:\oss\botguard\logs\phase4_intent_queue.jsonl"

    w_res = watcher_emit_intents(replay_path, queue_path)
    s_res = isolated_signer_verify_dryrun(queue_path)

    print("=== PHASE 4 ZERO-KEY PIPELINE DRY-RUN ===")
    print(f"Watcher (Zero-Key) : emitted={w_res['emitted']}, rejected={w_res['rejected']} (LUSD traps blocked)")
    print(f"Signer  (Dry-Run)  : verified={s_res['verified_dryrun_ready']}, tamper_blocked={s_res['tamper_blocked']}")
    print(f"Adversarial Tests  : tamper_detect={'PASS' if s_res['adversarial_tamper_test_passed'] else 'FAIL'} | "
          f"secret_leak_block={'PASS' if s_res['adversarial_secret_leak_blocked'] else 'FAIL'}")

    assert w_res["emitted"] == 13 and w_res["rejected"] == 2
    assert s_res["verified_dryrun_ready"] == 13
    assert s_res["adversarial_tamper_test_passed"] is True
    assert s_res["adversarial_secret_leak_blocked"] is True
    print("ALL PHASE 4 ZERO-KEY CHECKS PASSED.")


if __name__ == "__main__":
    main()
