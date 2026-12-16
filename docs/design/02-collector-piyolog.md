# 設計書 02: ピヨログデータ収集コレクター (`collectors/piyolog`)

## 1. 目的とスコープ
- ぴよログ公式の読み取り専用 API「データフィード（`https://feed.piyolog.com/v1/feed/...`）」から定期的に JSON を取得し、DuckDB (`quack`) サーバの `piyolog_events` テーブルへ冪等に保存する。
- 対象ディレクトリ・ファイル：
  - `collectors/piyolog/Dockerfile`
  - `collectors/piyolog/requirements.txt`
  - `collectors/piyolog/src/piyolog_collector/__init__.py`
  - `collectors/piyolog/src/piyolog_collector/config.py`
  - `collectors/piyolog/src/piyolog_collector/fetcher.py`
  - `collectors/piyolog/src/piyolog_collector/parser.py`
  - `collectors/piyolog/src/piyolog_collector/storage.py`
  - `collectors/piyolog/src/piyolog_collector/raw_store.py`
  - `collectors/piyolog/src/piyolog_collector/main.py`
  - `collectors/piyolog/tests/test_parser.py`
  - `collectors/piyolog/tests/test_storage.py`
- `docker-compose.yml` に `piyolog-collector` サービスを追加（または追記手順を明記）する。
  - **注意**: `docs/design/01-db-and-compose.md` と並行開発するため、`docker-compose.yml` がまだ存在しない場合は `collectors/piyolog/compose.snippet.yml` に切り出し、マージしやすい形にする。

---

## 2. ぴよログ データフィード API 仕様

### 2.1 エンドポイントとセキュリティ
- URL 形式: `https://feed.piyolog.com/v1/feed/{period}/{feed_id}/{secret}`
- 認証ヘッダーは不要だが **URL 自体にシークレットが含まれる**。
- **セキュリティ要件**:
  - `PIYOLOG_FEED_URL` は環境変数からのみ読み込む。
  - ログ出力・例外メッセージ・エラーレポートに URL 全文（特に `secret` 部分）を**絶対に出力しない**（必要ならドメインのみ表示するかマスクする）。

### 2.2 レスポンス JSON 構造例
```json
{
  "schema_version": 1,
  "generated_at": "2026-11-03T09:12:29.954Z",
  "range": {
    "from": "2026-11-02T09:12:29.954Z",
    "to": "2026-11-03T09:12:29.954Z"
  },
  "records": [
    {
      "event_id": "8a5c46f0886826fe92e729e9fedf9126",
      "datetime": "2026-11-02T10:35:00.000Z",
      "type": "Formula",
      "value": {
        "value": 60,
        "unit": "ml"
      }
    },
    {
      "event_id": "ebc59d7c0266b0f133957ab7bd073f62",
      "datetime": "2026-11-02T14:55:00.000Z",
      "type": "Poop",
      "details": {
        "amount": "normal",
        "hardness": "normal",
        "color": "yellow"
      }
    }
  ]
}
```

---

## 3. コンポーネント設計

### 3.1 環境変数 (`config.py`)
| 変数名 | 必須 | デフォルト | 説明 |
| :--- | :---: | :--- | :--- |
| `PIYOLOG_FEED_URL` | 必須 | - | データフィード URL |
| `PIYOLOG_POLL_INTERVAL_SECONDS` | 任意 | `300` | ポーリング間隔（秒）。デフォルト 5 分 |
| `QUACK_HOST` | 任意 | `db` | DuckDB `quack` サーバホスト名 |
| `QUACK_PORT` | 任意 | `9494` | DuckDB `quack` サーバポート |
| `QUACK_TOKEN` | 必須 | - | `quack` 認証トークン |
| `RUN_ONCE` | 任意 | `false` | `true` なら 1 回だけ実行して終了（デバッグ・手動実行用） |
| `PIYOLOG_RAW_DIR` | 任意 | `/raw` | API レスポンス全体の生 JSON を保存するディレクトリ（Compose では `./data/piyolog-raw:/raw` をマウント） |

### 3.2 取得処理 (`fetcher.py`)
- `httpx` を使用し、タイムアウト（例: 30 秒）と指数バックオフ付き簡易リトライ（最大 3 回、ネットワークエラー/5xx 対象）を実装する。
- エラー時に `httpx` の例外オブジェクトから URL がログ漏れしないよう、サニタイズしたエラーメッセージのみログ出力する。

### 3.3 パース・正規化 (`parser.py`)
各 `record` を以下の dataclass (`PiyologEvent`) に変換する：
- `event_id`: `record["event_id"]`（必須）
- `recorded_at`: `record["datetime"]` を UTC の `datetime` にパース
- `event_type`: `record["type"]`
- `numeric_value`: `record.get("value")` が dict かつ `"value"` が数値なら `float`、数値単体なら `float`、それ以外は `None`
- `unit`: `record.get("value")` が dict かつ `"unit"` が文字列ならその値、それ以外は `None`
- `memo`: `record.get("memo")`（文字列ならその値、なければ `None`）
- `raw_json`: `json.dumps(record, ensure_ascii=False)`

※ 将来ぴよログ側のスキーマに新フィールドが増えても落ちないように、未知のキーは無視しつつ `raw_json` に丸ごと保持する。

### 3.4 DuckDB 保存 (`storage.py`)
- 接続方法：
  ```sql
  INSTALL quack;
  LOAD quack;
  ATTACH 'quack:<QUACK_HOST>:<QUACK_PORT>' AS remote (TYPE quack, TOKEN '<QUACK_TOKEN>');
  ```
- 保存方式：
  - `event_id` をキーにした冪等な UPSERT を実行する（`INSERT INTO remote.piyolog_events (...) VALUES (...) ON CONFLICT (event_id) DO UPDATE SET ...`）。
  - バッチ単位でトランザクション処理し、挿入/更新件数をログ出力する。
- ローカルテスト用に、インメモリ DuckDB 接続を注入できるインターフェースにしておく（`quack` サーバなしでも `pytest` で UPSERT の冪等性を検証できるようにする）。

### 3.5 生データ保存 (`raw_store.py`)
- 取得した HTTP レスポンスボディ（API レスポンス全体の生 JSON）を、パース前に `PIYOLOG_RAW_DIR` 配下へ 1 取得 1 ファイル（`<UTC取得時刻>.json`）で保存する。
- トップレベルの `schema_version` / `generated_at` / `range` や、パースでスキップされる不正レコードも含めてそのまま残る。
- 一時ファイルへ書いてから `os.replace` する（不完全ファイルを残さない）。

### 3.6 メインループ (`main.py`)
- 起動時に 1 回実行し、以降は `PIYOLOG_POLL_INTERVAL_SECONDS` ごとに繰り返す。
- 1 回の取得・保存で失敗してもプロセス全体はクラッシュさせず、エラーログを出して次回インターバルでリトライする。
- `SIGTERM` / `SIGINT` を受けたらスリープを即座に中断して正常終了する。
- `RUN_ONCE=true` の場合は 1 回実行後に終了する。

---

## 4. Docker 構成
- ベースイメージ: `python:3.12-slim`
- 依存: `duckdb`, `httpx`（テスト用に `pytest`）
- ビルド時に `duckdb` の `quack` 拡張を事前インストールしておく。
- `docker-compose.yml`（または `collectors/piyolog/compose.snippet.yml`）のサービス名: `piyolog-collector`
  - `depends_on: { db: { condition: service_healthy } }`
  - `restart: unless-stopped`
  - `env_file: .env`
  - `networks: [home-lab-net]`

---

## 5. 受け入れ基準 (Done の定義)
1. `pytest` で以下がすべて通ること：
   - `Formula` / `Poop` / `Sleep` / `BreastFeeding` / 未知フィールド混在のモック JSON が正しくパースされること。
   - 同じ `event_id` を 2 回保存してもレコードが重複せず、変更があったフィールドが更新されること（冪等性）。
   - ログ出力・エラーハンドリングで `PIYOLOG_FEED_URL` のシークレット部分が露出しないこと。
2. `RUN_ONCE=true` で起動した際に、`db` コンテナ（`quack`）へ接続して `piyolog_events` にレコードが書き込まれること。
3. コンテナビルド（`docker build ./collectors/piyolog`）が通ること。
