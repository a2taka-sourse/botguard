"""Zero-Key-Exposure Intent Gate & Property-Based Compliance Filter (BotGuard Module #4).

Implements:
- project_bbb defense: AI agents never touch private keys or exchange secrets;
  they emit deterministic canonical JSON intents with SHA-256 intentHash.
- xhibiking defense: Property-based legal/compliance filter (not just address lists)
  blocking gambling, overseas binary prediction market clones, mixers, and admin-rug risks.
- awesome-claude-trading guardrails.md hardening:
  * Hard kill-switch file check (D:\\oss\\botguard\\logs\\KILL_SWITCH)
  * Value-level secret/API-key leak scanner (api-key-leak-guard)
  * Stale intent deadline expiry check
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

DEFAULT_KILL_SWITCH_PATH = r"D:\oss\botguard\logs\KILL_SWITCH"

PROHIBITED_PROPERTY_PATTERNS = [
    (r"\b(polymarket|kalshi|augur|azuro|omen|betting|casino|dice|roulette|gambl\w*)\b", "prohibited_gambling_or_prediction_market"),
    (r"\b(binary\s*outcome|yes/no\s*market|event\s*wager|sportsbook)\b", "prohibited_binary_wager_clone"),
    (r"\b(tornado|mixer|tumbler|sanction\w*|ofac)\b", "prohibited_mixer_or_sanctioned"),
]

SECRET_VALUE_PATTERNS = [
    (r"g\.alchemy\.com/v2/[A-Za-z0-9_\-]{12,}", "secret_alchemy_url_leak"),
    (r"\b(sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b", "secret_api_token_leak"),
    (r"\b0x[0-9a-fA-F]{64}\b", "secret_possible_private_key_hex"),
]

HEX64_ALLOWED_FIELDS = {"strategy_digest_sha256", "intent_hash", "market_id", "tx_hash", "swap_path"}

HIGH_RISK_CONTRACT_FLAGS = {
    "unrestricted_mint",
    "arbitrary_pause_without_timelock",
    "unverified_proxy_admin",
    "honeypot_transfer_lock",
}


@dataclass(frozen=True)
class IntentValidation:
    approved: bool
    intent_hash: str
    canonical_json: str
    violations: list[str]


def canonicalize_intent(intent: dict[str, Any]) -> tuple[str, str]:
    """Deterministic compact JSON (RFC 8785-style sorted keys) + SHA-256 intentHash."""
    canonical = json.dumps(intent, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return canonical, digest


def validate_intent(
    intent: dict[str, Any],
    *,
    allowed_venues: set[str],
    approved_strategy_hashes: set[str],
    max_single_order_jpy: float = 10000.0,
    daily_loss_jpy: float = 0.0,
    max_daily_loss_jpy: float = 3000.0,
    contract_flags: set[str] | None = None,
    kill_switch_path: str = DEFAULT_KILL_SWITCH_PATH,
) -> IntentValidation:
    """Validate an AI-emitted execution intent before any key-holding worker can act."""
    canonical, digest = canonicalize_intent(intent)
    violations: list[str] = []

    # 0. Emergency hard kill-switch file check
    if kill_switch_path and os.path.exists(kill_switch_path):
        violations.append(f"kill_switch_active:{kill_switch_path}")

    # 1. Secret hygiene: reject if AI tried to embed key/secret fields or secret-like values
    forbidden_keys = {"api_key", "api_secret", "private_key", "mnemonic", "seed_phrase"}
    if any(k.lower() in forbidden_keys for k in intent.keys()):
        violations.append("forbidden_secret_field_in_intent")
    for k, v in intent.items():
        val_str = str(v)
        for pat, label in SECRET_VALUE_PATTERNS:
            if label == "secret_possible_private_key_hex" and k.lower() in HEX64_ALLOWED_FIELDS:
                continue
            if re.search(pat, val_str):
                violations.append(f"{label}:{k}")

    # 2. Stale deadline / expiry guard
    if "deadline" in intent:
        try:
            dl = float(intent["deadline"])
            now_ts = time.time()
            if dl <= now_ts:
                violations.append(f"stale_intent_deadline_expired({int(dl)}<={int(now_ts)})")
            elif dl > now_ts + 3600:
                violations.append(f"excessive_intent_deadline_ttl({int(dl - now_ts)}s>3600s)")
        except (TypeError, ValueError):
            violations.append("invalid_intent_deadline")

    # 3. Daily circuit breaker
    if daily_loss_jpy <= -abs(max_daily_loss_jpy):
        violations.append(f"daily_loss_circuit_breaker_tripped({daily_loss_jpy}<=-{abs(max_daily_loss_jpy)})")

    # 4. Venue allowlist & order cap
    venue = str(intent.get("venue", "")).lower()
    if venue not in {v.lower() for v in allowed_venues}:
        violations.append(f"unapproved_venue:{venue}")

    notional = float(intent.get("notional_jpy", 0.0))
    if notional <= 0 or notional > max_single_order_jpy:
        violations.append(f"notional_out_of_bounds({notional},max={max_single_order_jpy})")

    # 5. Pre-registered BotGuard strategy hash
    strat_hash = str(intent.get("strategy_digest_sha256", ""))
    if strat_hash not in approved_strategy_hashes:
        violations.append("strategy_not_approved_in_botguard_registry")

    # 6. Property-based legal/compliance filter (catches renamed clones)
    blob = " ".join(str(v) for v in intent.values()).lower()
    for pat, label in PROHIBITED_PROPERTY_PATTERNS:
        if re.search(pat, blob, re.I):
            violations.append(label)

    # 7. Contract permission risk flags
    if contract_flags:
        bad = sorted(contract_flags & HIGH_RISK_CONTRACT_FLAGS)
        for b in bad:
            violations.append(f"contract_risk:{b}")

    return IntentValidation(
        approved=(len(violations) == 0),
        intent_hash=digest,
        canonical_json=canonical,
        violations=violations,
    )
