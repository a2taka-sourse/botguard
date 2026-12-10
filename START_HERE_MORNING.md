# 起床後チェックリスト：あとはガス代を振り込むだけ（Arbitrum Aave v3 + Morpho Blue 0%清算）

ここまでの検証（Phase 1〜4 ＋ Foundry 実メインネットフォーク `5/5 PASS`）とプログラム配備はすべて完了しています。
朝起きたら以下の **3ステップ** だけで稼働できます。

---

## Step 1：ウォレット2つを用意して Arbitrum ETH を振り込む（予算 5,000円〜1万円）
1. **コールド／メインウォレット（`PROFIT_VAULT`）**：利益の受け皿（ハードウェアウォレット等）。PC に秘密鍵を置かない。
2. **ガス専用ホットウォレット（`HOT_EXECUTOR`）**：新規 EOA を1つ作り、Arbitrum One へ **`0.015〜0.02 ETH`（約3,500〜5,000円）** だけ送金（出金権限ゼロのため、最悪でもこの残高以上は絶対に減りません）。

---

## Step 2：コントラクトを Arbitrum One へデプロイ（初回1回・ガス約100〜300円）
PowerShell で以下を実行します（`DeployArbitrum.s.sol` が Aave v3 版と Morpho Blue 版を同時デプロイします）：

```powershell
cd D:\oss\botguard\contracts
$env:PROFIT_VAULT = "0xあなたの利益受取コールドアドレス"
$env:HOT_EXECUTOR = "0xガス専用ホットEOAアドレス"

# 1. まずドライラン（送信せずシミュレーション）
& "$env:USERPROFILE\.foundry\bin\forge.exe" script script/DeployArbitrum.s.sol:DeployArbitrum `
  --rpc-url https://arb1.arbitrum.io/rpc

# 2. 問題なければ --broadcast で本番デプロイ（秘密鍵入力または --ledger 等）
& "$env:USERPROFILE\.foundry\bin\forge.exe" script script/DeployArbitrum.s.sol:DeployArbitrum `
  --rpc-url https://arb1.arbitrum.io/rpc --broadcast --private-key $env:DEPLOYER_PRIVATE_KEY
```

---

## Step 3：Watcher（秘密鍵ゼロ）と Signer（ガス専用）を起動
**ターミナル1（Watcher：秘密鍵一切なし）**：
```powershell
cd D:\oss\botguard
py linter\botguard_linter\arb_live_watcher.py --loop
```

**ターミナル2（Isolated Signer：ガス専用EOAのみ）**：
```powershell
cd D:\oss\botguard
$env:AAVE_LIQUIDATOR_ADDR = "0xデプロイされたAaveLiquidatorアドレス"
$env:EXECUTOR_PRIVATE_KEY = "0xガス専用ホットEOAの秘密鍵"
py linter\botguard_linter\arb_isolated_signer.py --live
```

---

### 安全装置（すべて実装・テスト済み）
- **元本0円**：Balancer V2（Aave v3）および Morpho Blue ネイティブコールバックで `0.00%` フラッシュローン。
- **LUSD 等の激薄プール罠を二重遮断**：Python 側ホワイトリスト ＋ Solidity コントラクト内 `allowedCollateral` / `allowedDebt` で EVM レベル拒否。
- **`MustNotLeaveDust()` 自動回避**：Aave v3.3+ の `$1,000` ダストリバートを回避するサイズ調整を `arb_live_watcher.py` に組み込み済み。
- **競合負け時のガス損最小化**：`HF >= 1e18` 軽量事前リバートガードにより、先を越された場合は数円（~35k gas）で即停止。
