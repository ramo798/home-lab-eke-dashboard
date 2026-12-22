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
    assert sleep_rows[0].time_label == "02:00"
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
