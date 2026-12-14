# 設計書 01: DuckDB (`quack`) サーバ & Docker Compose ベース

## 1. 目的とスコープ
- DuckDB の公式クライアント・サーバ拡張 `quack` を使い、複数コンテナから同時読み書きできるデータ基盤 `db` サービスを構築する。
- Proxmox LXC + Docker Compose 運用を見据えた `docker-compose.yml` のベースを作成する。
- 対象ディレクトリ・ファイル：
  - `db/Dockerfile`
  - `db/requirements.txt`
  - `db/server.py`
  - `db/init.sql`
  - `docker-compose.yml`

---

## 2. アーキテクチャ & 技術仕様

### 2.1 DuckDB `quack` サーバ常駐方式
- DuckDB の `CALL quack_serve(...)` はセッション内で非同期サーバスレッドを起動するが、スクリプト終了と同時にプロセスも終了してしまう。
- そのため Python（`python:3.12-slim`）の薄いラッパー `db/server.py` で以下を実行する：
  1. 環境変数を読み込み（`QUACK_HOST`, `QUACK_PORT`, `QUACK_TOKEN`, `DUCKDB_PATH`）。
     - `QUACK_TOKEN` が未設定または4文字未満の場合は起動エラーで終了する。
  2. `duckdb.connect(DUCKDB_PATH)` で永続 DB ファイル（`/data/warehouse.duckdb`）を開く。
  3. `INSTALL quack; LOAD quack;` を実行する（Docker ビルド時にも事前インストールしておき起動を高速化）。
  4. `db/init.sql` を読み込んで実行し、テーブル・VIEW を冪等（`CREATE TABLE IF NOT EXISTS`）に初期化する。
  5. 以下を実行して外部コンテナからの接続を受け付ける：
     ```sql
     CALL quack_serve(
         'quack:0.0.0.0:9494',
         token = '<QUACK_TOKEN>',
         allow_other_hostname => true
     );
     ```
     ※ ポートは `QUACK_PORT`（デフォルト `9494`）を使用。
  6. `SIGTERM` / `SIGINT` をハンドリングし、シグナル受信までは `threading.Event().wait()` で待機。終了時は `CALL quack_stop(...)` と `conn.close()` で安全にチェックポイント＆クローズする。

### 2.2 ヘルスチェック
- Docker Compose の `healthcheck` で、コンテナ内から Python ワンライナー（または `db/healthcheck.py`）を使い、`quack` 経由で `SELECT 1` が通ることを確認する。
- これにより、後続の `piyolog-collector` や `sensor-ingest` が `depends_on: { db: { condition: service_healthy } }` で安全に起動待ちできる。

---

## 3. データベーススキーマ (`db/init.sql`)

### 3.1 `piyolog_events` テーブル（ピヨログ記録）
ピヨログ公式データフィードのイベントを格納する。未知のイベント種別や詳細フィールドを失わないよう、共通カラム＋`raw_json` で保持する。

```sql
CREATE TABLE IF NOT EXISTS piyolog_events (
    event_id      VARCHAR PRIMARY KEY,        -- ぴよログの固有イベントID
    recorded_at   TIMESTAMPTZ NOT NULL,       -- イベント発生日時 (UTC)
    event_type    VARCHAR NOT NULL,           -- Formula, BreastFeeding, Sleep, WakeUp, Pee, Poop, Weight 等
    numeric_value DOUBLE,                     -- ミルク量(ml)や体重など数値がある場合
    unit          VARCHAR,                    -- ml, min, g 等
    memo          VARCHAR,                    -- メモがある場合
    raw_json      JSON NOT NULL,              -- 元の record JSON 全体
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
);
```

### 3.2 `sensor_readings` テーブル（ESP32-S3 経由の BLE 温湿度データ）
Phase 2 以降の `collectors/sensor-ingest` で使用するテーブルも先に定義しておく。

```sql
CREATE TABLE IF NOT EXISTS sensor_readings (
    recorded_at   TIMESTAMPTZ NOT NULL,       -- 計測日時 (UTC)
    device_id     VARCHAR NOT NULL,           -- BLE MAC アドレスや部屋名などの識別子
    temperature_c DOUBLE,                     -- 温度 (℃)
    humidity_pct  DOUBLE,                     -- 相対湿度 (%)
    battery_pct   DOUBLE,                     -- バッテリー残量 (%)
    rssi          INTEGER,                    -- 電波強度 (dBm)
    raw_json      JSON,                       -- 任意の追加ペイロード
    received_at   TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (device_id, recorded_at)
);
```

---

## 4. Docker / Docker Compose 構成

### 4.1 `db/Dockerfile`
- ベースイメージ: `python:3.12-slim`
- `duckdb`（`quack` 拡張対応の最新版）をインストール
- ビルド時に `python -c "import duckdb; duckdb.sql('INSTALL quack;')"` で拡張をキャッシュ（オフライン起動耐性）
- `/data` ディレクトリを用意し、`CMD ["python", "-u", "server.py"]` で起動

### 4.2 `docker-compose.yml`（ベース）
- サービス `db` を定義：
  - `build: ./db`
  - `restart: unless-stopped`
  - `env_file: .env`
  - `environment`:
    - `DUCKDB_PATH=/data/warehouse.duckdb`
    - `QUACK_PORT=${QUACK_PORT:-9494}`
    - `QUACK_TOKEN=${QUACK_TOKEN}`
  - `volumes`:
    - `./data:/data`
  - `ports`:
    - `127.0.0.1:${QUACK_PORT:-9494}:${QUACK_PORT:-9494}`（ローカルデバッグ用。LAN公開不要ならループバック限定）
  - `healthcheck`:
    - `interval: 10s`, `timeout: 5s`, `retries: 5`, `start_period: 10s`
- 共通ネットワーク `home-lab-net` を定義しておく。

---

## 5. 受け入れ基準 (Done の定義)
1. `.env`（`.env.example` のコピー）を用意して `docker compose up -d --build db` で `db` コンテナが `healthy` になること。
2. 別プロセス（コンテナ内またはローカル Python）から `ATTACH 'quack:localhost:9494' AS remote (TYPE quack, TOKEN '<QUACK_TOKEN>')` で接続し、`SHOW TABLES FROM remote;` で `piyolog_events` と `sensor_readings` が見えること。
3. テストレコードを `INSERT` して `docker compose restart db` した後もデータが `/data/warehouse.duckdb` に永続化されていること。
4. `docker compose down` 時にエラーなくグレースフルに終了すること。
