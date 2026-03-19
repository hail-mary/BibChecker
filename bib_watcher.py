"""
BibTeX Watcher - 監視型マルチエージェントシステム
=================================================
Agent 1: Watcher    - ファイルシステム監視・エントリ抽出
Agent 2: AT-Checker - BibTeXキー命名規則・ATエラー検証
Agent 3: Refiner    - 修正案生成・メインファイルへの統合
"""

import os
import re
import time
import json
import hashlib
import logging
import threading
from google import genai
from google.genai import types
from pathlib import Path
from difflib import SequenceMatcher
from datetime import datetime
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# ─────────────────────────────────────────────
# ログ設定
# ─────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("BibWatcher")

# ─────────────────────────────────────────────
# BibTeX パーサユーティリティ
# ─────────────────────────────────────────────

def parse_bib_entries(text: str) -> list[dict]:
    """
    .bibファイルのテキストから全エントリを抽出してリストで返す。
    各要素: {"type": str, "key": str, "fields": dict, "raw": str}
    """
    entries = []
    # @type{key, ... } ブロックを抽出（ネストした中括弧対応）
    pattern = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
    pos = 0
    while pos < len(text):
        m = pattern.search(text, pos)
        if not m:
            break
        entry_type = m.group(1).lower()
        key = m.group(2).strip()
        start = m.start()
        # 対応する閉じ括弧を探す
        depth = 0
        i = m.start()
        end = len(text)
        for i, ch in enumerate(text[m.start():], start=m.start()):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        raw = text[start:end]
        fields = parse_fields(raw)
        entries.append({"type": entry_type, "key": key, "fields": fields, "raw": raw})
        pos = end
    return entries


def parse_fields(entry_raw: str) -> dict:
    """エントリ内のフィールドを {name: value} dictで返す。"""
    fields = {}
    # 先頭の @type{key, を除去
    body_match = re.match(r"@\w+\s*\{[^,]+,\s*", entry_raw, re.DOTALL)
    if not body_match:
        return fields
    body = entry_raw[body_match.end():]

    # フィールド行を順に解析
    field_pattern = re.compile(
        r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))",
        re.DOTALL,
    )
    for m in field_pattern.finditer(body):
        name = m.group(1).lower()
        value = m.group(2) or m.group(3) or m.group(4) or ""
        fields[name] = value.strip()
    return fields


def build_key(author: str, year: str, title: str) -> str:
    """
    [Author][Year][FirstWord] 形式のBibTeXキーを生成する。
    """
    # 著者: 最初の著者の苗字
    author_clean = re.split(r"\s+and\s+", author, flags=re.IGNORECASE)[0]
    last_name = author_clean.split(",")[0].strip() if "," in author_clean else author_clean.split()[-1]
    last_name = re.sub(r"[^A-Za-z]", "", last_name)

    # 年
    year_clean = re.sub(r"[^0-9]", "", year)[:4]

    # タイトルの最初の意味のある単語（冠詞・前置詞を除く）
    stop = {"a", "an", "the", "of", "in", "on", "for", "and", "with", "to", "is", "are"}
    words = re.findall(r"[A-Za-z]+", title)
    first_word = next((w for w in words if w.lower() not in stop), words[0] if words else "Unknown")
    first_word = first_word.capitalize()

    return f"{last_name}{year_clean}{first_word}"


def entries_to_bib(entries: list[dict]) -> str:
    """エントリリストを.bibテキストに再シリアライズする。"""
    lines = []
    for e in entries:
        field_lines = []
        for k, v in e["fields"].items():
            field_lines.append(f"  {k} = {{{v}}}")
        body = ",\n".join(field_lines)
        lines.append(f"@{e['type']}{{{e['key']},\n{body}\n}}")
    return "\n\n".join(lines) + "\n"


def title_similarity(t1: str, t2: str) -> float:
    return SequenceMatcher(None, t1.lower(), t2.lower()).ratio()


# ─────────────────────────────────────────────
# Agent 2: AT-Checker（Claude APIでシステムプロンプト組み込み）
# ─────────────────────────────────────────────

AT_CHECKER_SYSTEM = """You are AT-Checker, a strict BibTeX quality assurance agent.

## Your role
Analyze BibTeX entries and return a structured JSON report identifying all AT errors.

## AT Error Standards

### AT-1: Key naming convention
All BibTeX keys MUST follow the format: [AuthorLastName][Year][FirstSignificantWord]
Example: Smith2023Attention, LeCun2021Deep
Flag any key that does NOT match this pattern.

### AT-2: Missing required fields
Every entry MUST have:
- `author` field (non-empty)
- `year` field (4-digit number)
- `title` field (non-empty)
Flag entries missing any of these.

### AT-3: Duplicate keys
Identify any duplicate BibTeX keys across the provided entries.

### AT-4: ArXiv/Journal deduplication candidates
If two entries have titles with >80% similarity, flag them as merge candidates.
(One may be the arXiv preprint, the other the published version.)

## Output format
Respond ONLY with valid JSON (no markdown fences), in this exact structure:
{
  "at1_key_violations": [
    {"key": "...", "reason": "...", "suggested_key": "..."}
  ],
  "at2_missing_fields": [
    {"key": "...", "missing": ["author", "year"]}
  ],
  "at3_duplicates": [
    {"keys": ["key1", "key2"]}
  ],
  "at4_merge_candidates": [
    {"key1": "...", "key2": "...", "similarity": 0.95, "reason": "..."}
  ]
}
"""


def run_at_checker(entries: list[dict]) -> dict:
    """
    AT-CheckerエージェントをGemini APIで実行する（無料枠対応）。
    エントリのJSONをユーザーメッセージとして送り、構造化レポートを受け取る。
    """
    # GEMINI_API_KEY 環境変数から自動読み込み
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        log.error("  [AT-Checker] 環境変数 GEMINI_API_KEY が設定されていません。")
        return {}

    client = genai.Client(api_key=api_key)

    entries_json = json.dumps(
        [{"key": e["key"], "type": e["type"], "fields": e["fields"]} for e in entries],
        ensure_ascii=False,
        indent=2,
    )

    log.info("  [AT-Checker] Geminiにエントリを送信中...")
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents="Please analyze the following BibTeX entries for AT errors:\n\n" + entries_json,
        config=types.GenerateContentConfig(
            system_instruction=AT_CHECKER_SYSTEM,
            max_output_tokens=8192,
            temperature=0.0,
        ),
    )
    # レスポンスが複数パートに分かれている場合も結合して取得
    raw = "".join(
        part.text for part in response.candidates[0].content.parts
        if hasattr(part, "text")
    ).strip()

    # コードフェンスが付いていた場合に除去
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        log.error(f"  [AT-Checker] JSONパースエラー: {exc}\n  生レスポンス: {raw[:300]}")
        return {}


# ─────────────────────────────────────────────
# Agent 3: Refiner（修正実行役）
# ─────────────────────────────────────────────

def run_refiner(entries: list[dict], report: dict, main_bib_path: Path) -> list[dict]:
    """
    AT-Checkerのレポートに基づき、エントリを修正する。
    修正後のエントリリストを返す（メインファイルにも書き込む）。
    """
    log.info("  [Refiner] 修正処理を開始します...")

    # AT-1: キーの命名規則違反を修正
    key_remap = {}
    for violation in report.get("at1_key_violations", []):
        old_key = violation["key"]
        new_key = violation.get("suggested_key", old_key)
        if old_key != new_key:
            key_remap[old_key] = new_key
            log.info(f"    [Refiner] キー変更: {old_key} → {new_key}")

    for e in entries:
        if e["key"] in key_remap:
            e["key"] = key_remap[e["key"]]

    # AT-3: 重複キーの解消 (_a, _b ... を付与)
    seen_keys: dict[str, int] = {}
    for e in entries:
        base = e["key"]
        if base in seen_keys:
            seen_keys[base] += 1
            suffix = chr(ord("a") + seen_keys[base] - 1)
            new_key = f"{base}_{suffix}"
            log.info(f"    [Refiner] 重複解消: {base} → {new_key}")
            e["key"] = new_key
        else:
            seen_keys[base] = 1

    # AT-4: 名寄せ候補を表示（修正はせず警告のみ）
    for candidate in report.get("at4_merge_candidates", []):
        sim = candidate.get("similarity", 0)
        print(
            f"\n  ⚠️  [Refiner] 名寄せ候補: '{candidate['key1']}' と '{candidate['key2']}'"
            f" (類似度: {sim:.0%})\n     → {candidate.get('reason', 'タイトルが類似しています')}"
        )

    # メインファイルに統合
    _merge_into_main(entries, main_bib_path)

    log.info("  [Refiner] 修正完了。")
    return entries


def _merge_into_main(new_entries: list[dict], main_path: Path):
    """新エントリをメイン.bibファイルにマージ（既存キーは上書き）。"""
    existing: list[dict] = []
    if main_path.exists():
        existing = parse_bib_entries(main_path.read_text(encoding="utf-8"))

    existing_keys = {e["key"]: i for i, e in enumerate(existing)}
    for ne in new_entries:
        if ne["key"] in existing_keys:
            idx = existing_keys[ne["key"]]
            existing[idx] = ne
            log.info(f"    [Refiner] 既存エントリを更新: {ne['key']}")
        else:
            existing.append(ne)
            log.info(f"    [Refiner] 新エントリを追加: {ne['key']}")

    main_path.write_text(entries_to_bib(existing), encoding="utf-8")
    log.info(f"    [Refiner] メインファイルを保存: {main_path}")


# ─────────────────────────────────────────────
# Agent 1: Watcher（監視役）
# ─────────────────────────────────────────────

class BibEventHandler(FileSystemEventHandler):
    """
    .bibファイルの追加・変更を検知して、AT-Checker → Refiner を起動する。
    デバウンス処理により、短時間の重複イベントを必ず1回にまとめる。
    """

    DEBOUNCE_SECONDS = 2.5

    def __init__(self, watch_dir: Path, main_bib: Path):
        super().__init__()
        self.watch_dir = watch_dir
        self.main_bib = main_bib
        self._lock = threading.Lock()
        self._pending: dict[str, threading.Timer] = {}
        self._processing: set[str] = set()
        self._file_hashes: dict[str, str] = {}

    def _file_hash(self, path: str) -> str:
        try:
            return hashlib.md5(Path(path).read_bytes()).hexdigest()
        except Exception:
            return ""

    def _schedule(self, path: str):
        """イベント発生のたびにタイマーをリセット。DEBOUNCE_SECONDS後に1回だけ実行。"""
        with self._lock:
            # 処理中のファイルは新たにスケジュールしない
            if path in self._processing:
                return
            # 既存タイマーをキャンセルして再スタート
            existing = self._pending.pop(path, None)
            if existing is not None:
                existing.cancel()
            t = threading.Timer(self.DEBOUNCE_SECONDS, self._fire, args=(path,))
            self._pending[path] = t
            t.start()

    def _fire(self, path: str):
        """デバウンス完了後に呼ばれる。重複実行ガードを設けてから処理する。"""
        with self._lock:
            self._pending.pop(path, None)
            if path in self._processing:
                return
            new_hash = self._file_hash(path)
            if self._file_hashes.get(path) == new_hash:
                return
            self._file_hashes[path] = new_hash
            self._processing.add(path)
        try:
            self._handle(path, "検知")
        finally:
            with self._lock:
                self._processing.discard(path)

    def on_created(self, event):
        if not event.is_directory and event.src_path.endswith(".bib"):
            self._schedule(event.src_path)

    def on_modified(self, event):
        if not event.is_directory and event.src_path.endswith(".bib"):
            self._schedule(event.src_path)

    @staticmethod
    def _wait_for_file(path: Path, timeout: float = 10.0, interval: float = 0.3) -> bool:
        """
        Windowsでファイルが完全に書き込まれるまで待機する。
        ファイルを排他オープンできれば書き込み完了と判断する。
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with open(path, "r", encoding="utf-8"):
                    return True
            except (PermissionError, OSError):
                time.sleep(interval)
        return False

    def _handle(self, path: str, action: str):
        bib_path = Path(path).resolve()
        # メインファイル自体の変更は無限ループを防ぐためスキップ
        if bib_path == self.main_bib.resolve():
            return
        # Windowsでコピー中のファイルにアクセスしないよう待機
        if not self._wait_for_file(bib_path):
            log.error(f"  [Watcher] ファイルへのアクセスがタイムアウトしました: {bib_path.name}")
            return

        print(f"\n{'='*60}")
        print(f"  📂 [{action}検知] {bib_path.name}  ({datetime.now().strftime('%H:%M:%S')})")
        print(f"{'='*60}")

        # ── Agent 1: エントリ抽出 ──────────────────
        log.info("  [Watcher] .bibエントリを抽出中...")
        try:
            text = bib_path.read_text(encoding="utf-8")
        except PermissionError:
            log.error(f"  [Watcher] ファイルを読み込めませんでした（権限エラー）: {bib_path.name}")
            return
        entries = parse_bib_entries(text)
        if not entries:
            log.warning("  [Watcher] エントリが見つかりませんでした。")
            return
        log.info(f"  [Watcher] {len(entries)} 件のエントリを検出。")

        # AT-2: 欠落フィールド警告を事前表示
        for e in entries:
            missing = [f for f in ("author", "year", "title") if not e["fields"].get(f)]
            if missing:
                print(f"\n  ⚠️  [Watcher] 欠落フィールド: キー='{e['key']}' → {missing}")

        # ── Agent 2: AT-Checker ────────────────────
        report = run_at_checker(entries)
        if not report:
            log.error("  [AT-Checker] レポート取得に失敗しました。処理を中断します。")
            return

        _print_report(report)

        # ── Agent 3: Refiner ──────────────────────
        run_refiner(entries, report, self.main_bib)
        print(f"\n  ✅ 処理完了: {bib_path.name}\n")


def _print_report(report: dict):
    """AT-Checkerレポートをターミナルに整形表示する。"""
    print("\n  ── AT-Checker レポート ──────────────────────────────")
    v1 = report.get("at1_key_violations", [])
    v2 = report.get("at2_missing_fields", [])
    v3 = report.get("at3_duplicates", [])
    v4 = report.get("at4_merge_candidates", [])

    if v1:
        print(f"  [AT-1] キー命名違反: {len(v1)} 件")
        for v in v1:
            print(f"    • {v['key']} → {v.get('suggested_key','?')}  ({v.get('reason','')})")
    if v2:
        print(f"  [AT-2] 必須フィールド欠落: {len(v2)} 件")
        for v in v2:
            print(f"    • {v['key']}  欠落: {v.get('missing', [])}")
    if v3:
        print(f"  [AT-3] 重複キー: {len(v3)} 件")
        for v in v3:
            print(f"    • {v.get('keys', [])}")
    if v4:
        print(f"  [AT-4] 名寄せ候補: {len(v4)} 件")
        for v in v4:
            print(f"    • {v['key1']} ↔ {v['key2']}  (類似度: {v.get('similarity',0):.0%})")
    if not any([v1, v2, v3, v4]):
        print("  ✓ ATエラーは検出されませんでした。")
    print("  ──────────────────────────────────────────────────────")


# ─────────────────────────────────────────────
# エントリポイント
# ─────────────────────────────────────────────

def main():
    import argparse

    parser = argparse.ArgumentParser(description="BibTeX Watcher - 監視型マルチエージェント")
    parser.add_argument("watch_dir", nargs="?", default="refs", help="監視するディレクトリ (デフォルト: refs/)")
    parser.add_argument("--main", default="main.bib", help="統合先のメイン.bibファイル (デフォルト: main.bib)")
    args = parser.parse_args()

    watch_dir = Path(args.watch_dir).resolve()
    main_bib = Path(args.main).resolve()

    watch_dir.mkdir(parents=True, exist_ok=True)
    if not main_bib.exists():
        main_bib.write_text("", encoding="utf-8")
        log.info(f"メインファイルを作成しました: {main_bib}")

    print(f"""
╔══════════════════════════════════════════════════════╗
║       BibTeX Watcher  -  監視型マルチエージェント         ║
╠══════════════════════════════════════════════════════╣
║  監視ディレクトリ : {str(watch_dir):<35}║
║  メインファイル   : {str(main_bib):<35}║
╚══════════════════════════════════════════════════════╝
  Ctrl+C で停止
""")

    event_handler = BibEventHandler(watch_dir, main_bib)
    observer = Observer()
    observer.schedule(event_handler, str(watch_dir), recursive=True)
    observer.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n\n  🛑 監視を停止しました。")
        observer.stop()
    observer.join()


if __name__ == "__main__":
    main()
