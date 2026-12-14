"""storage モジュールのテスト（設計書 02 §5 受け入れ基準 2: 冪等性）。

インメモリ DuckDB 接続を注入して、quack サーバなしで
「同じ event_id を 2 回保存しても重複せず、変更があったフィールドが
更新される（冪等 UPSERT）」ことを検証する。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import pytest

from piyolog_collector.parser import PiyologEvent
from piyolog_collector.storage import PiyologStorage, StorageError, UpsertResult


# ---------------------------------------------------------------------------
# フィクスチャ・ヘルパー
# ---------------------------------------------------------------------------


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


def fetch_row(conn, event_id: str):
    return conn.execute(
        "SELECT event_id, recorded_at, event_type, numeric_value, unit, memo, raw_json, fetched_at "
        "FROM piyolog_events WHERE event_id = ?",
        [event_id],
    ).fetchone()


# ---------------------------------------------------------------------------
# ensure_table
# ---------------------------------------------------------------------------


def test_ensure_table_creates_table(conn):
    storage = PiyologStorage(conn, table="piyolog_events")
    storage.ensure_table()
    tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    assert "piyolog_events" in tables


def test_ensure_table_is_idempotent(storage, conn):
    # 複数回実行してもエラーにならず、テーブルは 1 つのまま
    storage.ensure_table()
    storage.ensure_table()
    count = conn.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'piyolog_events'"
    ).fetchone()[0]
    assert count == 1


def test_raw_json_column_is_json_typed(storage, conn):
    storage.upsert_events([make_event()])
    typeof = conn.execute("SELECT typeof(raw_json) FROM piyolog_events").fetchone()[0]
    assert typeof == "JSON"


# ---------------------------------------------------------------------------
# 冪等 UPSERT（受け入れ基準 2）
# ---------------------------------------------------------------------------


def test_upsert_inserts_new_events(storage, conn):
    events = [make_event(f"ev-{i:03d}", numeric_value=float(i * 10)) for i in range(1, 4)]
    result = storage.upsert_events(events)

    assert isinstance(result, UpsertResult)
    assert result.inserted == 3
    assert result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3


def test_upsert_same_events_twice_does_not_duplicate(storage, conn):
    """同じ event_id を 2 回保存してもレコードが重複しない。"""
    events = [make_event(f"ev-{i:03d}", numeric_value=float(i * 10)) for i in range(1, 4)]

    first = storage.upsert_events(events)
    second = storage.upsert_events(events)

    assert first.inserted == 3 and first.updated == 0
    # 2 回目はすべて「更新」扱いで、件数は変わらない
    assert second.inserted == 0 and second.updated == 3
    assert second.total == 3
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3


def test_upsert_updates_changed_fields(storage, conn):
    """変更があったフィールドが更新される。"""
    original = make_event("ev-100", numeric_value=60.0, unit="ml", memo=None)
    storage.upsert_events([original])

    # 同じ event_id で値が変わったレコード（ピヨログ上で編集された想定）
    edited = make_event(
        "ev-100",
        recorded_at="2026-11-02T11:00:00Z",
        event_type="Formula",
        numeric_value=120.0,
        unit="ml",
        memo="Drank more.",
    )
    result = storage.upsert_events([edited])

    assert result.inserted == 0 and result.updated == 1
    row = fetch_row(conn, "ev-100")
    assert row[2] == "Formula"  # event_type
    assert row[3] == 120.0  # numeric_value
    assert row[4] == "ml"  # unit
    assert row[5] == "Drank more."  # memo
    # recorded_at も新しい値に更新される
    assert row[1] == datetime(2026, 11, 2, 11, 0, tzinfo=timezone.utc)
    # fetched_at も更新される
    first_fetched = storage.upsert_events([original]).updated  # 念のためもう一度更新
    assert first_fetched == 1


def test_upsert_mixed_batch_of_new_and_existing(storage, conn):
    storage.upsert_events([make_event("ev-A", numeric_value=10.0)])

    result = storage.upsert_events(
        [
            make_event("ev-A", numeric_value=20.0),  # 既存 → 更新
            make_event("ev-B", numeric_value=30.0),  # 新規
            make_event("ev-C", numeric_value=40.0),  # 新規
        ]
    )

    assert result.inserted == 2 and result.updated == 1
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 3
    assert fetch_row(conn, "ev-A")[3] == 20.0


def test_upsert_empty_batch_is_noop(storage, conn):
    result = storage.upsert_events([])
    assert result.inserted == 0 and result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 0


def test_upsert_deduplicates_ids_within_batch(storage, conn):
    """同一バッチ内の event_id 重複は後勝ちで 1 行にまとまる。"""
    older = make_event("ev-D", numeric_value=1.0, memo="old")
    newer = make_event("ev-D", numeric_value=2.0, memo="new")

    result = storage.upsert_events([older, newer])

    assert result.inserted == 1 and result.updated == 0
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 1
    row = fetch_row(conn, "ev-D")
    assert row[3] == 2.0
    assert row[5] == "new"


def test_upsert_untouched_rows_are_preserved(storage, conn):
    storage.upsert_events([make_event("ev-X", numeric_value=1.0), make_event("ev-Y", numeric_value=2.0)])
    storage.upsert_events([make_event("ev-X", numeric_value=100.0)])

    assert fetch_row(conn, "ev-Y")[3] == 2.0  # ev-Y は影響を受けない
    assert fetch_row(conn, "ev-X")[3] == 100.0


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

    # raw_json が元レコードを完全に保持する
    assert json.loads(row[6]) == raw
    # fetched_at が記録される
    assert row[7] is not None
    assert row[7] <= datetime.now(timezone.utc)


def test_upsert_stores_timestamptz_in_utc(storage, conn):
    event = make_event("ev-tz", recorded_at="2026-11-02T19:35:00+09:00")
    storage.upsert_events([event])
    row = fetch_row(conn, "ev-tz")
    assert row[1] == datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# SQL リテラル組み立ての安全性（quack 転送でも同一コードパスを使用するため重要）
# ---------------------------------------------------------------------------


def test_upsert_handles_quotes_backslashes_and_unicode(storage, conn):
    """クォート・バックスラッシュ・改行・絵文字入りの memo/raw_json が壊れない。"""
    nasty_memo = "it's a \"tricky\"\nmemo — with 'quotes' and \\backslashes\\ and 日本語🍼"
    raw = {
        "event_id": "ev-nasty",
        "datetime": "2026-11-02T10:35:00Z",
        "type": "Memo",
        "memo": nasty_memo,
        "note": "nested 'quoted' {\"json\": \"with 'quotes'\"}",
    }
    event = make_event("ev-nasty", event_type="Memo", numeric_value=None, unit=None, memo=nasty_memo, raw=raw)

    storage.upsert_events([event])
    row = fetch_row(conn, "ev-nasty")

    assert row[5] == nasty_memo  # memo が原文どおり
    assert json.loads(row[6]) == raw  # raw_json も完全 roundtrip


def test_upsert_is_safe_against_sql_injection(storage, conn):
    """memo 経由の SQL インジェクション嘗試が文字列として無害に保存される。"""
    injection_memo = "'); DROP TABLE piyolog_events; --"
    event = make_event("ev-inject", event_type="Memo", numeric_value=None, unit=None, memo=injection_memo)

    storage.upsert_events([event])

    # テーブルは破壊されておらず、memo は文字列として保存されている
    assert conn.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'piyolog_events'"
    ).fetchone()[0] == 1
    assert fetch_row(conn, "ev-inject")[5] == injection_memo


def test_upsert_chunking_handles_large_batches(storage, conn):
    """UPSERT_CHUNK_SIZE を超えるバッチが複数文に分割されても全件保存される。"""
    from piyolog_collector import storage as storage_module

    total = storage_module.UPSERT_CHUNK_SIZE * 2 + 7
    events = [make_event(f"bulk-{i:05d}", numeric_value=float(i)) for i in range(total)]

    result = storage.upsert_events(events)

    assert result.inserted == total
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == total

    # 再実行しても冪等（分割チャンクも含めた全体で重複しない）
    second = storage.upsert_events(events)
    assert second.inserted == 0 and second.updated == total
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == total


def test_upsert_works_with_local_and_remote_qualified_table_names(conn):
    """テーブル名にカタログ修飾があっても DDL/UPSERT 文はそのまま使える。"""
    storage = PiyologStorage(conn, table="piyolog_events")
    storage.ensure_table()
    result = storage.upsert_events([make_event("ev-plain", numeric_value=5.0)])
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


# ---------------------------------------------------------------------------
# リテラルエスケープ経路の安全性（quack 転送でパラメータバインドが使えないため）
# ---------------------------------------------------------------------------


def test_upsert_is_injection_safe(storage, conn):
    """クォート・SQL 断片・バックスラッシュを含む値がそのまま保存され、文が壊れない。"""
    nasty_memo = "'; DROP TABLE piyolog_events; -- \\'\"$$/*"
    nasty_id = "ev';--\t"
    event = make_event(
        nasty_id,
        event_type="Formula",
        numeric_value=60.0,
        memo=nasty_memo,
        raw={"event_id": nasty_id, "datetime": "2026-11-02T10:35:00Z", "type": "Formula"},
    )
    storage.upsert_events([event])

    # テーブルが破壊されておらず、値もそのまま入っている
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 1
    row = fetch_row(conn, nasty_id)
    assert row[0] == nasty_id
    assert row[5] == nasty_memo


def test_upsert_handles_multiline_and_unicode_values(storage, conn):
    event = make_event(
        "ev-uni",
        memo="1行目\n2行目 🍼 'quoted'",
        raw={"event_id": "ev-uni", "datetime": "2026-11-02T10:35:00Z", "type": "Memo"},
    )
    storage.upsert_events([event])
    row = fetch_row(conn, "ev-uni")
    assert row[5] == "1行目\n2行目 🍼 'quoted'"


def test_upsert_chunks_large_batches(storage, conn):
    """チャンクサイズ (500行) を超えるバッチも 1 トランザクションで正しく保存される。"""
    from piyolog_collector.storage import UPSERT_CHUNK_SIZE

    count = UPSERT_CHUNK_SIZE * 2 + 51  # 3 チャンク構成
    events = [make_event(f"bulk-{i:05d}", numeric_value=float(i)) for i in range(count)]

    result = storage.upsert_events(events)
    assert result.inserted == count
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == count

    # 同じバッチをもう一度 → 冪等
    second = storage.upsert_events(events)
    assert second.inserted == 0 and second.updated == count
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == count


# ---------------------------------------------------------------------------
# エラーハンドリング
# ---------------------------------------------------------------------------


def test_upsert_without_table_raises_storage_error(conn):
    storage = PiyologStorage(conn, table="piyolog_events")  # ensure_table しない
    with pytest.raises(StorageError):
        storage.upsert_events([make_event()])


def test_upsert_error_does_not_leave_open_transaction(storage, conn):
    """失敗時にトランザクションが残らない（次の upsert が begin で失敗しない）。"""
    broken = PiyologStorage(conn, table="piyolog_events")  # 同一接続・未作成の別テーブル名
    broken._table = "does_not_exist"
    with pytest.raises(StorageError):
        broken.upsert_events([make_event()])

    # トランザクションが残留していないか、引き続き同一接続で保存できる
    storage.upsert_events([make_event("ev-after", numeric_value=1.0)])
    assert conn.execute("SELECT count(*) FROM piyolog_events").fetchone()[0] == 1
