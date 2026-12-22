-- 直近 12 時間の温湿度計測値を計測器別・時刻昇順で取得する。
-- quack (duckdb 2.0) のリモートカタログ経由ではクライアント側のパラメータ
-- バインドが転送されないため、{table} と {since}/{until} は呼び出し側で
-- 検証・エスケープした SQL リテラルとして埋め込む（UTC で比較）。
SELECT
    recorded_at,
    device_id,
    temperature_c,
    humidity_pct
FROM {table}
WHERE recorded_at >= {since}
  AND recorded_at <= {until}
ORDER BY device_id ASC, recorded_at ASC
