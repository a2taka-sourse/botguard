# BotGuard & Botter 計画 — 作業・設計ログ（2026-12-08）

## 1. 方針決定（Botter 計画 × Gnome Tavern 統合）
- **Obsidian fleeting note（12本）＋ `agraph` 盲点分析＋2026年12月市場調査**から、ML モデル単体の価格予測ではなく「検証・記憶・漏斗のインフラ（BotGuard）」から着手する方針に決定。
- **Gnome Tavern（2026-12-18 10:00 JST 締切、賞金総額 $40,000 GNOT：Upfront 16枠 $10,000＋継続枠最大 $30,000）** の提出物と **Botter Tier 0（検証基盤）** を1本に統合。
- `Agent Arena: Evidence Mining`（12/12 締切・2,314人乱戦）は見送り。
- `shiyu-coder/Kronos`（AAAI 2026）は 12/18 までは見送り、12/19 以降の Botter 検証で「合成 K-line ストレステスト生成器／ボラティリティ急変ブレーキ」として差し込む方針。
- **2026年秋 arXiv 論文の反映**：
  - `arXiv:2611.14539`（In-Loop Deflation for Autonomous Strategy Discovery）
  - `arXiv:2610.09339`（Sequential Resetting E-Process / Anytime-Valid FDR）
  - `arXiv:2608.01494`（Conformal Kelly & Pre-Registration）
  - `arXiv:2608.24069` / `arXiv:2608.05790`（Poisoning Agentic Alpha / ChainClaw）

## 2. 実装・デプロイ済みの成果物（事実・実測値）

### ① オンチェーン：Gno.land Onyx Testnet（`onyx-1`）実デプロイ完了
- **公開 URL**: `https://latest.testnets.gno.land/r/g1vrctyvv7ueac95qjgevgwhgfv7lxehdm4rye4r/botguard`
- **デプロイ用アカウント（`aibox` keyring `botguard_dev`）**: `g1vrctyvv7ueac95qjgevgwhgfv7lxehdm4rye4r`
- **実行環境**: `aibox` に公式 Gno `v1.8.1`（`~/.gno/bin/gno`, `~/.gno/bin/gnokey`）＋ `GNOROOT`（`~/.gno/src`）を配置。`aibox` の外向き制限は Windows 側リバースプロキシ `D:\oss\botguard\scripts\win_proxy.py`＋`ssh -R 18888:127.0.0.1:18888 aibox` で突破。
- **単体テスト（純 Gno stdlib のみ・6/6 PASS）**:
  - `realm/p/guard`: 3/3 PASS（`361,380` / `361,839` / `375,028` gas）
  - `realm/r/botguard`: 3/3 PASS（`4,407,843` / `740,915` / `1,069,458` gas）
- **オンチェーンに刻んだ実トランザクション結果**:
  - `gmo-btc-sma-01`（GMO BTC 1H SMA 6/24）→ **`TOMBSTONED`**（`negative_fill_conditioned_edge`、Cond Edge `-16 bp`）
  - `bb-eth-bo-01`（bitbank ETH 1H 20H Breakout）→ **`TOMBSTONED`**（`negative_fill_conditioned_edge`、Cond Edge `-31 bp`）
  - `gmo-alt-guard-01`（GMO Alt Maker Guardrail）→ **`HALTED`**（日次損失 `-3200` でサーキットブレーカー発動）

### ② オフチェーン：実データ Bot Linter ＋ TurboQuant 4-bit 墓標索引
- 場所: `D:\oss\botguard\linter\botguard_linter\`
  - `exchange_data.py`：GMOコイン・bitbank 公開 API から直近10日間の1時間足（各237本）を実取得。
  - `linter.py`：偽薬対照・約定条件付き分布・日付ずらし自己検査・異常値ショック・Sequential E-Process・SHA-256 ダイジェスト生成。
  - `tombstone_index.py`：**TurboQuant 方式 4-bit 量子化（圧縮比 `7.111x`：`1,536B → 216B`）** による重複死戦略ブロッカー（亜種を類似度 `0.955` で事前ブロック確認済）。`aibox` 等では `use_kl_uot=True` で `analogy-bench` の `KL-UOT` にも接続可能。
  - `run_real_audit.py`：実データ E2E 監査スクリプト。
- 提出用 README 下書き：`D:\oss\botguard\README.md`
- 研究メモ：`D:\oss\botguard\docs\RESEARCH_FUSION.md`

## 3. ゲーム化企画の壁打ち・採点ログ（`sakurai-skill` × `αPop` 企画論）
1. **普通のブラックジャック＋回数制カウンティング**: **48点**（見送り）。カウンティングを使うリスクがなく、`Tavern21` との模倣型競合・`BotGuard` とのズレあり。
2. **普通のファンタジー RPG**: **40点**（見送り）。10日でスコープ破綻＋`Tavern Quest` と競合。
3. **3×3（9マス）× 3匹の動物（本物／逆選択／まぐれ）× `BotGuard` 1回精密スキャン**:
   - **初期採点 81点 → 修正案（本物 99% 化＋節目カットイン＋段階的「ため」＋ネプリーグ風フェイク演出＋「ごめん…」謝罪リザルト）で 90点**。
   - **プログラム試作を作成して実機プレイ検証**（`D:\oss\botguard\docs\proto.html` および Canvas 表示）。
4. **実機プレイで判明した決定的な課題（現在地）**:
   - 試作の「1マス踏むたびに盤面リセット（29盤面連続）」は、**3×3 の空間推理が死んで「動物が指した ★ をポチポチ押すだけ」になり、手触りが「うーん」**だった。
   - **次の改善方向**：**「ワンボード制（1枚のボードを掘り進め、開いたマスの確定数字と3匹の動物の発言の矛盾から嘘つきを推理する）」** へ舵を切るか検討中。

## 4. 今後の展開メモ（未着手・次回再開ポイント）
1. **ゲーム設計の再確定**: 「ワンボード」の具体的な遊び（1枚の 3×3 / 4×4 を掘り進める盤面推理×動物3匹の嘘見抜き×`BotGuard` スキャン）を固める。
2. **Gnome Tavern（〜12/18 10:00 JST）**: 確定した UI / ゲームと `onyx-1` デプロイ済み `BotGuard` Realm を繋ぎ、GitHub 公開＋90秒デモ動画提出。
3. **Botter Tier 0 実稼働（12/19〜）**: `BotGuard` Linter を通過する実戦略を探索し、GMOコイン / bitbank で1〜3万円・最小ロット20約定の実測へ。
4. **Tripothon S1.5（2027年1月1日〜1月31日提出）**: 12月に手触りを検証し切ったルールを土台に、Tripo 3D アセットを用いた **新規 3D Web ゲーム** として別枠開発（既存完成品のそのまま流用は規則違反のため、3D 新規構築＋Devlog 開示が必須）。
