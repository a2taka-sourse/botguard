# Phase 4: 秘密鍵分離アーキテクチャ＆Arbitrum 0%フラッシュローン清算デプロイ仕様

## 1. 秘密鍵ゼロ分離（3層信頼境界）

| レイヤー | 実行場所・ウォレット | 保持する秘密情報 | 権限と最大損失上限 |
|---|---|---|---|
| **Layer 1: Watcher / AI 監視層** | `aave_arb_phase2_hf_monitor.py` + `phase4_zero_key_pipeline.py` | **ゼロ（秘密鍵・APIキー一切なし）** | 読み取り専用 RPC + `intentHash`（SHA-256）付き JSON 意図キュー出力のみ |
| **Layer 2: Hot Executor（ガス専用署名層）** | 独立した最小プロセス（OS環境変数 / 暗号化キーストア） | **ガス専用 EOA 秘密鍵のみ（残高上限 `0.01〜0.02 ETH` ≈ 2,000〜4,500円）** | コントラクトの `executeLiquidation()` 呼び出し専用。**出金・admin・トークン移動権限ゼロ** |
| **Layer 3: On-Chain Contract + Cold Vault** | `AaveV3BalancerFlashLiquidator.sol` + ハードウェア/コールドウォレット | **オフライン（Bot PC に一切存在しない）** | `PROFIT_VAULT` は `immutable` 固定。全利益は1Tx内でコールドウォレットへ即時送金、コントラクト内残高は常時ゼロ |

## 2. 壊滅損失を防ぐ4重セーフティネット
1. **オンチェーン資産ホワイトリスト**：`allowedCollateral`（`WBTC`, `WETH`, `wstETH`）と `allowedDebt`（`USDC`, `USD₮0`, `WETH`）のみ許可。Phase 3 で発見した `LUSD`（スリッページ +95% 激薄プール罠）を EVM レベルでも遮断。
2. **Uniswap V3 `amountOutMinimum = repayAmount + minProfit`**：スワップ結果が返済額＋最低利益を下回る場合、トランザクション全体が **原子的リバート**（元本損失ゼロ、ガス損のみ `~$0.02〜$0.05`）。
3. **Balancer V2 0.00% フラッシュローン**：元本不要で債務を調達し、同ブロック内で返済完結。
4. **`intentHash` 改ざん検知＋`policy_gate.py`**：Watcher が出した正規化 JSON の SHA-256 を署名ワーカー側で再計算し、改ざん・期限切れ・秘密鍵混入を自動遮断。

## 3. Arbitrum One 公式コントラクトアドレス（コンストラクタ引数）
- `BALANCER_VAULT`: `0xBA12222222228d8Ba445958a75a0704d566BF2C8`
- `AAVE_POOL`: `0x794a61358D6845594F94dc1DB02A252b5b4814aD`
- `UNISWAP_V3_ROUTER`: `0xE592427A0AEce92De3Edee1F18E0157C05861564`
- 初期許可担保（`allowedCollateral`）：
  - `WBTC`: `0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f`
  - `WETH`: `0x82aF49447D8a07e3bd95BD0d56f35241523fBab1`
  - `wstETH`: `0x5979D7b546E38E414F7E9822514be443A4800529`
- 初期許可債務（`allowedDebt`）：
  - `USDC (native)`: `0xaf88d065e77c8cC2239327C5EDb3A432268e5831`
  - `USD₮0 (USDT)`: `0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9`
  - `WETH`: `0x82aF49447D8a07e3bd95BD0d56f35241523fBab1`

## 4. ローカルフォーク検証＆デプロイ手順（Foundry 導入後・任意）
```bash
# 1. Foundry 導入後、Arbitrum ローカルフォーク上でビルド＆テスト
forge build
anvil --fork-url https://arb1.arbitrum.io/rpc

# 2. 実デプロイ時は必ずハードウェアウォレット（--ledger 等）を owner にして実行
#    ※executor には 0.01〜0.02 ETH のみ入金した別アドレスを指定
```
