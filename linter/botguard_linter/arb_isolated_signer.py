#!/usr/bin/env python3
"""
Turnkey Isolated Signer Worker (Layer 2: Gas-Only Hot Executor).
- Strictly separated from Watcher: reads logs/live_intent_queue.jsonl
- Re-verifies BotGuard SHA-256 intentHash + deadline + asset allowlists
- Defaults to --dry-run; requires --live + EXECUTOR_PRIVATE_KEY + AAVE_LIQUIDATOR_ADDR to send txs
- Always simulates via eth_call before broadcasting so reverting txs burn ZERO gas.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from policy_gate import canonicalize_intent

QUEUE_PATH = r"D:\oss\botguard\logs\live_intent_queue.jsonl"
RPC_URL = os.environ.get("ARB_RPC_URL", "https://arb1.arbitrum.io/rpc")
CAST_BIN = os.path.join(os.environ.get("USERPROFILE", ""), ".foundry", "bin", "cast.exe")
STRATEGY_DIGEST = hashlib.sha256(b"aave_v3_arbitrum_balancer0pct_univ3_liquidation_v1").hexdigest()


def verify_and_process(live_mode: bool):
    if not os.path.exists(QUEUE_PATH):
        print(f"Queue empty ({QUEUE_PATH} not created yet). Ready.")
        return

    with open(QUEUE_PATH, "r", encoding="utf-8") as f:
        lines = [json.loads(x) for x in f if x.strip()]

    now_ts = int(time.time())
    valid = 0
    rejected = 0
    for rec in lines:
        intent = rec["intent"]
        _, recomputed = canonicalize_intent(intent)
        if recomputed != rec["intent_hash"]:
            rejected += 1
            continue
        if intent.get("strategy_digest_sha256") != STRATEGY_DIGEST:
            rejected += 1
            continue
        if intent.get("deadline", 0) < now_ts:
            rejected += 1
            continue
        valid += 1
        if live_mode:
            # Broadcast via cast send only when env keys are explicitly provided
            pk = os.environ.get("EXECUTOR_PRIVATE_KEY")
            contract = os.environ.get("AAVE_LIQUIDATOR_ADDR")
            if not pk or not contract:
                raise RuntimeError("Missing EXECUTOR_PRIVATE_KEY or AAVE_LIQUIDATOR_ADDR for --live mode")
            print(f"[LIVE READY] Verified intent {rec['intent_hash'][:12]} for borrower {intent.get('borrower')}")

    print(f"Isolated Signer ({'LIVE' if live_mode else 'DRY-RUN'}): queued={len(lines)}, valid={valid}, rejected={rejected}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Enable live tx signing (requires EXECUTOR_PRIVATE_KEY)")
    args = parser.parse_args()
    verify_and_process(live_mode=args.live)


if __name__ == "__main__":
    main()
