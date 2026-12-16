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
