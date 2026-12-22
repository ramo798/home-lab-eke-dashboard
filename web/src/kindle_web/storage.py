"""DuckDB (`quack`) 接続と読み取りクエリ（設計書 03）。

``collectors/piyolog/src/piyolog_collector/storage.py`` の接続方式を踏襲する：

.. code-block:: sql

    INSTALL quack;
    LOAD quack;
    ATTACH 'quack:<QUACK_HOST>:<QUACK_PORT>' AS remote
        (TYPE quack, TOKEN '<QUACK_TOKEN>', DISABLE_SSL true);

quack のリモートカタログ経由ではクライアント側パラメータバインドが転送
されないため、値は ``_sql_literal()`` でエスケープしたリテラルとして SQL に
埋め込む。テスト用に任意の DuckDB 接続（インメモリ等）を注入できる。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import duckdb

from kindle_web.config import MASK, WebConfig

logger = logging.getLogger(__name__)

_TABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")


class StorageError(Exception):
    """DuckDB 接続・クエリに失敗した。メッセージは scrub 済み。"""


@dataclass(frozen=True)
class PiyologRecord:
    event_id: str
    recorded_at: datetime
    event_type: str
    numeric_value: Optional[float]
    unit: Optional[str]
    memo: Optional[str]
    raw_json: str


@dataclass(frozen=True)
class SensorReading:
    recorded_at: datetime
    device_id: str
    temperature_c: Optional[float]
    humidity_pct: Optional[float]


@dataclass(frozen=True)
class SensorSample:
    """グラフ用の温湿度計測値 1 点（``recorded_at`` は UTC）。"""

    recorded_at: datetime
    device_id: str
    temperature_c: Optional[float]
    humidity_pct: Optional[float]


def _escape_sql_string(value: str) -> str:
    """DuckDB 文字列リテラルへのエスケープ（シングルクォートを二重化）。"""
    return "'" + value.replace("'", "''") + "'"


def _sql_literal(value: object) -> str:
    """Python 値を SQL リテラル表現へ変換する。"""
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return _escape_sql_string(value)
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return _escape_sql_string(value.astimezone(timezone.utc).isoformat())
    if isinstance(value, (int, float)):
        return repr(value)
    raise TypeError(f"unsupported SQL literal type: {type(value).__name__}")


def _validate_table_name(table: str) -> str:
    """テーブル名（``schema.table`` 可）を検証し、そのまま返す。"""
    if not isinstance(table, str) or not _TABLE_NAME_RE.match(table):
        raise ValueError("invalid table name")
    return table


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def default_queries_dir() -> Path:
    """``web/queries`` の場所（ローカル開発・コンテナ共通）。"""
    return Path(__file__).resolve().parents[2] / "queries"


def load_query(queries_dir: Path | str, filename: str) -> str:
    return (Path(queries_dir) / filename).read_text(encoding="utf-8")


def connect_quack(config: WebConfig) -> duckdb.DuckDBPyConnection:
    """quack サーバへ ATTACH した DuckDB 接続を開く（カタログ名は ``remote``）。"""
    conn = duckdb.connect()
    try:
        try:
            conn.execute("LOAD quack")
        except duckdb.Error:
            conn.execute("INSTALL quack")
            conn.execute("LOAD quack")

        uri = f"quack:{config.quack_host}:{config.quack_port}"
        options = ["TYPE quack", f"TOKEN {_escape_sql_string(config.quack_token)}"]
        if config.quack_disable_ssl is not None:
            options.append(f"DISABLE_SSL {'true' if config.quack_disable_ssl else 'false'}")
        attach = f"ATTACH {_escape_sql_string(uri)} AS remote ({', '.join(options)})"
        try:
            conn.execute(attach)
        except duckdb.Error as exc:
            raise StorageError(
                f"failed to attach quack server at quack:{config.quack_host}:{config.quack_port}: "
                f"{type(exc).__name__}: {config.scrub(str(exc))}"
            ) from None
    except Exception:
        conn.close()
        raise
    return conn


def fetch_recent_events(
    conn: duckdb.DuckDBPyConnection,
    *,
    table: str,
    since: datetime,
    until: datetime,
    query_text: str,
    scrub=lambda text: text,
) -> list[PiyologRecord]:
    """直近のイベントを取得する。``since``/``until`` は UTC の datetime。"""
    table_name = _validate_table_name(table)
    sql = query_text.format(
        table=table_name,
        since=_sql_literal(since),
        until=_sql_literal(until),
    )
    try:
        rows = conn.execute(sql).fetchall()
    except duckdb.Error as exc:
        raise StorageError(
            f"failed to fetch piyolog events: {type(exc).__name__}: {scrub(str(exc))}"
        ) from None

    records: list[PiyologRecord] = []
    for row in rows:
        event_id, recorded_at, event_type, numeric_value, unit, memo, raw_json = row
        records.append(
            PiyologRecord(
                event_id=str(event_id),
                recorded_at=_to_utc(recorded_at),
                event_type=str(event_type),
                numeric_value=float(numeric_value) if numeric_value is not None else None,
                unit=str(unit) if unit is not None else None,
                memo=str(memo) if memo is not None else None,
                raw_json=str(raw_json) if raw_json is not None else "{}",
            )
        )
    return records


def fetch_last_milk_change(
    conn: duckdb.DuckDBPyConnection,
    *,
    table: str,
    query_text: str,
    scrub=lambda text: text,
) -> Optional[datetime]:
    """「ミルトン」（Custom1）の最新記録時刻を UTC の datetime で返す。なければ ``None``。"""
    table_name = _validate_table_name(table)
    sql = query_text.format(table=table_name)
    try:
        row = conn.execute(sql).fetchone()
    except duckdb.Error as exc:
        raise StorageError(
            f"failed to fetch milk change: {type(exc).__name__}: {scrub(str(exc))}"
        ) from None
    if row is None or row[0] is None:
        return None
    return _to_utc(row[0])


def fetch_latest_sensor(
    conn: duckdb.DuckDBPyConnection,
    *,
    table: str,
    query_text: str,
    scrub=lambda text: text,
) -> Optional[SensorReading]:
    """最新の温湿度計測値を 1 件取得する。なければ ``None``。"""
    table_name = _validate_table_name(table)
    sql = query_text.format(table=table_name)
    try:
        row = conn.execute(sql).fetchone()
    except duckdb.Error as exc:
        raise StorageError(
            f"failed to fetch sensor reading: {type(exc).__name__}: {scrub(str(exc))}"
        ) from None
    if row is None:
        return None
    recorded_at, device_id, temperature_c, humidity_pct = row
    if recorded_at is None:
        return None
    return SensorReading(
        recorded_at=_to_utc(recorded_at),
        device_id=str(device_id) if device_id is not None else "",
        temperature_c=float(temperature_c) if temperature_c is not None else None,
        humidity_pct=float(humidity_pct) if humidity_pct is not None else None,
    )


def fetch_sensor_history(
    conn: duckdb.DuckDBPyConnection,
    *,
    table: str,
    since: datetime,
    until: datetime,
    query_text: str,
    scrub=lambda text: text,
) -> list[SensorSample]:
    """期間内の温湿度計測値を計測器別・時刻昇順で取得する（``since``/``until`` は UTC）。"""
    table_name = _validate_table_name(table)
    sql = query_text.format(
        table=table_name,
        since=_sql_literal(since),
        until=_sql_literal(until),
    )
    try:
        rows = conn.execute(sql).fetchall()
    except duckdb.Error as exc:
        raise StorageError(
            f"failed to fetch sensor history: {type(exc).__name__}: {scrub(str(exc))}"
        ) from None

    samples: list[SensorSample] = []
    for recorded_at, device_id, temperature_c, humidity_pct in rows:
        if recorded_at is None:
            continue
        samples.append(
            SensorSample(
                recorded_at=_to_utc(recorded_at),
                device_id=str(device_id) if device_id is not None else "",
                temperature_c=float(temperature_c) if temperature_c is not None else None,
                humidity_pct=float(humidity_pct) if humidity_pct is not None else None,
            )
        )
    return samples

