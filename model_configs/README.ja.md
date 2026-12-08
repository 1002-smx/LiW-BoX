# モデル挙動プロファイルの説明

[中文](README.md) | [English](README.en.md)

このディレクトリには**モデル系列ごとの実行挙動プロファイル**（JSON）を置きます。プログラムは読み込んだモデルに応じて自動選択します：

```
解決優先順位：
  1. 起動引数 --config で指定したプロファイル
  2. プロファイル記憶（ソフト内で /model で切り替えると記憶され、次回起動時に自動適用）
  3. モデルファイル名と各プロファイルの match_keywords のマッチ（最長キーワード優先）
  4. default.json
```

> プロファイル記憶はプロジェクトルートの `app_config.json` に保存されます（プログラムが自動管理）。
> ソフト内で `/model` で確認/切り替え、`/model forget` で現在のモデルの記憶を解除できます。

## プロファイルのフィールド

```json
{
  "name": "プロファイル表示名",
  "description": "用途の説明",
  "match_keywords": ["qwen3"],
  "system_role": true,              // system ロール対応か（非対応の Gemma などは自動で最初のユーザーメッセージに統合）
  "n_ctx": 16384,                    // 任意：コンテキスト長の上書き（Gemma は学習コンテキストが 8192 など）
  "prompt_language": "en_US",        // 任意：プロンプト言語の上書き（UI はユーザー言語のまま、モデルに渡すプロンプトは指定言語）

  "thinking": {
    "enabled": true,                // 思考抑制指示を注入するか
    "no_think_suffix": "\n/no_think", // ユーザーメッセージ末尾に付与する指示（思考型モデルのみ認識）
    "filter_think_tags": true        // 出力中の <think> 思考タグをフィルタするか
  },
  "decision": {
    "temperature": 0.0,             // AI 検索要否判定のサンプリング温度
    "max_tokens": 32                // AI 検索要否判定の最大出力
  },
  "search_queries": {
    "temperature": 0.0,             // AI 検索語生成のサンプリング温度
    "max_tokens": 128               // AI 検索語生成の最大出力
  }
}
```

## 新しいモデルのプロファイルを作るには

**方法 1：キーワード自動マッチを編集**
`default.json` または一番近い既存プロファイルをコピーし、モデル系列名（例：`llama.json`）にリネームして、
`match_keywords` をモデルファイル名に含まれるキーワード（例：`["llama-3"]`）に変更します。

**方法 2：起動時に手動指定**
```bash
python main.py --config llama.json        # model_configs/ 内のファイル
python main.py --config /パス/設定.json     # 任意のパスのプロファイル
```
`--config` の優先度が最も高く、ファイル名マッチの結果を上書きします。

## thinking フィールドの決め方

- モデルが `/no_think` 指示に対応し、思考内容が `<think>...</think>` タグに入る
  （Qwen3、DeepSeek-R1、DeepSeek-V3.1+ など）→ `enabled: true`、`filter_think_tags: true`
- モデルが `/no_think` を認識しない（Llama、Mistral、Gemma、GLM、Qwen2.5 など）
  → `enabled: false`（指示を普通のテキストとして与えないため）
- モデルは思考を出力するが別のスイッチ/タグを使う → モデルのドキュメントに合わせて
  `no_think_suffix` を調整し、`filter_think_tags` は個別に有効化できます
