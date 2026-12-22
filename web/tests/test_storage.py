"""storage モジュール（SQL リテラル・テーブル名検証）のテスト。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kindle_web.storage import (
    _escape_sql_string,
    _sql_literal,
    _validate_table_name,
)


def test_escape_sql_string_doubles_single_quotes():
    assert _escape_sql_string("it's") == "'it''s'"
    assert _escape_sql_string("back\\slash") == "'back\\slash'"


def test_sql_literal_conversion():
    assert _sql_literal(None) == "NULL"
    assert _sql_literal("a'b") == "'a''b'"
    assert _sql_literal(60.0) == "60.0"
    assert _sql_literal(True) == "TRUE"
    assert (
        _sql_literal(datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc))
        == "'2026-12-16T07:30:00+00:00'"
    )
    with pytest.raises(TypeError):
        _sql_literal(object())


def test_validate_table_name():
    assert _validate_table_name("piyolog_events") == "piyolog_events"
    assert _validate_table_name("remote.piyolog_events") == "remote.piyolog_events"
    for bad in ("", "remote.piyolog_events; DROP TABLE x", "a b", "schema.table.extra", "x'y"):
        with pytest.raises(ValueError):
            _validate_table_name(bad)


def test_fetch_last_milk_change_returns_utc_and_none():
    import duckdb

    from kindle_web.storage import (
        default_queries_dir,
        fetch_last_milk_change,
        load_query,
    )

    conn = duckdb.connect()
    try:
        conn.execute(
            "CREATE TABLE piyolog_events (event_id VARCHAR, recorded_at TIMESTAMPTZ, event_type VARCHAR)"
        )
        query = load_query(default_queries_dir(), "latest_milk_change.sql")
        assert (
            fetch_last_milk_change(conn, table="piyolog_events", query_text=query) is None
        )
        conn.execute(
            "INSERT INTO piyolog_events VALUES ('a', '2026-12-15 12:00:00+00', 'Custom1'),"
            " ('b', '2026-12-16 01:00:00+00', 'Formula'),"
            " ('c', '2026-12-14 03:00:00+00', 'Custom1')"
        )
        result = fetch_last_milk_change(conn, table="piyolog_events", query_text=query)
        assert result == datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    finally:
        conn.close()


def test_fetch_sensor_history_filters_window_and_orders():
    import duckdb

    from kindle_web.storage import (
        SensorSample,
        default_queries_dir,
        fetch_sensor_history,
        load_query,
    )

    conn = duckdb.connect()
    try:
        conn.execute(
            """
            CREATE TABLE sensor_readings (
                recorded_at TIMESTAMPTZ, device_id VARCHAR,
                temperature_c DOUBLE, humidity_pct DOUBLE
            )
            """
        )
        conn.execute(
            "INSERT INTO sensor_readings VALUES "
            "('2026-12-16 06:30:00+00', 'living', 25.0, 44.0),"
            "('2026-12-15 20:00:00+00', 'bedroom', 23.0, 50.0),"
            "('2026-12-16 05:00:00+00', 'bedroom', 24.0, 48.0),"
            "('2026-12-15 18:00:00+00', 'bedroom', 1.0, 99.0)"
        )
        query = load_query(default_queries_dir(), "sensor_history.sql")
        samples = fetch_sensor_history(
            conn,
            table="sensor_readings",
            since=datetime(2026, 12, 15, 19, 30, tzinfo=timezone.utc),
            until=datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc),
            query_text=query,
        )
        assert all(isinstance(s, SensorSample) for s in samples)
        assert [(s.device_id, s.recorded_at.hour) for s in samples] == [
            ("bedroom", 20),
            ("bedroom", 5),
            ("living", 6),
        ]
        assert samples[0].temperature_c == 23.0
        assert samples[0].recorded_at.tzinfo is not None
    finally:
        conn.close()
