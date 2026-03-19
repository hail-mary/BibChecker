# BibChecker

**BibTeX ファイルを自動監視し、命名規則・重複・欠落フィールドを AI で検出・修正する監視型マルチエージェントシステム。**

論文管理で起きがちな `.bib` ファイルの乱れ（キー命名の揺れ・重複・フィールド欠落・arXiv と出版版の重複登録）を、ファイルを保存した瞬間に自動で検出・修正します。

---

## 目次

- [できること](#できること)
- [システム構成](#システム構成)
- [ATエラー仕様](#atエラー仕様)
- [必要環境](#必要環境)
- [セットアップ](#セットアップ)
  - [Windows](#windows)
  - [Linux / macOS](#linux--macos)
- [起動方法](#起動方法)
- [動作確認（テスト）](#動作確認テスト)
- [ディレクトリ構成](#ディレクトリ構成)
- [出力例](#出力例)
- [注意事項](#注意事項)

---

## できること

| 機能 | 詳細 |
|---|---|
| **リアルタイム監視** | 指定フォルダへの `.bib` ファイルの追加・更新を即座に検知 |
| **キー命名の自動修正** | `[AuthorLastName][Year][FirstWord]` 形式に統一（例: `Smith2023Attention`） |
| **重複キーの自動解消** | 同じキーが複数存在する場合、末尾に `_a`, `_b` を付与して一意化 |
| **欠落フィールドの警告** | `author` / `year` / `title` が抜けているエントリをターミナルに警告表示 |
| **名寄せ候補の提示** | タイトルが80%以上類似するエントリ（arXiv版と出版版など）をマージ候補として表示 |
| **メインファイルへの統合** | 修正済みエントリを `main.bib` に自動マージ（既存キーは上書き、新規は追記） |

---

## システム構成

3つのエージェントがパイプライン状に連携して動作します。

```
監視フォルダ (.bib ファイルを追加・保存)
        │
        ▼
┌───────────────────────────────────┐
│  Agent 1: Watcher（監視役）        │
│  watchdog でファイル変更を検知      │
│  デバウンス処理で重複イベントを抑制  │
│  .bib エントリをパースして抽出      │
└──────────────┬────────────────────┘
               │ エントリリスト (JSON)
               ▼
┌───────────────────────────────────┐
│  Agent 2: AT-Checker（検証役）     │
│  Gemini API (gemini-2.5-flash)    │
│  ATエラー基準をシステムプロンプトに  │
│  組み込み、構造化JSONで結果を返す   │
└──────────────┬────────────────────┘
               │ ATエラーレポート (JSON)
               ▼
┌───────────────────────────────────┐
│  Agent 3: Refiner（修正実行役）    │
│  キー命名を自動修正 (AT-1)         │
│  重複キーを _a/_b で一意化 (AT-3)  │
│  名寄せ候補を警告表示 (AT-4)       │
│  main.bib に整合性を保ちながら統合  │
└───────────────────────────────────┘
```

---

## ATエラー仕様

Agent 2 (AT-Checker) が検出・報告する4種類のエラーです。

| エラーID | 名称 | 検出内容 | 対応 |
|---|---|---|---|
| **AT-1** | キー命名規則違反 | `[AuthorLastName][Year][FirstWord]` 形式でないキー | Refiner が自動修正 |
| **AT-2** | 必須フィールド欠落 | `author` / `year` / `title` のいずれかが空または存在しない | ターミナルに警告表示（手動修正） |
| **AT-3** | 重複キー | 同一キーが複数のエントリに存在する | `_a`, `_b`... を付与して自動一意化 |
| **AT-4** | 名寄せ候補 | タイトル類似度80%超のエントリペア（arXiv版と出版版など） | マージ候補としてターミナルに表示（手動判断） |

> **AT-2・AT-4 は自動修正しません。** 誤削除を防ぐため、警告表示にとどめ人間が判断します。

---

## 必要環境

- Python 3.10 以上
- [Google AI Studio](https://aistudio.google.com/apikey) の API キー（無料）
  - 使用モデル: `gemini-2.5-flash`（無料枠: 1日1,500リクエスト）

---

## セットアップ

### Windows

#### 1. リポジトリをクローン

```powershell
git clone https://github.com/<your-username>/BibChecker.git
cd BibChecker
```

#### 2. 仮想環境の作成と有効化

```powershell
python -m venv .venv

# コマンドプロンプトの場合
.venv\Scripts\activate

# PowerShell の場合
.venv\Scripts\Activate.ps1
```

> PowerShell で `スクリプトの実行が無効` と表示された場合:
> ```powershell
> Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
> ```

#### 3. 依存ライブラリのインストール

```powershell
pip install -r requirements.txt
```

#### 4. Gemini API キーの設定

[Google AI Studio](https://aistudio.google.com/apikey) でプロジェクト専用の API キーを作成し、設定します。

**一時設定（ターミナルを閉じると消える）:**

```powershell
# PowerShell
$env:GEMINI_API_KEY="AIza..."

# コマンドプロンプト
set GEMINI_API_KEY=AIza...
```

**永続設定（推奨）:**

```powershell
[System.Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "AIza...", "User")
```

設定後はターミナルを再起動すると反映されます。

---

### Linux / macOS

#### 1. リポジトリをクローン

```bash
git clone https://github.com/<your-username>/BibChecker.git
cd BibChecker
```

#### 2. 仮想環境の作成と有効化

```bash
python3 -m venv .venv
source .venv/bin/activate
```

#### 3. 依存ライブラリのインストール

```bash
pip install -r requirements.txt
```

#### 4. Gemini API キーの設定

**一時設定:**

```bash
export GEMINI_API_KEY="AIza..."
```

**永続設定（推奨）:**

`~/.bashrc` または `~/.zshrc` に追記します。

```bash
echo 'export GEMINI_API_KEY="AIza..."' >> ~/.bashrc
source ~/.bashrc
```

---

## 起動方法

```bash
# デフォルト: refs/ を監視し、修正済みエントリを main.bib に統合
python bib_watcher.py

# 監視フォルダとメインファイルを明示的に指定する場合
python bib_watcher.py my_papers/ --main references.bib
```

起動後は `refs/` フォルダに `.bib` ファイルを追加・保存するだけで自動処理が始まります。停止は `Ctrl+C` です。

---

## 動作確認（テスト）

ターミナルを2つ開いて確認します。

**ターミナル 1（ウォッチャー起動）:**

```bash
python bib_watcher.py
```

**ターミナル 2（テスト用ファイルを投入）:**

```bash
# Linux / macOS
cp refs/sample.bib refs/test_new.bib

# Windows PowerShell
Copy-Item refs\sample.bib refs\test_new.bib

# Windows コマンドプロンプト
copy refs\sample.bib refs\test_new.bib
```

`sample.bib` には AT-1〜4 のエラーがすべて意図的に含まれており、一通りの動作確認ができます。処理後は `main.bib` に修正済みエントリが書き込まれます。

---

## ディレクトリ構成

```
BibChecker/
├── bib_watcher.py     # メインプログラム（全エージェント含む）
├── requirements.txt   # 依存ライブラリ
├── README.md
├── refs/              # 監視対象フォルダ（ここに .bib を追加する）
│   └── sample.bib     # テスト用サンプル（ATエラーを意図的に含む）
└── main.bib           # 統合先メインファイル（自動生成）
```

---

## 出力例

```
============================================================
  📂 [検知] new_papers.bib  (18:08:14)
============================================================
[INFO]   [Watcher] 5 件のエントリを検出。
  ⚠️  [Watcher] 欠落フィールド: キー='no_year_entry' → ['year']
[INFO]   [AT-Checker] Geminiにエントリを送信中...

  ── AT-Checker レポート ──────────────────────────────
  [AT-1] キー命名違反: 3 件
    • vaswani2017      → Vaswani2017Attention
    • attention_arxiv  → Vaswani2017Attention
    • badkey           → LeCun2015Deep
  [AT-2] 必須フィールド欠落: 1 件
    • no_year_entry  欠落: ['year']
  [AT-3] 重複キー: 1 件
    • ['vaswani2017', 'vaswani2017']
  [AT-4] 名寄せ候補: 1 件
    • vaswani2017 ↔ attention_arxiv  (類似度: 100%)
  ──────────────────────────────────────────────────────

  ⚠️  [Refiner] 名寄せ候補: 'vaswani2017' と 'attention_arxiv' (類似度: 100%)
[INFO]   [Refiner] 修正完了。

  ✅ 処理完了: new_papers.bib
```

---

## 注意事項

**APIキーの管理**

API キーは環境変数で管理し、コードに直接書かないでください。`.gitignore` に以下を追加することを推奨します。

```gitignore
.venv/
.env
main.bib
```

**AT-2・AT-4 は手動対応が必要です**

欠落フィールドの補完と名寄せ（arXiv/出版版のマージ）は自動修正されません。ターミナルの警告を確認し、手動で `.bib` ファイルを編集してください。

**Gemini API の無料枠について**

`gemini-2.5-flash` の無料枠は 1日あたり 1,500 リクエストです。通常の論文管理用途では十分ですが、大量のファイルを一度に投入する場合はご注意ください。レート制限に達した場合、しばらく待ってから再試行してください。

**`main.bib` の上書きに注意**

Refiner は既存のキーを上書きします。重要なファイルは事前にバックアップするか、`main.bib` を `.gitignore` から外してバージョン管理することを推奨します。
