# BotGuard — On-Chain Strategy Gate, Exit-Fragility Audit & Live-Market 3x3 Game

- **Live Demo (GitHub Pages)**: `https://a2taka-sourse.github.io/botguard/`
- **Live Gno.land Onyx Testnet Realm (`v2` — Plan A Exit Audit + Tombstone Ledger)**: `https://onyx.testnets.gno.land/r/g1vrctyvv7ueac95qjgevgwhgfv7lxehdm4rye4r/v2/botguard`
- **Live Async Board & Exit-Audit API (Render)**: `https://botguard-live-boards.onrender.com/audit` (`/health`, `/boards`, `/audit`)

## Plan A: Standby Exit-Fragility Ledger & Type A vs. Type B Triage

Instead of trying to predict crashes with blind auto-trading, BotGuard v2 logs peacetime exit fragility on-chain (`RecordExitFragility`: redemption headroom, orderbook depth, hidden cross-asset correlation `> 0.70`, structural health) and fires deterministic binary triage (`EvaluateForcedFlow`) only when **Forced Flow** overlaps:
- **Type A (`TYPE_A_HEADLINE_PSEUDO`)**: Headline overreaction where exit depth and structural health absorb forced supply — no false halt.
- **Type B (`TYPE_B_STRUCTURAL_FATAL`)**: Forced flow overwhelms narrow exit depth, depleted redemption headroom, or `hidden_corr > 0.70` exit crunch — automatically transitions linked `LIVE` strategies to `HALTED`.

## What BotGuard Solves

Autonomous trading bots and LLM strategy-discovery loops fail for four structural reasons:
1. **Selection luck / uncontrolled multiple testing** when agents audition hundreds of candidate strategies.
2. **Fill-conditioned adverse selection** where paper backtests look positive (`+17` to `+25 bp`) but real fills turn negative (`-16` to `-31 bp`).
3. **Silent implementation bugs & regime decay** (parameter inversion, flash-spike crashes, unmonitored distribution drift) and unguarded execution keys.
4. **LLM paraphrase cloning & bloated memory** where discovery agents rename dead strategies to bypass text-only filters and repeatedly re-mine dead edges.

**BotGuard** splits the architecture across three layers:
- **On-Chain Gno Realm (`realm/r/botguard`)**: Enforces **Pre-Registration** (`PreRegister`), **Deflated E-Process Verification Gates** (`SubmitVerification` with `RequiredEValue = 20.0 * trials`), **Least-Privilege Role Separation** (`owner` vs `botAgent`), **Venue Allowlist + Per-Trade Cap + Daily Loss Circuit Breaker** (`RecordExecution`), and an immutable **Tombstone Ledger** rendered natively in `gnoweb`.
- **Off-Chain Bot Linter & Modular Audit Suite (`linter/botguard_linter`)**:
  - **Dual-Channel TurboQuant 4-bit Tombstone Index (`tombstone_index.py`)**: Compresses both **text** and **behavioral** (signal trace, autocorrelation, drawdown profile) 128-D embeddings **7.11x** (`1,536B -> 216B`). Even when an LLM completely paraphrases a dead strategy (`text_sim = 0.0`), the behavioral channel blocks it (`behavior_sim = 0.997`, `behavioral_clone`).
  - **Online Regime Drift Detector (`regime_drift.py`)**: Combines Laplace-smoothed PSI with a reverse Sequential E-Process (`DRIFT_HALT` on joint distribution shift + edge decay), with a pluggable `DriftBackend` protocol for Weight-Space Learning (`Theta`).
  - **Execution Quality (`execution_model.py`), Trap Classifier (`trap_classifier.py`) & Zero-Key Intent Gate (`policy_gate.py`)**: Dynamic adverse-selection estimation, route-closure / hedge-liquidation trap blocking, and canonical SHA-256 `intentHash` + property-based compliance filtering.
- **Zero-RNG Live-Market 3x3 Audit Game (`docs/index.html`)**: A 2-tab web app mapping live GMO Coin 1H candles (`BTC / ETH / SOL` x 3 consecutive bars = 9 cells, ATR-normalized shock `Z`) deterministically onto 36 boards with 3 causal bot advisors and a live `onyx-1` `abci_query` ledger view.

## Research Foundations (2026)

- **In-Loop Deflation for Autonomous Strategy Discovery** (`arXiv:2611.14539`) — trial-deflated e-value gates prevent optional-stopping and selection luck in agent loops.
- **Sequential Resetting Procedures & Anytime-Valid FDR** (`arXiv:2610.09339`) — betting e-processes (`M_t`) for continuous backtesting and online regime-drift halting.
- **Conformal Kelly & Pre-Registration** (`arXiv:2608.01494`) — committing comparator hashes on-chain before running evaluations.
- **Poisoning Agentic Alpha & ChainClaw** (`arXiv:2608.24069`, `arXiv:2608.05790`) — least-privilege execution boundaries, zero-key intent separation, and deterministic circuit breakers.

## Real-Market Audit Results (Dec 2026 Live Candles)

Measured on live 10-day 1H candles (`238` GMO / `240` bitbank bars) via `py linter/botguard_linter/run_real_audit.py` and `py linter/botguard_linter/test_botguard_modules.py`:

| Strategy ID | Live Market | Placebo Diff (Raw) | Fill-Conditioned Net Edge | Gate Result |
|---|---|---:|---:|---|
| `gmo-btc-mr-01` | GMO Coin BTC/JPY 1H | `-9 bp` | `-44 bp` | **TOMBSTONED** (`no_edge_over_placebo_baseline`) |
| `gmo-btc-sma-01` | GMO Coin BTC/JPY 1H | `+21 bp` | `-12 bp` | **TOMBSTONED** (`negative_fill_conditioned_edge`) |
| `bb-eth-bo-01` | bitbank ETH/JPY 1H | `+22 bp` | `-7 bp` | **TOMBSTONED** (`negative_fill_conditioned_edge`) |

- **Dual-Channel 4-bit Tombstone Gate**:
  - Text variant of `gmo-btc-mr-01` blocked at **`text_sim = 0.955`** (`text_clone`).
  - Completely paraphrased clone of `gmo-btc-sma-01` (`"Quantum Adaptive Harvester Alpha v9"`) bypassed text (`text_sim = 0.0`) but was blocked at **`behavior_sim = 0.997`** (`behavioral_clone`).
- **Online Regime Drift Detector**: Real GMO BTC 238-bar split -> benign vol shift stays `WARN` (no false halt), degraded regime triggers `DRIFT_HALT` (`psi = 0.5599`, `deg_e = 7.6835`).
- **Compression Ratio**: **`7.111x`** (`1,536 bytes` float32 -> `216 bytes` 4-bit quantized, pure Python stdlib).

## Gno Unit & Security Tests (`gno v1.8.1`)

All 6 tests across `realm/p/guard` and `realm/r/botguard` pass with zero external dependencies:

- `TestEvaluateVerificationPasses` — PASS (`361,380` gas)
- `TestEvaluateVerificationRejectsUncontrolledMultiTesting` — PASS (`361,839` gas)
- `TestCircuitBreakerHaltsStrategy` — PASS (`375,028` gas)
- `TestFullLifecycleAndCircuitBreaker` — PASS (`4,407,843` gas)
- `TestDeflatedEValueTombstonesLuckyBacktest` — PASS (`740,915` gas)
- `TestSecurityGuardsRejectUnauthorizedAndPolicyViolations` — PASS (`1,069,458` gas)

## Quick Start

```bash
# 1. Run Gno unit & security tests
cd realm/p/guard && gno test -v .
cd ../../r/botguard && gno test -v .

# 2. Run live GMO Coin & bitbank off-chain audit + TurboQuant 4-bit duplicate gate
python3 linter/botguard_linter/run_real_audit.py

# 3. Run full 4-module verification suite (Dual-Channel Tombstone, Drift, Execution, Trap, Policy)
python3 linter/botguard_linter/test_botguard_modules.py

# 4. Launch the 2-tab Zero-RNG Live-Market 3x3 Audit Game locally
python3 -m http.server 8080 -d docs
```
