# LiW-BoX v1.5.2

[中文](README.md) | [English](README.en.md)

パソコン上で動くローカル AI チャットツールです。モデルは自分のディスクに置き（llama.cpp + GGUF）、オフラインでも会話できます。最新情報が必要な質問では、AI が自分でネット検索の要否を判断して検索語を生成し、資料と出典付きで回答します。ファイル（txt・コード・Word・PDF・Excel）を渡して分析させることもできます。

CLI と GUI の 2 つのフロントエンドが同じコアとチャット履歴を共有します。好きな方を使ってください。

---

## 機能

- **ローカルチャット**：マルチトピック会話、履歴は JSON で自動保存、いつでも切り替えて続きから話せます
- **ハードウェアアクセラレーション**：macOS は Metal、Windows は CUDA ビルド対応（CUDA ランタイム同梱、導入先に CUDA Toolkit は不要）
- **コンテキスト長の調整**：デフォルト 40960（Qwen3-8B のネイティブ上限）。GUI のドロップダウンまたは CLI の `/ctx` で変更でき、`app_config.json` に保存されます。GPU バックエンドではフラッシュアテンション + q8 KV キャッシュを自動有効化し、長いコンテキストでも VRAM を圧迫しません
- **ネット検索**（マスタースイッチはデフォルト ON）：
  - AI が検索の要否を自分で判断（歴史問題・数学・詩の作成は検索せず、ニュース・天気・相場は検索）
  - 検索語も AI が生成（ユーザーの原文そのままでは検索しません）
  - マルチエンジンの自動フォールバック：中国チェーン（360 → Sogou → Bing → Baidu）、グローバルチェーン（Tavily → DuckDuckGo → SearXNG → Bing Global）。`/engine` で auto / china / global / tavily を切り替え
  - 検索結果は最大 10 件、上位 3 件は本文を取得。JS レンダリングページは内蔵ヘッドレスブラウザでカバー。出典リストに「本文取得済み / 要約のみ」を表示
  - 回答に【資料1】【資料2】と引用し、出典リストはプログラムが表示（リンクのでっち上げなし）
- **ヘッドレスブラウザの自動ダウンロード**：JS レンダリングページに初めて遭遇したときに Chrome for Testing（約 340MB）を自動ダウンロード（npmmirror ミラー優先、Google 公式フォールバック）して `browsers/` に保存。手動展開にも対応
- **ファイル分析**：複数ファイル、ドラッグ＆ドロップ、スペースや引用符を含むパスも OK
- **深い思考**：`/think on|off` で思考プロセスを表示（💭 ストリーミング表示）、GUI にもチェックボックスあり。推論モデル（R1/QwQ）の `<think>` ブロックはスイッチ OFF 時に丸ごとフィルタリング（さらに「直接答えのみ出力」指示を注入）。Qwen3 はネイティブの `/no_think` で本当に思考しません
- **数式レンダリング**：回答中の LaTeX（`$...$`、`$$...$$`、`\(...\)`、`\[...\]`）を画像で描画。未対応構文は自動クリーンアップまたはテキスト表示にフォールバック
- **モデル挙動プロファイル**：`model_configs/` の JSON でモデルごとの違い（思考制御・判定/検索語生成の予算）を吸収。モデルを替えてもコード変更不要。`/model` で選んだプロファイルは記憶されます
- **モデルワンクリックインストール**：`/install` または GUI の「モデルをインストール…」。HuggingFace / HuggingFace ミラー / ModelScope の 3 ソース、レジューム対応、インストール後にプロファイルを自動記憶
- **プロキシ対応**：`/proxy` または GUI のチェックボックス。ローカルプロキシポート（Clash 7897 など）を自動検出。グローバルエンジンと海外ページ取得はプロキシ経由、中国国内サイトは直結
- **Tavily 強化（オプション）**：`/tavily key` または GUI の入力欄。公式検索 API でグローバル検索の品質が最良
- **システムトレイ（全プラットフォーム）**：GUI の外観設定で「閉じるときにシステムトレイへ最小化」を切り替え可能。閉じるボタンでアプリはトレイに隠れてバックグラウンド動作。アイコンクリックで復元、右クリックでメニュー（表示/終了）。再起動すると隠れたウィンドウを復元（単一インスタンスガード）。Windows は Win32 ネイティブ実装、macOS/Linux は Qt ネイティブトレイ
- **GUI**：ボタン + ドロップダウン + ドラッグ＆ドロップ、ストリーミング表示、生成中はトピック操作をロックして回答の保存先ズレを防止

## 環境要件

- Python 3.10+（開発環境は 3.14。それ以前のバージョンは未検証）
- OS 不問：macOS / Windows / Linux。GPU は Mac が Metal、Windows が CUDA（NVIDIA GPU + ドライバー）、それ以外は CPU フォールバック
- メモリはモデル次第：8B Q5 量子化なら 16GB で快適。モデルが大きいほど必要

## インストール

本体とランタイムは分離配布：**本体は全プラットフォーム共通（数 MB）、ランタイムはデバイスに合わせてダウンロード**し、展開して本体フォルダに入れるだけです。モデルは同梱せず、初回起動時にモデルストアからダウンロードします。

### Windows（推奨：ポータブル版）

1. **LiW-BoX 本体** zip をダウンロードし、任意の場所に展開
2. グラフィックスカードに合わせて **Runtime パッケージ**をダウンロードし、展開した `Runtime` フォルダを本体フォルダに入れる：
   - NVIDIA RTX 50 シリーズ → `Runtime-Windows-CUDA`（GPU アクセラレーション）
   - その他 / NVIDIA なし → `Runtime-Windows-CPU`
3. `liwbox.exe` をダブルクリックで GUI 起動。`--no-gui` を付けると CLI 版
4. 初回起動時にモデルストア（GUI ボタン / CLI の `/install`）でモデルを選択——「推奨VRAM」と自分の VRAM を見比べて選んでください（VRAM の確認：タスクマネージャー → パフォーマンス → GPU → 専用 GPU メモリ）

> CUDA ランタイムは Runtime パッケージに同梱：**必要なのは NVIDIA ドライバーのみ**（自動更新で OK）。CUDA Toolkit のインストールは不要です。

### macOS / Linux（ソースから実行）

```bash
# 1. venv
python3 -m venv .venv
source .venv/bin/activate

# 2. 依存関係（GUI フル版 / CLI のみ版のどちらか）
pip install -r requirements.txt           # GUI + CLI
pip install -r requirements-cli.txt       # CLI のみ

# 3. GGUF モデルを models/ に入れる（内蔵モデルストアでも可）

# 4. 起動
python gui_main.py    # GUI
python main.py        # CLI
```

> macOS（Apple Silicon）は Metal を自動有効化。手動ビルドする場合：
> `CMAKE_ARGS="-DGGML_METAL=ON" pip install llama-cpp-python`
> インストールに失敗しても、自動で CPU にフォールバックします（遅くなります）。
>
> Windows をソースから実行する場合、CUDA 版は llama-cpp-python の自前ビルドと cudart/cublas/cublasLt ランタイム DLL の配置が必要です（PyPI のホイールは CPU 版のみ）——ポータブル版 Runtime パッケージの利用を推奨します。

## 使い方

### CLI 版

```bash
python main.py
```

起動後、プロンプトに従ってモデルを選択（GGUF が 1 つなら自動選択）し、そのままチャット。コマンド一覧：

| コマンド | 内容 |
|---|---|
| `/help` | ヘルプ |
| `/topics` `/create 名前` `/switch 名前` `/delete 名前` | トピック管理 |
| `/history` | 現在のトピックの履歴表示 |
| `/web on` `/web off` | ネット検索マスタースイッチ |
| `/search 質問` | 強制検索してから回答 |
| `/ctx` `/ctx 長さ` | コンテキスト長の確認/設定（256〜131072）、変更後はモデルを自動再読み込み |
| `/model` `/model 設定名` `/model forget` | モデル挙動プロファイル |
| `/install` `/install 番号 [ソース]` | モデルワンクリックインストール |
| `/tavily` `/tavily key` `/tavily off` | Tavily キー管理 |
| `/file パス` `/file パス 質問` | ファイル読み込み |
| `/file remove 番号` `/file clear` | ファイル解除 |
| `/times` `/clear` `/quit` | 時刻 / 画面クリア / 終了 |

GUI は 3 秒ごとにモデル・プロファイル・チャットトピックの**追加と削除**を自動検出（再起動不要）。CLI は毎回入力前にトピックを同期するため、外部で取り込まれた/削除された記録がすぐ反映されます。

### GUI 版

```bash
.venv/bin/python gui_main.py
```

左側でモデル・挙動プロファイル・コンテキスト長を選び「モデルを読み込む」（モデルは大きいので少し待ちます）。その後：

- チャット欄に直接入力、Enter で送信、Shift+Enter で改行
- ネット検索マスタースイッチと「今回の質問は強制的に検索」はチェックボックス
- ファイルは「読み込み」またはウィンドウへのドラッグ＆ドロップ
- トピックは左下のリストで管理
- 外観設定で「閉じるときにシステムトレイへ最小化」を切り替え可能

## モデルプロファイル（model_configs/）

`model_configs/` の各 JSON がモデル系列の挙動を定義します：

- `match_keywords`：モデルファイル名でマッチ（例：「qwen3」を含めば qwen3.json）
- `thinking.enabled / no_think_suffix`：思考抑制指示を付与するか（Qwen3 は `/no_think` を認識。R1 は認識しないため自然言語の「直接答えのみ出力」指示を設定）
- `thinking.filter_think_tags`：出力中の `<think>` タグをフィルタするか（R1/QwQ は必須 ON）
- `decision / search_queries`：AI の「検索要否判定」「検索語生成」内部呼び出しのパラメータ（R1 の判定はトークンを十分に確保しないと結論が思考ブロックに押し出されます）

優先順位：`--config 指定` > 前回 `/model` で選んで記憶されたもの > ファイル名マッチ > `default.json`。新しいモデルに設定を追加する場合は JSON をコピーして書き換えるだけです。形式は `model_configs/README.md` を参照。

## 既知の問題（隠しません）

- **検索はスクレイピング**：エンジンの仕様変更やアンチボット強化で壊れることがあります。検索不能時はモデル自身の知識で回答するため、フリーズはしません
- **規制系トピックは検索が弱い**：マルチエンジンフォールバックで緩和していますが、完璧ではありません
- **無料のグローバルエンジンはデータセンター IP でレート制限されることがある**（DuckDuckGo/SearXNG）。一般回線なら通常問題なし。無料の Tavily キーで大幅改善
- **ファイル分析はプロンプトへの直接注入**：1 ファイル 6000 文字（合計 8000 文字）まで。ベクトル検索のような高度な仕組みはなし
- **推論モデル（R1/QwQ）の思考は止められない**：思考の深さは学習で固定されており、スイッチ OFF は「出力のフィルタ + 思考しないよう依頼」まで。モデル内部では思考する可能性があり時間がかかります。本当にゼロ思考にしたい場合は Qwen3 を
- **8B 量子化モデルの実力相応**：雑談・要約・翻訳は十分。フロンティアモデルのような複雑な推論は期待しないでください
- ネット検索は数秒〜十数秒かかることがあります
- ヘッドレスブラウザの初回ダウンロードは約 340MB（中国ミラー経由）。以降は再利用

## 設定（app_config.json）

言語、検索バックエンド、プロキシ、Tavily キー、モデル記憶、コンテキスト長、GUI 設定はすべて一つの `app_config.json` に集約されています（旧バラバラのファイルは初回起動時に自動移行）。完全にリセットしたい場合はこのファイルを削除してください。

## プロジェクト構成

```
main.py            CLI エントリ
gui_main.py        GUI エントリ（PySide6）
pipeline.py        問答パイプラインのオーケストレーション（CLI と GUI が共有する唯一の run_turn）
web_stage.py       ネット判定・検索ステージ
stream.py          ストリーミング生成と思考ブロックの振り分け
llm_utils.py       プロンプト、AI 判定、検索語生成、ストリーミング、モデル読み込み
conversation.py    トピック管理と永続化
web_search.py      マルチエンジン検索 + ヘッドレスブラウザ自動ダウンロード
file_utils.py      ファイル解析
config.py          定数、モデル発見、挙動プロファイル
model_installer.py モデルワンクリックインストールの中核
win_tray.py        Windows トレイ（Win32 ネイティブ実装）
model_configs/     モデル挙動プロファイル
conversation_history/  チャット履歴（自動生成）
models/            GGUF モデル
browsers/          Chrome for Testing（初回使用時に自動ダウンロード）
logo/              アプリアイコン（マルチサイズ .ico）
```

## クレジット

- [llama.cpp](https://github.com/ggml-org/llama.cpp) と [llama-cpp-python](https://github.com/abetlen/llama-cpp-python)
- モデル：Qwen3（[QwenLM](https://github.com/QwenLM/Qwen3)）、その他任意の GGUF
- 検索エンジン：360 / Sogou / Bing / Baidu（API キーなし、スクレイピング実装）
- Chrome for Testing ミラー：[npmmirror](https://npmmirror.com)
