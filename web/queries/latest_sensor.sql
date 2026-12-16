-- 最新の温湿度センサー計測値を 1 件取得する。
-- sensor_readings が空/未作成の場合は呼び出し側で仮データへフォールバックする。
SELECT
    recorded_at,
    device_id,
    temperature_c,
    humidity_pct
FROM {table}
ORDER BY recorded_at DESC
LIMIT 1
