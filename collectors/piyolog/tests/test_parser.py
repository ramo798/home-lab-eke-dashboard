"""parser モジュールのテスト（設計書 02 §5 受け入れ基準 1: パース）。

Formula / Poop / Sleep / BreastFeeding / 未知フィールド混在のモック JSON が
正しくパースされることを検証する。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import pytest

from piyolog_collector.parser import (
    FeedParseError,
    PiyologEvent,
    parse_feed_payload,
    parse_record,
)

# ---------------------------------------------------------------------------
# モック JSON（公式ドキュメントのレスポンス例 + Sleep/WakeUp/未知フィールド）
# ---------------------------------------------------------------------------

FORMULA_RECORD = {
    "event_id": "8a5c46f0886826fe92e729e9fedf9126",
    "datetime": "2026-11-02T10:35:00.000Z",
    "type": "Formula",
    "value": {"value": 60, "unit": "ml"},
    "memo": "Finished the bottle.",
}

BREASTFEEDING_RECORD = {
    "event_id": "example-002",
    "datetime": "2026-11-02T14:30:00.000Z",
    "type": "BreastFeeding",
    "last": "right",
    "leftTime": 300,
    "rightTime": 240,
    "value": {"value": 80, "unit": "ml"},
}

POOP_RECORD = {
    "event_id": "ebc59d7c0266b0f133957ab7bd073f62",
    "datetime": "2026-11-02T14:55:00.000Z",
    "type": "Poop",
    "details": {"amount": "normal", "hardness": "normal", "color": "yellow"},
}

SLEEP_RECORD = {
    "event_id": "sleep-0001",
    "datetime": "2026-11-02T20:00:00.000Z",
    "type": "Sleep",
}

WAKEUP_RECORD = {
    "event_id": "wakeup-0001",
    "datetime": "2026-11-03T05:30:00.000Z",
    "type": "WakeUp",
    "memo": "Slept well.",
}

# 未知の type と未知のフィールドが混在するレコード（将来のスキーマ拡張を模擬）
UNKNOWN_RECORD = {
    "event_id": "future-9999",
    "datetime": "2026-11-03T08:00:00.000Z",
    "type": "FutureRecord",
    "brand_new_field": {"nested": [1, 2, 3]},
    "another_future_field": "piyo",
    "value": {"value": 12.5, "unit": "ml"},
}

FEED_PAYLOAD = {
    "schema_version": 1,
    "generated_at": "2026-11-03T09:12:29.954Z",
    "range": {"from": "2026-11-02T09:12:29.954Z", "to": "2026-11-03T09:12:29.954Z"},
    "records": [
        FORMULA_RECORD,
        BREASTFEEDING_RECORD,
        POOP_RECORD,
        SLEEP_RECORD,
        WAKEUP_RECORD,
        UNKNOWN_RECORD,
    ],
}


# ---------------------------------------------------------------------------
# parse_record: 各タイプの正規化
# ---------------------------------------------------------------------------


def test_parse_formula_record():
    event = parse_record(FORMULA_RECORD)
    assert event.event_id == "8a5c46f0886826fe92e729e9fedf9126"
    assert event.recorded_at == datetime(2026, 11, 2, 10, 35, 0, tzinfo=timezone.utc)
    assert event.event_type == "Formula"
    assert event.numeric_value == 60.0
    assert event.unit == "ml"
    assert event.memo == "Finished the bottle."
    # raw_json は入力 record を丸ごと保持する
    assert json.loads(event.raw_json) == FORMULA_RECORD


def test_parse_breastfeeding_record():
    event = parse_record(BREASTFEEDING_RECORD)
    assert event.event_type == "BreastFeeding"
    # value は ml、授乳時間 (leftTime/rightTime) のような未知カラムは無視される
    assert event.numeric_value == 80.0
    assert event.unit == "ml"
    assert event.memo is None
    # ただし raw_json には last/leftTime/rightTime が保持される
    assert json.loads(event.raw_json) == BREASTFEEDING_RECORD


def test_parse_poop_record():
    event = parse_record(POOP_RECORD)
    assert event.event_type == "Poop"
    assert event.numeric_value is None
    assert event.unit is None
    assert event.memo is None
    # details（量・かたさ・色）は raw_json に保持される
    assert json.loads(event.raw_json) == POOP_RECORD
    assert json.loads(event.raw_json)["details"]["color"] == "yellow"


def test_parse_sleep_record():
    event = parse_record(SLEEP_RECORD)
    assert event.event_type == "Sleep"
    assert event.numeric_value is None
    assert event.unit is None
    assert event.memo is None
    assert event.recorded_at == datetime(2026, 11, 2, 20, 0, 0, tzinfo=timezone.utc)


def test_parse_wakeup_record_with_memo():
    event = parse_record(WAKEUP_RECORD)
    assert event.event_type == "WakeUp"
    assert event.memo == "Slept well."


def test_parse_unknown_type_and_fields():
    """未知の type / 未知フィールドが混在しても落ちず、raw_json に保持される。"""
    event = parse_record(UNKNOWN_RECORD)
    assert event.event_type == "FutureRecord"
    assert event.numeric_value == 12.5
    assert event.unit == "ml"
    assert json.loads(event.raw_json) == UNKNOWN_RECORD


def test_raw_json_keeps_non_ascii_as_is():
    record = dict(FORMULA_RECORD, memo="ミルク を 60ml 飲みました🍼")
    event = parse_record(record)
    assert event.memo == "ミルク を 60ml 飲みました🍼"
    # ensure_ascii=False なので日本語がそのまま保持される
    assert "ミルク" in event.raw_json
    assert json.loads(event.raw_json) == record


# ---------------------------------------------------------------------------
# parse_record: value / memo / datetime のバリエーション
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected_numeric", "expected_unit"),
    [
        ({"value": 120, "unit": "ml"}, 120.0, "ml"),          # 標準パターン
        ({"value": 6.25, "unit": "kg"}, 6.25, "kg"),          # 小数
        ({"value": 36.7}, 36.7, None),                        # unit なし
        ({"value": "many"}, None, None),                     # 数値でない value
        ({"value": True}, None, None),                       # bool は数値とみなさない
        ({"left": 12.3, "right": 12.2, "unit": "cm"}, None, "cm"),  # Foot 型 (left/right)
        ({"unit": "ml"}, None, "ml"),                         # value 欠損
        (300, 300.0, None),                                  # 数値単体
        ("60ml", None, None),                                 # 文字列単体
        (None, None, None),                                   # null
    ],
)
def test_extract_value_variants(value, expected_numeric, expected_unit):
    record = {"event_id": "v-1", "datetime": "2026-11-02T10:35:00.000Z", "type": "Test", "value": value}
    event = parse_record(record)
    assert event.numeric_value == expected_numeric
    assert event.unit == expected_unit


def test_extract_value_rejects_non_finite_numbers():
    """JSON の NaN/Infinity のような非有限値は数値として扱わない。"""
    import math

    for bad in (float("nan"), float("inf"), float("-inf")):
        record = {
            "event_id": "nf-1",
            "datetime": "2026-11-02T10:35:00Z",
            "type": "Formula",
            "value": {"value": bad, "unit": "ml"},
        }
        event = parse_record(record)
        assert event.numeric_value is None
        assert event.unit == "ml"


def test_memo_variants():
    base = {"event_id": "m-1", "datetime": "2026-11-02T10:35:00.000Z", "type": "Memo"}
    assert parse_record(dict(base, memo="hello")).memo == "hello"
    # memo が文字列でなければ None
    assert parse_record(dict(base, memo=123)).memo is None
    assert parse_record(dict(base, memo=None)).memo is None
    assert parse_record(base).memo is None


@pytest.mark.parametrize(
    ("datetime_raw", "expected"),
    [
        ("2026-11-02T10:35:00.000Z", datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)),
        ("2026-11-02T10:35:00Z", datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)),
        # タイムゾーン付きの値は UTC へ変換される
        ("2026-11-02T19:35:00+09:00", datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)),
        # タイムゾーンなしの値は UTC とみなされる
        ("2026-11-02T10:35:00", datetime(2026, 11, 2, 10, 35, tzinfo=timezone.utc)),
    ],
)
def test_datetime_parsing(datetime_raw, expected):
    record = {"event_id": "dt-1", "datetime": datetime_raw, "type": "Test"}
    event = parse_record(record)
    assert event.recorded_at == expected
    assert event.recorded_at.tzinfo is not None


# ---------------------------------------------------------------------------
# parse_record: 必須項目の検証
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        "not a dict",
        None,
        [],  # JSON オブジェクトでない
        {"datetime": "2026-11-02T10:35:00Z", "type": "Formula"},  # event_id 欠損
        {"event_id": "", "datetime": "2026-11-02T10:35:00Z", "type": "Formula"},  # 空 event_id
        {"event_id": 12345, "datetime": "2026-11-02T10:35:00Z", "type": "Formula"},  # 数値 event_id
        {"event_id": "a", "type": "Formula"},  # datetime 欠損
        {"event_id": "a", "datetime": "not-a-date", "type": "Formula"},  # 不正 datetime
        {"event_id": "a", "datetime": "2026-11-02T10:35:00Z"},  # type 欠損
    ],
)
def test_parse_record_rejects_malformed_records(record):
    with pytest.raises(ValueError):
        parse_record(record)


# ---------------------------------------------------------------------------
# parse_feed_payload: フィード全体の検証
# ---------------------------------------------------------------------------


def test_parse_feed_payload_all_types():
    events = parse_feed_payload(FEED_PAYLOAD)
    assert [event.event_type for event in events] == [
        "Formula",
        "BreastFeeding",
        "Poop",
        "Sleep",
        "WakeUp",
        "FutureRecord",
    ]
    # 並び順が維持される
    assert [event.event_id for event in events] == [r["event_id"] for r in FEED_PAYLOAD["records"]]


def test_parse_feed_payload_empty_records():
    events = parse_feed_payload({"schema_version": 1, "records": []})
    assert events == []


def test_parse_feed_payload_skips_malformed_records(caplog):
    """不良レコード 1 件でバッチ全体を落とさず、スキップして警告を出す。"""
    payload = {
        "schema_version": 1,
        "records": [
            {"event_id": "bad-1", "datetime": "oops", "type": "Formula"},
            FORMULA_RECORD,
            "not-a-record",
        ],
    }
    with caplog.at_level(logging.WARNING):
        events = parse_feed_payload(payload)
    assert [event.event_id for event in events] == [FORMULA_RECORD["event_id"]]
    assert "skipping malformed record at index 0" in caplog.text
    assert "skipping malformed record at index 2" in caplog.text
    assert "skipped 2 malformed record(s) out of 3" in caplog.text


def test_parse_feed_payload_rejects_non_object():
    with pytest.raises(FeedParseError):
        parse_feed_payload(["records"])


def test_parse_feed_payload_requires_records_array():
    with pytest.raises(FeedParseError):
        parse_feed_payload({"schema_version": 1, "records": "nope"})
    with pytest.raises(FeedParseError):
        parse_feed_payload({"schema_version": 1})


def test_parse_feed_payload_warns_on_unsupported_schema_version(caplog):
    payload = dict(FEED_PAYLOAD, schema_version=99)
    with caplog.at_level(logging.WARNING):
        events = parse_feed_payload(payload)
    assert len(events) == len(FEED_PAYLOAD["records"])
    assert "unsupported schema_version=99" in caplog.text


def test_parse_feed_payload_warns_on_missing_schema_version(caplog):
    payload = {k: v for k, v in FEED_PAYLOAD.items() if k != "schema_version"}
    with caplog.at_level(logging.WARNING):
        events = parse_feed_payload(payload)
    assert len(events) == len(FEED_PAYLOAD["records"])
    assert "no valid 'schema_version'" in caplog.text


def test_piyolog_event_is_frozen():
    event = parse_record(FORMULA_RECORD)
    with pytest.raises(Exception):
        event.event_id = "mutated"  # type: ignore[misc]
