"""データ取得・集計・タイムライン構築・フォールバックのテスト。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import duckdb

from conftest import insert_event, insert_sensor
from kindle_web.dashboard import (
    DashboardRepository,
    build_dashboard_data,
    format_elapsed,
    load_dashboard_data,
)

NOW = datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc)  # JST 2026-12-16 16:30 (水)


def _jst(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc) - timedelta(
        hours=9
    )


def test_load_dashboard_data_with_in_memory_db(web_config, memory_conn):
    # 24h より古いイベントは除外される
    insert_event(memory_conn, "old", NOW - timedelta(hours=25), "Formula", numeric_value=999, unit="ml")
    # 前日 JST 20:00 のミルク（24h 内だが「今日」ではない）
    insert_event(memory_conn, "y-f", _jst(2026, 12, 15, 20, 0), "Formula", numeric_value=100, unit="ml")
    insert_event(memory_conn, "y-p", _jst(2026, 12, 15, 21, 0), "Pee")
    # 睡眠ペア 02:00-03:30
    insert_event(memory_conn, "s1", _jst(2026, 12, 16, 2, 0), "Sleep")
    insert_event(memory_conn, "w1", _jst(2026, 12, 16, 3, 30), "WakeUp")
    # 今日のミルク・おむつ
    insert_event(
        memory_conn,
        "f1",
        _jst(2026, 12, 16, 8, 0),
        "Formula",
        numeric_value=120,
        unit="ml",
        memo="よく飲む",
    )
    insert_event(
        memory_conn,
        "poop1",
        _jst(2026, 12, 16, 9, 15),
        "Poop",
        raw={
            "event_id": "poop1",
            "type": "Poop",
            "details": {"amount": "normal", "hardness": "soft", "color": "yellow"},
        },
    )
    insert_event(memory_conn, "pee1", _jst(2026, 12, 16, 10, 0), "Pee")
    insert_event(memory_conn, "f2", _jst(2026, 12, 16, 11, 0), "Formula", numeric_value=140, unit="ml")
    insert_event(memory_conn, "bf1", _jst(2026, 12, 16, 15, 0), "BreastFeeding")
    insert_event(
        memory_conn,
        "unk1",
        _jst(2026, 12, 16, 15, 30),
        "UnknownFutureType",
        numeric_value=42,
        unit="g",
        memo="メモ",
        raw={"event_id": "unk1", "type": "UnknownFutureType", "extra": "value"},
    )
    # 対応する WakeUp がない Sleep（就寝中）
    insert_event(memory_conn, "s2", _jst(2026, 12, 16, 15, 50), "Sleep")

    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)

    assert data.error_message is None
    assert data.is_empty is False
    assert data.date_label == "12月16日"
    assert data.weekday_label == "水"
    assert data.updated_label == "16:30"

    # サマリ
    assert data.last_feed_elapsed == "1時間30分前"
    assert "15:00" in data.last_feed_detail and "母乳" in data.last_feed_detail
    assert data.milk_total_label == "260 ml"  # 今日の Formula 120+140 のみ
    assert data.milk_count_label == "2回"
    assert data.diaper_count_label == "2回"  # 今日の Pee 1 + Poop 1
    assert "おしっこ 1" in data.diaper_detail_label
    assert "うんち 1" in data.diaper_detail_label

    # タイムラインは新しい順
    assert data.rows[0].badge == "睡眠"
    assert data.rows[0].memo == "就寝中"
    assert data.rows[0].sub_time_label == "→ 就寝中"
    badges = [r.badge for r in data.rows]
    assert "UnknownFutureType" in badges
    assert "起床" not in badges  # Sleep〜WakeUp は 1 行へ統合
    assert "999" not in " ".join(r.value for r in data.rows)

    sleep_rows = [r for r in data.rows if r.badge == "睡眠" and not r.memo]
    assert len(sleep_rows) == 1
    assert sleep_rows[0].time_label == "12/16 02:00"
    assert sleep_rows[0].sub_time_label == "→ 03:30"
    assert sleep_rows[0].value == "1時間30分"

    poop_row = next(r for r in data.rows if r.badge == "うんち")
    assert "普通" in poop_row.memo and "ゆるめ" in poop_row.memo and "黄色" in poop_row.memo

    formula_row = next(r for r in data.rows if r.memo == "よく飲む")
    assert formula_row.value == "120 ml"

    unknown_row = next(r for r in data.rows if r.badge == "UnknownFutureType")
    assert unknown_row.value == "42 g"
    assert "メモ" in unknown_row.memo
    assert "extra: value" in unknown_row.memo

    # sensor_readings は空なので仮値へフォールバック
    assert data.sensor.is_mock is True
    assert data.sensor.temperature_label == "23.5℃"
    assert data.sensor.humidity_label == "50%"
    assert "(仮)" in data.sensor.detail


def test_sensor_readings_real_data_is_used(web_config, memory_conn):
    insert_sensor(memory_conn, NOW - timedelta(minutes=5), "bedroom", 22.34, 48.6)
    insert_sensor(memory_conn, NOW - timedelta(minutes=30), "bedroom", 20.0, 40.0)

    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)
    assert data.error_message is None
    assert data.sensor.is_mock is False
    assert data.sensor.temperature_label == "22.3℃"
    assert data.sensor.humidity_label == "49%"
    assert "bedroom" in data.sensor.detail


def test_empty_data_renders_friendly_state(web_config, memory_conn):
    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)
    assert data.error_message is None
    assert data.is_empty is True
    assert data.rows == ()
    assert data.last_feed_elapsed == "記録なし"
    assert data.milk_total_label == "0 ml"
    assert data.milk_count_label == "0回"
    assert data.diaper_count_label == "0回"
    assert data.milk_change_label == "記録なし"
    assert data.sensor.is_mock is True


def test_milk_change_uses_latest_custom1_even_outside_24h_window(web_config, memory_conn):
    # 3 日前（24h 窓外）の Custom1 でも最新なら表示される
    insert_event(memory_conn, "c-old", _jst(2026, 12, 13, 8, 0), "Custom1")
    insert_event(memory_conn, "c-latest", _jst(2026, 12, 15, 21, 0), "Custom1")
    # Custom1 より新しい別イベントには影響されない
    insert_event(memory_conn, "f-new", _jst(2026, 12, 16, 8, 0), "Formula", numeric_value=120, unit="ml")

    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)

    assert data.error_message is None
    assert data.milk_change_label == "12/15 21:00"


def test_milk_change_none_when_no_custom1(web_config, memory_conn):
    insert_event(memory_conn, "f1", _jst(2026, 12, 16, 8, 0), "Formula", numeric_value=120, unit="ml")

    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)

    assert data.error_message is None
    assert data.milk_change_label == "記録なし"


def test_db_error_returns_error_state_not_exception(web_config):
    # テーブルのないインメモリ DB を注入
    empty_conn = duckdb.connect()
    try:
        data = load_dashboard_data(web_config, conn=empty_conn, now=NOW)
    finally:
        empty_conn.close()
    assert data.error_message is not None
    assert data.rows == ()
    assert data.is_empty is False
    assert data.milk_change_label == "記録なし"
    assert data.sensor.is_mock is True


def test_connect_error_scrubs_token_in_result_and_logs(web_config, caplog):
    secret = web_config.quack_token

    def failing_connect(_config):
        raise RuntimeError(f"ATTACH failed with TOKEN '{secret}'")

    with caplog.at_level(logging.DEBUG):
        data = load_dashboard_data(web_config, now=NOW, connect_fn=failing_connect)

    assert data.error_message is not None
    assert secret not in data.error_message
    assert "***" in data.error_message
    assert secret not in caplog.text
    assert data.sensor.is_mock is True


def test_query_error_scrubs_token_and_closes_connection(web_config, caplog):
    secret = web_config.quack_token

    class LeakyConn:
        def __init__(self):
            self.closed = False

        def execute(self, sql):
            raise duckdb.Error(f"remote query failed: token={secret}")

        def close(self):
            self.closed = True

    conn = LeakyConn()
    with caplog.at_level(logging.DEBUG):
        data = load_dashboard_data(web_config, now=NOW, connect_fn=lambda _c: conn)

    assert conn.closed is True
    assert data.error_message is not None
    assert secret not in data.error_message
    assert secret not in caplog.text


def test_wakeup_without_sleep_is_shown():
    from zoneinfo import ZoneInfo

    from kindle_web.storage import PiyologRecord

    records = [
        PiyologRecord(
            event_id="w",
            recorded_at=NOW,
            event_type="WakeUp",
            numeric_value=None,
            unit=None,
            memo=None,
            raw_json="{}",
        )
    ]
    data = build_dashboard_data(
        records, None, now=NOW, tz=ZoneInfo("Asia/Tokyo"), display_tz="Asia/Tokyo"
    )
    assert len(data.rows) == 1
    assert data.rows[0].badge == "起床"


def test_sleep_without_wakeup_ongoing_until_now():
    from zoneinfo import ZoneInfo

    from kindle_web.storage import PiyologRecord

    start = NOW - timedelta(minutes=45)
    raw = '{"memo":"noise"}'
    records = [
        PiyologRecord(
            event_id="s",
            recorded_at=start,
            event_type="Sleep",
            numeric_value=None,
            unit=None,
            memo="ぐっすり",
            raw_json=raw,
        )
    ]
    data = build_dashboard_data(
        records, None, now=NOW, tz=ZoneInfo("Asia/Tokyo"), display_tz="Asia/Tokyo"
    )
    assert data.rows[0].value == "45分"
    assert data.rows[0].memo == "就寝中 ／ ぐっすり"


def test_format_elapsed():
    assert format_elapsed(timedelta(minutes=0)) == "0分前"
    assert format_elapsed(timedelta(minutes=59)) == "59分前"
    assert format_elapsed(timedelta(minutes=60)) == "1時間前"
    assert format_elapsed(timedelta(hours=1, minutes=5)) == "1時間5分前"
    assert format_elapsed(timedelta(hours=25, minutes=30)) == "1日1時間前"
    assert format_elapsed(timedelta(days=2)) == "2日前"
    assert format_elapsed(timedelta(minutes=-10)) == "0分前"


def test_repository_uses_injected_connect_and_now(web_config, memory_conn):
    insert_event(memory_conn, "f", _jst(2026, 12, 16, 8, 0), "Formula", numeric_value=80, unit="ml")
    repo = DashboardRepository(
        web_config,
        connect_fn=lambda _c: memory_conn,
        now_fn=lambda: NOW,
    )
    data = repo.fetch()
    assert data.milk_total_label == "80 ml"
    assert data.error_message is None


def test_timeline_rows_include_date_and_are_truncated_to_fit(web_config, memory_conn):
    from zoneinfo import ZoneInfo

    from kindle_web.storage import PiyologRecord

    def record(i, minutes_ago):
        return PiyologRecord(
            event_id=f"e{i}",
            recorded_at=NOW - timedelta(minutes=minutes_ago),
            event_type="Pee",
            numeric_value=None,
            unit=None,
            memo=None,
            raw_json="{}",
        )

    # 非 dense（48px 行）: 600px に 12 行まで
    records_15 = [record(i, i * 10) for i in range(15)]
    data = build_dashboard_data(
        records_15,
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    assert data.dense is False
    assert data.rows_total == 15
    assert len(data.rows) == 12
    # 新しい順で先頭 12 件だけ残る
    assert data.rows[0].time_label == "12/16 16:30"
    assert data.rows[-1].time_label == "12/16 14:40"
    for row in data.rows:
        assert len(row.time_label) == 11
        assert row.time_label[2] == "/" and row.time_label[5] == " "

    # dense（33px 行）: 600px に 18 行まで
    records_25 = [record(i, i * 5) for i in range(25)]
    dense_data = build_dashboard_data(
        records_25,
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    assert dense_data.dense is True
    assert dense_data.rows_total == 25
    assert len(dense_data.rows) == 18


def test_sleep_crossing_midnight_shows_end_date():
    from zoneinfo import ZoneInfo

    from kindle_web.storage import PiyologRecord

    def rec(event_id, when, event_type):
        return PiyologRecord(
            event_id=event_id,
            recorded_at=when,
            event_type=event_type,
            numeric_value=None,
            unit=None,
            memo=None,
            raw_json="{}",
        )

    # JST 12/15 23:50 就寝 → 12/16 00:20 起床
    records = [
        rec("s", _jst(2026, 12, 15, 23, 50), "Sleep"),
        rec("w", _jst(2026, 12, 16, 0, 20), "WakeUp"),
    ]
    data = build_dashboard_data(
        records,
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    assert len(data.rows) == 1
    assert data.rows[0].time_label == "12/15 23:50"
    assert data.rows[0].sub_time_label == "→ 12/16 00:20"


def test_sensor_chart_uses_mock_when_no_readings(web_config, memory_conn):
    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)

    chart = data.sensor_chart
    assert chart.is_mock is True
    assert len(chart.series) == 2
    labels = [s.label for s in chart.series]
    assert labels == ["寝室", "リビング"]
    assert chart.series[0].style != chart.series[1].style
    assert chart.series[0].marker != chart.series[1].marker
    for series in chart.series:
        assert len(series.temp_points) == 25
        assert len(series.humidity_points) == 25
        for x, y in series.temp_points + series.humidity_points:
            assert 0.0 <= x <= 1.0
            assert 0.0 <= y <= 1.0
    # 時刻軸は Asia/Tokyo（NOW = JST 16:30、12 時間前 = JST 04:30）
    assert chart.time_ticks[0][1] == "04:30"
    assert chart.time_ticks[-1][1] == "16:30"
    assert chart.temp_ticks[0][1].endswith("℃")
    assert chart.humidity_ticks[-1][1].endswith("%")


def test_sensor_chart_uses_real_readings_per_device(web_config, memory_conn):
    # 12h 窓内の 2 台（bedroom / living）
    insert_sensor(memory_conn, NOW - timedelta(hours=6), "bedroom", 22.0, 50.0)
    insert_sensor(memory_conn, NOW - timedelta(hours=1), "bedroom", 24.0, 46.0)
    insert_sensor(memory_conn, NOW - timedelta(hours=5), "living", 25.0, 40.0)
    insert_sensor(memory_conn, NOW - timedelta(minutes=30), "living", 26.0, 42.0)
    # 12h より古いデータは除外される
    insert_sensor(memory_conn, NOW - timedelta(hours=13), "bedroom", 10.0, 90.0)

    data = load_dashboard_data(web_config, conn=memory_conn, now=NOW)

    chart = data.sensor_chart
    assert chart.is_mock is False
    assert [s.device_id for s in chart.series] == ["bedroom", "living"]
    bedroom, living = chart.series
    assert len(bedroom.temp_points) == 2
    assert len(living.temp_points) == 2
    # 古い 10℃ は含まれない（最低気温は 22℃ 付近）
    assert chart.temp_min <= 22.0
    assert chart.temp_max >= 26.0
    # 時刻順に並び、x が単調増加
    xs = [x for x, _ in bedroom.temp_points]
    assert xs == sorted(xs)
    assert bedroom.temp_points[0][1] < bedroom.temp_points[1][1]  # 22℃ → 24℃
    # 湿度は温度とは独立したスケール
    assert chart.humidity_max >= 50.0
    assert chart.humidity_min <= 40.0


def test_event_type_labels_are_japanese_with_unknown_fallback():
    from zoneinfo import ZoneInfo

    from kindle_web.storage import PiyologRecord

    types = [
        "Formula",
        "BreastFeeding",
        "ExpressedBreastMilk",
        "Pee",
        "Poop",
        "Custom1",
        "Sleep",
        "WakeUp",
        "Weight",
        "SomeNewType",
    ]
    records = [
        PiyologRecord(
            event_id=f"e{i}",
            recorded_at=NOW - timedelta(minutes=i * 5),
            event_type=event_type,
            numeric_value=100.0 if event_type == "Formula" else None,
            unit="ml" if event_type == "Formula" else None,
            memo=None,
            raw_json="{}",
        )
        for i, event_type in enumerate(types)
    ]
    data = build_dashboard_data(
        records,
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    badges = {r.badge for r in data.rows}
    for expected in ("ミルク", "母乳", "搾母乳", "おしっこ", "うんち", "ミルトン", "睡眠", "起床", "体重"):
        assert expected in badges
    assert "SomeNewType" in badges
    formula_row = next(r for r in data.rows if r.badge == "ミルク")
    assert formula_row.value == "100 ml"


def test_kindle_battery_label_defaults_to_placeholder():
    from zoneinfo import ZoneInfo

    data = build_dashboard_data(
        [],
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    assert data.kindle_battery_label == "電池 --%"

    data_with_battery = build_dashboard_data(
        [],
        None,
        now=NOW,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
        kindle_battery_pct=85.4,
    )
    assert data_with_battery.kindle_battery_label == "電池 85%"


def test_kindle_battery_store_and_repository_reflect_latest_value(web_config, memory_conn):
    from kindle_web.dashboard import KindleBatteryStore

    store = KindleBatteryStore()
    assert store.get() is None
    assert store.update(85) is True
    assert store.get() == 85.0
    # 同じ値（0.5 未満の変化）では再描画不要
    assert store.update(85.2) is False
    assert store.update(72) is True
    assert store.get() == 72.0
    # 範囲外は 0〜100 に丸める
    assert store.update(150) is True
    assert store.get() == 100.0

    repo = DashboardRepository(
        web_config,
        connect_fn=lambda _c: memory_conn,
        now_fn=lambda: NOW,
        battery_store=store,
    )
    data = repo.fetch()
    assert data.kindle_battery_label == "電池 100%"
