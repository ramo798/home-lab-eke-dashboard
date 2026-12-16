-- 直近24時間のピヨログイベントを時刻昇順で取得する。
-- quack (duckdb 2.0) のリモートカタログ経由ではクライアント側のパラメータ
-- バインドが転送されないため、{table} と {since}/{until} は呼び出し側で
-- 検証・エスケープした SQL リテラルとして埋め込む。
SELECT
    event_id,
    recorded_at,
    event_type,
    numeric_value,
    unit,
    memo,
    CAST(raw_json AS VARCHAR) AS raw_json
FROM {table}
WHERE recorded_at >= {since}
  AND recorded_at <= {until}
ORDER BY recorded_at ASC, event_id ASC
