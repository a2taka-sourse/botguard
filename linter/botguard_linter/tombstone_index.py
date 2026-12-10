"""TurboQuant-style 4-bit Tombstone Index & KL-UOT Context Pruner Bridge.

Solves two real-world botter bottlenecks:
1. Gno.land on-chain storage is costly -> store only SHA-256 digests on-chain,
   and keep full strategy fingerprints compressed 7x+ off-chain via 4-bit quantization.
2. Autonomous LLM bot discovery loops (xhibiking-style 14,000-page wikis) suffer
   from bloated memory and re-mining dead edges -> block near-duplicate dead strategies
   and prune retrieved Tombstone context via analogy-bench's KL-UOT pruner when enabled.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _try_import_kl_uot():
    bench_root = Path(r"D:\oss\analogy-bench")
    if bench_root.exists() and str(bench_root) not in sys.path:
        sys.path.insert(0, str(bench_root))
    try:
        from analogy_bench.pruner import prune_rag_context  # type: ignore

        return prune_rag_context
    except Exception:
        return None


def text_to_hashed_vector(text: str, dim: int = 128) -> list[float]:
    """Deterministic feature hashing embedding (character n-grams + tokens)."""
    vec = [0.0] * dim
    tokens = re.findall(r"[a-z0-9_]+", text.lower())
    features = list(tokens)
    for tok in tokens:
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append(tok[i : i + 3])
    for feat in features:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % dim
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def quantize_4bit(vec: list[float]) -> bytes:
    """Pack float vector into 4-bit asymmetric quantized bytes (2 dims/byte + 8-byte header)."""
    vmin = min(vec)
    vmax = max(vec)
    scale = (vmax - vmin) / 15.0 if vmax > vmin else 1.0
    qs = [max(0, min(15, int(round((x - vmin) / scale)))) for x in vec]
    if len(qs) % 2 == 1:
        qs.append(0)
    packed = bytearray(struct.pack("<ff", vmin, scale))
    for i in range(0, len(qs), 2):
        packed.append((qs[i] << 4) | qs[i + 1])
    return bytes(packed)


def dequantize_4bit(blob: bytes, dim: int) -> list[float]:
    vmin, scale = struct.unpack("<ff", blob[:8])
    out: list[float] = []
    for b in blob[8:]:
        out.append(vmin + ((b >> 4) & 0xF) * scale)
        if len(out) < dim:
            out.append(vmin + (b & 0xF) * scale)
        if len(out) >= dim:
            break
    return out


def cosine_sim(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def behavior_to_vector(signals: list[int] | tuple[int, ...], returns: list[float] | tuple[float, ...] | None = None, dim: int = 128) -> list[float]:
    """Deterministic behavioral fingerprint immune to LLM description paraphrasing.

    Encodes signal firing sequence (bucketed projection), activity rate, long/short skew,
    turnover, lag-1..4 autocorrelation, and return/drawdown profile into a dim-D unit vector.
    """
    n = len(signals)
    if n == 0:
        return [0.0] * dim
    vec = [0.0] * dim

    # 1. Bucketed temporal projection of signal sequence into first 96 dims
    proj_dims = min(96, dim - 16)
    for i, s in enumerate(signals):
        b = int((i / max(1, n)) * proj_dims)
        if b >= proj_dims:
            b = proj_dims - 1
        vec[b] += float(s)

    # 2. Structural behavioral summary features into remaining dims
    base = proj_dims
    active = sum(1 for s in signals if s != 0)
    longs = sum(1 for s in signals if s > 0)
    shorts = sum(1 for s in signals if s < 0)
    flips = sum(1 for i in range(1, n) if signals[i] != signals[i - 1])

    feats = [
        active / n,
        (longs - shorts) / max(1, active),
        flips / max(1, n - 1),
    ]
    # Lag 1..4 signal autocorrelation
    for lag in range(1, 5):
        if n > lag:
            ac = sum(signals[i] * signals[i - lag] for i in range(lag, n)) / max(1, active)
            feats.append(ac)
        else:
            feats.append(0.0)

    # Return / PnL shape features if provided
    if returns and len(returns) >= n:
        pnl = [signals[i] * returns[i] for i in range(n)]
        wins = sum(1 for x in pnl if x > 0)
        losses = sum(1 for x in pnl if x < 0)
        eq = 0.0
        peak = 0.0
        max_dd = 0.0
        for x in pnl:
            eq += x
            if eq > peak:
                peak = eq
            dd = peak - eq
            if dd > max_dd:
                max_dd = dd
        feats.extend([
            (wins - losses) / max(1, wins + losses),
            max(-1.0, min(1.0, eq * 10.0)),
            min(1.0, max_dd * 10.0),
        ])

    for idx, val in enumerate(feats):
        if base + idx < dim:
            vec[base + idx] = val * 2.5  # weight structural signature alongside temporal trace

    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


@dataclass
class TombstoneEntry:
    strategy_id: str
    description: str
    failure_reason: str
    digest_sha256: str
    quantized_vec: bytes
    behavior_quantized_vec: bytes | None = None


class TombstoneIndex:
    """Off-chain 4-bit compressed Dual-Channel (Text + Behavioral) Tombstone memory."""

    def __init__(
        self,
        dim: int = 128,
        duplicate_threshold: float = 0.82,
        behavior_threshold: float = 0.85,
        use_kl_uot: bool = False,
    ) -> None:
        self.dim = dim
        self.duplicate_threshold = duplicate_threshold
        self.behavior_threshold = behavior_threshold
        self.entries: list[TombstoneEntry] = []
        self._kl_uot = _try_import_kl_uot() if use_kl_uot else None

    def add_tombstone(
        self,
        strategy_id: str,
        description: str,
        failure_reason: str,
        digest_sha256: str,
        signals: list[int] | None = None,
        returns: list[float] | None = None,
    ) -> None:
        vec = text_to_hashed_vector(description, dim=self.dim)
        b_blob = (
            quantize_4bit(behavior_to_vector(signals, returns=returns, dim=self.dim))
            if signals
            else None
        )
        self.entries.append(
            TombstoneEntry(
                strategy_id=strategy_id,
                description=description,
                failure_reason=failure_reason,
                digest_sha256=digest_sha256,
                quantized_vec=quantize_4bit(vec),
                behavior_quantized_vec=b_blob,
            )
        )

    def check_duplicate(
        self,
        candidate_description: str,
        signals: list[int] | None = None,
        returns: list[float] | None = None,
    ) -> dict[str, Any]:
        """Reject candidates matching a tombstoned dead edge by text OR behavioral fingerprint."""
        q_vec = text_to_hashed_vector(candidate_description, dim=self.dim)
        b_vec = behavior_to_vector(signals, returns=returns, dim=self.dim) if signals else None

        best_text_sim = -1.0
        best_text_entry: TombstoneEntry | None = None
        best_beh_sim = -1.0
        best_beh_entry: TombstoneEntry | None = None

        for entry in self.entries:
            e_vec = dequantize_4bit(entry.quantized_vec, self.dim)
            t_sim = cosine_sim(q_vec, e_vec)
            if t_sim > best_text_sim:
                best_text_sim = t_sim
                best_text_entry = entry
            if b_vec is not None and entry.behavior_quantized_vec is not None:
                eb_vec = dequantize_4bit(entry.behavior_quantized_vec, self.dim)
                b_sim = cosine_sim(b_vec, eb_vec)
                if b_sim > best_beh_sim:
                    best_beh_sim = b_sim
                    best_beh_entry = entry

        text_blocked = best_text_entry is not None and best_text_sim >= self.duplicate_threshold
        beh_blocked = best_beh_entry is not None and best_beh_sim >= self.behavior_threshold
        blocked = text_blocked or beh_blocked

        if beh_blocked and not text_blocked:
            match_channel = "behavioral_clone"
            matched = best_beh_entry
        elif text_blocked and beh_blocked:
            match_channel = "text_and_behavioral_clone"
            matched = best_beh_entry
        elif text_blocked:
            match_channel = "text_clone"
            matched = best_text_entry
        else:
            match_channel = "none"
            matched = best_beh_entry if best_beh_sim > best_text_sim else best_text_entry

        return {
            "blocked": blocked,
            "match_channel": match_channel,
            "max_similarity": round(max(0.0, best_text_sim), 4),
            "behavior_similarity": round(max(0.0, best_beh_sim), 4) if b_vec is not None else None,
            "matched_tombstone_id": matched.strategy_id if matched else None,
            "matched_reason": matched.failure_reason if matched else None,
        }

    def prune_memory_for_agent(self, query: str) -> dict[str, Any]:
        """Prune Tombstone notes for an LLM discovery agent using KL-UOT if enabled."""
        chunks = [
            f"[{e.strategy_id}] reason={e.failure_reason} | {e.description}"
            for e in self.entries
        ]
        if not chunks:
            return {"backend": "empty", "kept": []}
        if self._kl_uot is not None and len(chunks) >= 2:
            try:
                res = self._kl_uot(query, chunks)
                return {"backend": "analogy_bench.kl_uot", "result": res}
            except Exception:
                pass
        q_vec = text_to_hashed_vector(query, dim=self.dim)
        scored = [
            (cosine_sim(q_vec, dequantize_4bit(e.quantized_vec, self.dim)), c)
            for e, c in zip(self.entries, chunks)
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        return {"backend": "turboquant_4bit_standalone", "kept": [c for _, c in scored[:3]]}

    def compression_stats(self) -> dict[str, Any]:
        n = len(self.entries)
        raw_bytes = n * self.dim * 4  # float32
        comp_bytes = sum(len(e.quantized_vec) for e in self.entries)
        ratio = (raw_bytes / comp_bytes) if comp_bytes > 0 else 0.0
        return {
            "entries": n,
            "dim": self.dim,
            "raw_float32_bytes": raw_bytes,
            "turboquant_4bit_bytes": comp_bytes,
            "compression_ratio": round(ratio, 3),
            "kl_uot_connected": self._kl_uot is not None,
        }
