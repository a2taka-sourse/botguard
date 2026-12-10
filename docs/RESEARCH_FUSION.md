# BotGuard — Research Fusion & Analogy Graph Notes (2026-12-08)

## 1. Core Thesis
Most retail trading bots fail not from weak ML models, but from:
1. Uncontrolled multiple testing / selection luck in autonomous agent loops (`xhibiking`, `UKI`).
2. Fill-conditioned adverse selection erasing paper edges (`aobathree`).
3. Silent implementation bugs and uncontrolled complexity (`kokoperi`).
4. Unguarded execution keys exposed to poisoned/hallucinated AI agents (`project_bbb`).

BotGuard unifies **Gnome Tavern (Gno.land Onyx Testnet)** and **Botter Tier 0** into one codebase:
- Off-chain Python/Rust **Bot Linter** produces deterministic verification digests.
- On-chain Gno **Realm** enforces pre-registration, deflated e-process gates, least-privilege policy caps, circuit breakers, and an immutable Tombstone Ledger.

## 2. 2026 Cutting-Edge Papers Integrated / Roadmap
1. **In-Loop Deflation for Autonomous Strategy Discovery** (`arXiv:2611.14539`, Oct 2026)
   - Controls selection luck when LLM agents audition N candidate strategies.
   - Mapped to `RequiredEValueBps(trials)` inside `guard.gno` & `linter.py`.
2. **Sequential Resetting Procedures & Anytime-Valid FDR** (`arXiv:2610.09339`, Oct 2026)
   - Uses test supermartingales / e-processes (`M_t`) with optional-stopping validity and capital resetting for continuous financial backtesting & live monitoring.
   - Next upgrade: add sequential resetting live-drift monitor after Dec 18.
3. **Conformal Kelly & Pre-Registration** (`arXiv:2608.01494`, Oct 2026)
   - Shows marginal coverage transfers while economics can fail; emphasizes pre-registering comparators before running tests.
   - Mapped to `PreRegister(id, name, comparatorHash, ...)` on-chain before `SubmitVerification`.
4. **Poisoning Agentic Alpha & ChainClaw** (`arXiv:2608.24069`, `arXiv:2608.05790`, 2026)
   - Documents six-figure losses from unguarded agent wallets and adversarial inputs.
   - Mapped to role separation (`owner` vs `botAgent`), `AllowedVenue`, `MaxNotional`, and automatic `HALTED` circuit breaker.

## 3. Analogy Graph Cross-Domain Twists (Your Unique Angle)
- **T39 (Inert Atmosphere) x M10 (Escrow Trust Separation)**: Strategy testing & execution strictly isolated from principal funds.
- **T27 (Cheap Short-Lived) x M05 (Resolution Compression) + KL-UOT**: Pair `xhibiking`-style disposable bots with `analogy-bench`'s Stateful Memory Compiler / KL-UOT so the Tombstone Ledger never bloats like a 14,000-page wiki.
- **Post-Dec 18 Twist — Kronos Adversarial Stress Generator**: Use `shiyu-coder/Kronos` (AAAI 2026) NOT as a naive price predictor, but as a synthetic K-line stress-test generator and volatility brake inside `BotGuard Linter`.
