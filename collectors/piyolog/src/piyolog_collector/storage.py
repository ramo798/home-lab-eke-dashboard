"""DuckDB 保存（設計書 02 §3.4）。

``event_id`` をキーにした冪等な UPSERT を ``piyolog_events`` テーブルに対して
実行する。quack サーバへは

.. code-block:: sql

    INSTALL quack;
    LOAD quack;
    ATTACH 'quack:<QUACK_HOST>:<QUACK_PORT>' AS remote (TYPE quack, TOKEN '<QUACK_TOKEN>');

で接続する。ローカルテスト用に任意の DuckDB 接続（インメモリ等）を注入でき、
quack サーバなしで UPSERT の冪等性を検証できる。

テーブル定義は ``docs/design/01-db-and-compose.md`` の ``db/init.sql`` と同一
（``ensure_table()`` が ``CREATE TABLE IF NOT EXISTS`` で冪等に作成するため、
quack サーバ側で未作成でも collector 単独で動作する）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Sequence

import duckdb

from piyolog_collector.config import CollectorConfig
from piyolog_collector.parser import PiyologEvent

logger = logging.getLogger(__name__)


class StorageError(Exception):
    """DuckDB への保存に失敗した。メッセージは scrub 済みでトークン等を含まない。"""


#: docs/design/01-db-and-compose.md の piyolog_events 定義と同一
PIYOLOG_EVENTS_DDL = """\
CREATE TABLE IF NOT EXISTS {table} (
    event_id      VARCHAR PRIMARY KEY,        -- ぴよログの固有イベントID
    recorded_at   TIMESTAMPTZ NOT NULL,       -- イベント発生日時 (UTC)
    event_type    VARCHAR NOT NULL,           -- Formula, BreastFeeding, Sleep, WakeUp, Pee, Poop, Weight 等
    numeric_value DOUBLE,                     -- ミルク量(ml)や体重など数値がある場合
    unit          VARCHAR,                    -- ml, min, g 等
    memo          VARCHAR,                    -- メモがある場合
    raw_json      JSON NOT NULL,              -- 元の record JSON 全体
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
)"""

#: event_id をキーにした冪等 UPSERT（複数行 VALUES を埋め込む）
UPSERT_SQL = """\
INSERT INTO {table} (
    event_id, recorded_at, event_type, numeric_value, unit, memo, raw_json, fetched_at
) VALUES {values}
ON CONFLICT (event_id) DO UPDATE SET
    recorded_at   = excluded.recorded_at,
    event_type    = excluded.event_type,
    numeric_value = excluded.numeric_value,
    unit          = excluded.unit,
    memo          = excluded.memo,
    raw_json      = excluded.raw_json,
    fetched_at    = excluded.fetched_at"""

#: 1 文あたりの最大行数（巨大バッチでも 1 文が過大にならないよう分割する）
UPSERT_CHUNK_SIZE = 500


@dataclass(frozen=True)
class UpsertResult:
    """1 バッチ分の保存結果。"""

    inserted: int
    updated: int

    @property
    def total(self) -> int:
        return self.inserted + self.updated


def _escape_sql_string(value: str) -> str:
    """SQL 文字列リテラルへのエスケープ。

    DuckDB の標準文字列リテラルはシングルクォートのみを特殊文字として扱い
    （バックスラッシュはそのまま文字になる）ため、``'`` を ``''`` に二重化
    するだけで安全になる。
    """
    return "'" + value.replace("'", "''") + "'"


def _sql_literal(value: object) -> str:
    """Python 値を SQL リテラル表現へ変換する。

    .. note::
        quack のリモートカタログ (duckdb 2.0) はクライアント側パラメータ
        バインドを転送できないため、値はリテラルとして SQL に埋め込む。
        未知の型は埋め込まない（``TypeError``）。

    - ``None`` → ``NULL``
    - ``str``  → ``'...``（シングルクォート二重化のみ）
    - ``datetime`` → ISO 8601 文字列リテラル（TIMESTAMPTZ へ暗黙キャスト）
    - ``int`` / ``float`` → 10 進表現
    """
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return _escape_sql_string(value)
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return _escape_sql_string(value.isoformat())
    if isinstance(value, (int, float)):
        return repr(value)
    raise TypeError(f"unsupported SQL literal type: {type(value).__name__}")


def _chunked(seq: Sequence, size: int) -> Iterable[Sequence]:
    """シーケンスを ``size`` 件ごとに分割する。"""
    for start in range(0, len(seq), size):
        yield seq[start : start + size]


def connect_quack(config: CollectorConfig) -> duckdb.DuckDBPyConnection:
    """quack サーバへ ATTACH した DuckDB 接続を開く（カタログ名は ``remote``）。"""
    conn = duckdb.connect()
    try:
        try:
            # イメージビルド時に事前インストール済みのはず（オフライン起動高速化）
            conn.execute("LOAD quack")
        except duckdb.Error:
            # ローカル実行など未インストール環境向けのフォールバック
            conn.execute("INSTALL quack")
            conn.execute("LOAD quack")

        uri = f"quack:{config.quack_host}:{config.quack_port}"
        options = ["TYPE quack", f"TOKEN {_escape_sql_string(config.quack_token)}"]
        if config.quack_disable_ssl is not None:
            # 未設定なら quack のデフォルト（localhost は HTTP、それ以外は HTTPS）に従う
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


class PiyologStorage:
    """``piyolog_events`` への冪等 UPSERT を担うストレージ。

    ``conn`` には quack リモートを ATTACH した接続（table は
    ``remote.piyolog_events``）や、テスト用のインメモリ接続（table は
    ``piyolog_events``）を注入できる。
    """

    def __init__(
        self,
        conn: duckdb.DuckDBPyConnection,
        *,
        table: str = "remote.piyolog_events",
        scrub: Callable[[str], str] = lambda text: text,
    ) -> None:
        self._conn = conn
        self._table = table
        self._scrub = scrub

    # ------------------------------------------------------------------
    def ensure_table(self) -> None:
        """``piyolog_events`` が存在しなければ作成する（冪等）。"""
        try:
            self._conn.execute(PIYOLOG_EVENTS_DDL.format(table=self._table))
        except duckdb.Error as exc:
            raise StorageError(self._scrub(f"failed to create table: {type(exc).__name__}: {exc}")) from None

    def upsert_events(self, events: Sequence[PiyologEvent]) -> UpsertResult:
        """イベント列を 1 トランザクションで冪等 UPSERT し、挿入/更新件数を返す。

        - 同一バッチ内の ``event_id`` 重複は後勝ちで 1 件にまとめる
        - 保存済みの ``event_id`` は ``ON CONFLICT DO UPDATE`` で更新（変更が
          あったフィールドは新しい値で上書き、無変更でも再書き込み）
        - バッチは ``UPSERT_CHUNK_SIZE`` 行ごとの複数行 ``VALUES`` に分割し、
          1 トランザクションで実行する

        .. note::
            quack (duckdb 2.0) のリモートカタログ経由ではクライアント側の
            パラメータバインドが転送されないため、値は ``_sql_literal()``
            でエスケープしたリテラルとして SQL に埋め込む。この形式なら文は
            そのままサーバ側で解釈され、``ON CONFLICT`` もサーバ側の
            PRIMARY KEY 制約で正しく動く（リモートで検証済み）。
        """
        if not events:
            logger.info("no events to store")
            return UpsertResult(inserted=0, updated=0)

        deduped: dict[str, PiyologEvent] = {}
        for event in events:
            deduped[event.event_id] = event
        unique = list(deduped.values())
        event_ids = [event.event_id for event in unique]
        fetched_at = datetime.now(timezone.utc)

        try:
            existing = self._count_existing(event_ids)
            self._conn.begin()
            try:
                for chunk in _chunked(unique, UPSERT_CHUNK_SIZE):
                    self._conn.execute(self._build_upsert_statement(chunk, fetched_at))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        except duckdb.Error as exc:
            raise StorageError(self._scrub(f"failed to upsert events: {type(exc).__name__}: {exc}")) from None

        inserted = len(unique) - existing
        updated = existing
        logger.info(
            "upserted %d event(s) into %s: inserted=%d updated=%d",
            len(unique),
            self._table,
            inserted,
            updated,
        )
        return UpsertResult(inserted=inserted, updated=updated)

    def close(self) -> None:
        try:
            self._conn.close()
        except duckdb.Error as exc:
            logger.warning("error while closing storage connection: %s: %s", type(exc).__name__, exc)

    # ------------------------------------------------------------------
    def _build_upsert_statement(
        self, chunk: Sequence[PiyologEvent], fetched_at: datetime
    ) -> str:
        """1 チャンク分の複数行 ``INSERT ... ON CONFLICT`` 文を組み立てる。"""
        rows = []
        for event in chunk:
            rows.append(
                "({})".format(
                    ", ".join(
                        [
                            _sql_literal(event.event_id),
                            _sql_literal(event.recorded_at),
                            _sql_literal(event.event_type),
                            _sql_literal(event.numeric_value),
                            _sql_literal(event.unit),
                            _sql_literal(event.memo),
                            f"CAST({_sql_literal(event.raw_json)} AS JSON)",
                            _sql_literal(fetched_at),
                        ]
                    )
                )
            )
        return UPSERT_SQL.format(table=self._table, values=", ".join(rows))

    def _count_existing(self, event_ids: Sequence[str]) -> int:
        """バッチ内の event_id のうち、既にテーブルへ存在する件数を数える。"""
        total = 0
        for chunk in _chunked(event_ids, UPSERT_CHUNK_SIZE):
            literals = ", ".join(_sql_literal(event_id) for event_id in chunk)
            query = f"SELECT count(*) FROM {self._table} WHERE event_id IN ({literals})"
            row = self._conn.execute(query).fetchone()
            total += int(row[0]) if row else 0
        return total
