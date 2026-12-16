-- Idempotent schema initialization for the DuckDB (quack) server.
-- Executed on every startup of db/server.py; safe to run repeatedly.

-- ---------------------------------------------------------------------------
-- piyolog_events : ピヨログ (https://piyolog.com) official data-feed events.
--   Common columns are extracted for querying; the full record JSON is kept
--   in raw_json so unknown event types / fields are never lost.
-- ---------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------
-- sensor_readings : ESP32-S3 経由で受信する BLE 温湿度計データ。
--   Used from Phase 2 (collectors/sensor-ingest); defined up front so the
--   quack server exposes a stable schema from day one.
-- ---------------------------------------------------------------------------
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
