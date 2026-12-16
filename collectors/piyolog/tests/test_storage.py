"""storage モジュールのテスト（設計書 02 §5 受け入れ基準 2: 冪等性）。

インメモリ DuckDB 接続を注入して、quack サーバなしで
「同じ event_id を 2 回保存しても重複せず、変更があったフィールドが
更新される（冪等 UPSERT）」ことを検証する。
"""

from __future__ import annotations

import json
from collections import namedtuple
from datetime import datetime, timezone

import duckdb
import pytest

from piyolog_collector.parser import PiyologEvent
from piyolog_collector.storage import PiyologStorage, StorageError, UpsertResult

EventRow = namedtuple(
    "EventRow",
    "event_id recorded_at event_type numeric_value unit memo raw_json fetched_at",
)


@pytest.fixture()
def conn():
    connection = duckdb.connect()  # インメモリ
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture()
def storage(conn):
    storage = PiyologStorage(conn, table="piyolog_events")
    storage.ensure_table()
    return storage


def make_event(
    event_id: str = "ev-001",
    *,
    recorded_at: str = "2026-11-02T10:35:00Z",
    event_type: str = "Formula",
    numeric_value: float | None = 60.0,
    unit: str | None = "ml",
    memo: str | None = None,
    raw: dict | None = None,
) -> PiyologEvent:
    raw = raw or {
        "event_id": event_id,
        "datetime": recorded_at,
        "type": event_type,
        "value": {"value": numeric_value, "unit": unit},
    }
    parsed = datetime.fromisoformat(recorded_at.replace("Z", "+00:00")).astimezone(timezone.utc)
    return PiyologEvent(
        event_id=event_id,
        recorded_at=parsed,
        event_type=event_type,
        numeric_value=numeric_value,
        unit=unit,
        memo=memo,
        raw_json=json.dumps(raw, ensure_ascii=False),
    )


def fetch_row(conn, event_id: str) -> EventRow:
    return EventRow(
        *conn.execute(
            "SELECT event_id, recorded_at, event_type, numeric_value, unit, memo, raw_json, fetched_at "
            "FROM piyolog_events WHERE event_id = ?",
            [event_id],
        ).fetchone()
    )


def test_ensure_table_creates_table(conn):
    storage = PiyologStorage(conn, table="piyolog_events")
    storage.ensure_table()
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    assert "piyolog_events" in tables


def test_ensure_table_is_idempotent(storage, conn):
    storage.ensure_table()
    storage.ensure_table()
    count = conn.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'piyolog_events'"
    ).fetchone()[0]
    assert count == 1


def test_raw_json_column_is_json_typed(storage, conn):
    storage.upsert_events([make_event()])
    assert conn.execute("SELECT typeof(raw_json) FROM piyolog_events").fetchone()[0] == "JSON"


def test_upsert_inserts_new_events(storage, conn):
    events = [make_event(f"ev-{i:03d}", numeric_value=float(i * 10)) for i in range(1, 4)]
    result = storage.upsert_events(events)

    assert isinstance(result, UpsertResult)
    assert result.inserted == 3
    assert result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3


def test_upsert_same_events_twice_does_not_duplicate(storage, conn):
    events = [make_event(f"ev-{i:03d}", numeric_value=float(i * 10)) for i in range(1, 4)]

    first = storage.upsert_events(events)
    second = storage.upsert_events(events)

    assert first.inserted == 3 and first.updated == 0
    assert second.inserted == 0 and second.updated == 3
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3


def test_upsert_updates_changed_fields(storage, conn):
    original = make_event("ev-100", numeric_value=60.0, unit="ml", memo=None)
    storage.upsert_events([original])
    before = fetch_row(conn, "ev-100")

    edited = make_event(
        "ev-100",
        recorded_at="2026-11-02T11:00:00Z",
        numeric_value=120.0,
        memo="Drank more.",
    )
    result = storage.upsert_events([edited])
    after = fetch_row(conn, "ev-100")

    assert result.inserted == 0 and result.updated == 1
    assert after.event_type == "Formula"
    assert after.numeric_value == 120.0
    assert after.unit == "ml"
    assert after.memo == "Drank more."
    assert after.recorded_at == datetime(2026, 11, 2, 11, 0, tzinfo=timezone.utc)
    assert after.fetched_at > before.fetched_at


def test_upsert_mixed_batch_of_new_and_existing(storage, conn):
    storage.upsert_events([make_event("ev-A", numeric_value=10.0)])

    result = storage.upsert_events(
        [
            make_event("ev-A", numeric_value=20.0),
            make_event("ev-B", numeric_value=30.0),
            make_event("ev-C", numeric_value=40.0),
        ]
    )

    assert result.inserted == 2 and result.updated == 1
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3
    assert fetch_row(conn, "ev-A").numeric_value == 20.0


def test_upsert_empty_batch_is_noop(storage, conn):
    result = storage.upsert_events([])
    assert result.inserted == 0 and result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 0


def test_upsert_deduplicates_ids_within_batch(storage, conn):
    older = make_event("ev-D", numeric_value=1.0, memo="old")
    newer = make_event("ev-D", numeric_value=2.0, memo="new")

    result = storage.upsert_events([older, newer])

    assert result.inserted == 1 and result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 1
    row = fetch_row(conn, "ev-D")
    assert row.numeric_value == 2.0
    assert row.memo == "new"


def test_upsert_untouched_rows_are_preserved(storage, conn):
    storage.upsert_events([make_event("ev-X", numeric_value=1.0), make_event("ev-Y", numeric_value=2.0)])
    storage.upsert_events([make_event("ev-X", numeric_value=100.0)])

    assert fetch_row(conn, "ev-Y").numeric_value == 2.0
    assert fetch_row(conn, "ev-X").numeric_value == 100.0


def test_upsert_stores_raw_json_and_fetched_at(storage, conn):
    raw = {
        "event_id": "ev-raw",
        "datetime": "2026-11-02T10:35:00Z",
        "type": "Poop",
        "details": {"amount": "normal", "hardness": "soft", "color": "yellow"},
        "future_field": {"x": 1},
    }
    event = make_event("ev-raw", event_type="Poop", numeric_value=None, unit=None, raw=raw)

    storage.upsert_events([event])
    row = fetch_row(conn, "ev-raw")

    assert json.loads(row.raw_json) == raw
    assert row.fetched_at is not None
    assert row.fetched_at <= datetime.now(timezone.utc)


def test_upsert_stores_timestamptz_in_utc(storage, conn):
    event = make_event("ev-tz", recorded_at="2026-11-02T19:35:00+09:00")
    storage.upsert_events([event])
    assert fetch_row(conn, "ev-tz").recorded_at == datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)


def test_upsert_handles_quotes_backslashes_and_unicode(storage, conn):
    nasty_memo = "it's a \"tricky\"\nmemo — with 'quotes' and \\backslashes\\ and 日本語🍼"
    raw = {
        "event_id": "ev-nasty",
        "datetime": "2026-11-02T10:35:00Z",
        "type": "Memo",
        "memo": nasty_memo,
        "note": "nested 'quoted' {\"json\": \"with 'quotes'\"}",
    }
    event = make_event(
        "ev-nasty", event_type="Memo", numeric_value=None, unit=None, memo=nasty_memo, raw=raw
    )

    storage.upsert_events([event])
    row = fetch_row(conn, "ev-nasty")

    assert row.memo == nasty_memo
    assert json.loads(row.raw_json) == raw


def test_upsert_is_injection_safe(storage, conn):
    nasty_id = "ev';--\t"
    nasty_memo = "'); DROP TABLE piyolog_events; -- \\'\"$$/*"
    event = make_event(
        nasty_id,
        event_type="Formula",
        numeric_value=60.0,
        memo=nasty_memo,
        raw={"event_id": nasty_id, "datetime": "2026-11-02T10:35:00Z", "type": "Formula"},
    )
    storage.upsert_events([event])

    assert conn.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'piyolog_events'"
    ).fetchone()[0] == 1
    row = fetch_row(conn, nasty_id)
    assert row.event_id == nasty_id
    assert row.memo == nasty_memo


def test_upsert_chunking_handles_large_batches(storage, conn):
    from piyolog_collector import storage as storage_module

    total = storage_module.UPSERT_CHUNK_SIZE * 2 + 7
    events = [make_event(f"bulk-{i:05d}", numeric_value=float(i)) for i in range(total)]

    result = storage.upsert_events(events)
    assert result.inserted == total
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == total

    second = storage.upsert_events(events)
    assert second.inserted == 0 and second.updated == total
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == total


def test_upsert_works_with_catalog_qualified_table_name(conn):
    storage = PiyologStorage(conn, table="memory.piyolog_events")
    storage.ensure_table()
    result = storage.upsert_events([make_event("ev-qualified", numeric_value=5.0)])
    assert result.inserted == 1


def test_sql_literal_conversion():
    from piyolog_collector.storage import _sql_literal

    assert _sql_literal(None) == "NULL"
    assert _sql_literal("it's") == "'it''s'"
    assert _sql_literal("") == "''"
    assert _sql_literal("back\\slash") == "'back\\slash'"
    assert _sql_literal(60.0) == "60.0"
    assert _sql_literal(datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)) == "'2026-11-02T10:35:00+00:00'"
    with pytest.raises(TypeError):
        _sql_literal(object())


def test_upsert_without_table_raises_storage_error(conn):
    storage = PiyologStorage(conn, table="piyolog_events")
    with pytest.raises(StorageError):
        storage.upsert_events([make_event()])


def test_upsert_error_does_not_leave_open_transaction(storage, conn):
    broken = PiyologStorage(conn, table="does_not_exist")
    with pytest.raises(StorageError):
        broken.upsert_events([make_event()])

    storage.upsert_events([make_event("ev-after", numeric_value=1.0)])
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 1
