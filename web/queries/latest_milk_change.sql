-- 「ミルトン」（粉ミルクの交換 = Custom1）の最新記録時刻を 1 件取得する。
-- 24 時間より古い交換でも表示できるよう、期間で絞らず最新の recorded_at を返す。
-- 記録がなければ NULL を返し、呼び出し側で「記録なし」へフォールバックする。
SELECT
    max(recorded_at) AS last_recorded_at
FROM {table}
WHERE event_type = 'Custom1'
