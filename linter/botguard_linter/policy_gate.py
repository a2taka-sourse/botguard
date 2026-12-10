"""Zero-Key-Exposure Intent Gate & Property-Based Compliance Filter (BotGuard Module #4).

Implements:
- project_bbb defense: AI agents never touch private keys or exchange secrets;
  they emit deterministic canonical JSON intents with SHA-256 intentHash.
- xhibiking defense: Property-based legal/compliance filter (not just address lists)
  blocking gambling, overseas binary prediction market clones, mixers, and admin-rug risks.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

PROHIBITED_PROPERTY_PATTERNS = [
    (r"\b(polymarket|kalshi|augur|azuro|omen|betting|casino|dice|roulette|gambl\w*)\b", "prohibited_gambling_or_prediction_market"),
    (r"\b(binary\s*outcome|yes/no\s*market|event\s*wager|sportsbook)\b", "prohibited_binary_wager_clone"),
    (r"\b(tornado|mixer|tumbler|sanction\w*|ofac)\b", "prohibited_mixer_or_sanctioned"),
]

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
) -> IntentValidation:
    """Validate an AI-emitted execution intent before any key-holding worker can act."""
    canonical, digest = canonicalize_intent(intent)
    violations: list[str] = []

    # 1. Secret hygiene: reject if AI tried to embed key/secret fields
    forbidden_keys = {"api_key", "api_secret", "private_key", "mnemonic", "seed_phrase"}
    if any(k.lower() in forbidden_keys for k in intent.keys()):
        violations.append("forbidden_secret_field_in_intent")

    # 2. Daily circuit breaker
    if daily_loss_jpy <= -abs(max_daily_loss_jpy):
        violations.append(f"daily_loss_circuit_breaker_tripped({daily_loss_jpy}<=-{abs(max_daily_loss_jpy)})")

    # 3. Venue allowlist & order cap
    venue = str(intent.get("venue", "")).lower()
    if venue not in {v.lower() for v in allowed_venues}:
        violations.append(f"unapproved_venue:{venue}")

    notional = float(intent.get("notional_jpy", 0.0))
    if notional <= 0 or notional > max_single_order_jpy:
        violations.append(f"notional_out_of_bounds({notional},max={max_single_order_jpy})")

    # 4. Pre-registered BotGuard strategy hash
    strat_hash = str(intent.get("strategy_digest_sha256", ""))
    if strat_hash not in approved_strategy_hashes:
        violations.append("strategy_not_approved_in_botguard_registry")

    # 5. Property-based legal/compliance filter (catches renamed clones)
    blob = " ".join(str(v) for v in intent.values()).lower()
    for pat, label in PROHIBITED_PROPERTY_PATTERNS:
        if re.search(pat, blob, re.I):
            violations.append(label)

    # 6. Contract permission risk flags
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
