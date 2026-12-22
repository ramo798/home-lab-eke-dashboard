"""テスト共通設定とフィクスチャ。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from kindle_web.config import WebConfig  # noqa: E402
from kindle_web.dashboard import build_dashboard_data  # noqa: E402
from kindle_web.storage import PiyologRecord, SensorReading  # noqa: E402

PIYOLOG_DDL = """
CREATE TABLE IF NOT EXISTS piyolog_events (
    event_id      VARCHAR PRIMARY KEY,
    recorded_at   TIMESTAMPTZ NOT NULL,
    event_type    VARCHAR NOT NULL,
    numeric_value DOUBLE,
    unit          VARCHAR,
    memo          VARCHAR,
    raw_json      JSON NOT NULL,
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT current_timestamp
)
"""

SENSOR_DDL = """
CREATE TABLE IF NOT EXISTS sensor_readings (
    recorded_at   TIMESTAMPTZ NOT NULL,
    device_id     VARCHAR NOT NULL,
    temperature_c DOUBLE,
    humidity_pct  DOUBLE,
    battery_pct   DOUBLE,
    rssi          INTEGER,
    raw_json      JSON,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (device_id, recorded_at)
)
"""


@pytest.fixture()
def web_config() -> WebConfig:
    return WebConfig(
        width=1072,
        height=1448,
        display_tz="Asia/Tokyo",
        render_cache_seconds=60.0,
        quack_host="db",
        quack_port=9494,
        quack_token="super-secret-token-123",
        quack_disable_ssl=True,
        piyolog_table="piyolog_events",
        sensor_table="sensor_readings",
    )


@pytest.fixture()
def memory_conn():
    conn = duckdb.connect()
    conn.execute(PIYOLOG_DDL)
    conn.execute(SENSOR_DDL)
    try:
        yield conn
    finally:
        conn.close()


def insert_event(
    conn,
    event_id: str,
    recorded_at: datetime,
    event_type: str,
    *,
    numeric_value: float | None = None,
    unit: str | None = None,
    memo: str | None = None,
    raw: dict | None = None,
) -> None:
    if raw is None:
        raw = {
            "event_id": event_id,
            "datetime": recorded_at.astimezone(timezone.utc).isoformat(),
            "type": event_type,
        }
    conn.execute(
        """
        INSERT INTO piyolog_events
            (event_id, recorded_at, event_type, numeric_value, unit, memo, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, CAST(? AS JSON))
        """,
        [
            event_id,
            recorded_at,
            event_type,
            numeric_value,
            unit,
            memo,
            json.dumps(raw, ensure_ascii=False),
        ],
    )


def insert_sensor(
    conn,
    recorded_at: datetime,
    device_id: str,
    temperature_c: float | None,
    humidity_pct: float | None,
) -> None:
    conn.execute(
        """
        INSERT INTO sensor_readings (recorded_at, device_id, temperature_c, humidity_pct)
        VALUES (?, ?, ?, ?)
        """,
        [recorded_at, device_id, temperature_c, humidity_pct],
    )


@pytest.fixture()
def sample_data():
    """描画確認用のモックダッシュボード（日本語・睡眠・未知イベント含む）。"""

    def _make(
        *,
        now: datetime | None = None,
        include_sensor: bool = True,
        error_message: str | None = None,
    ):
        now = now or datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc)  # JST 16:30
        records = [
            PiyologRecord(
                event_id="e01",
                recorded_at=datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),  # JST 20:00 (前日)
                event_type="Formula",
                numeric_value=100.0,
                unit="ml",
                memo=None,
                raw_json=json.dumps({"event_id": "e01", "type": "Formula"}),
            ),
            PiyologRecord(
                event_id="e02",
                recorded_at=datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc),  # JST 02:00 睡眠開始
                event_type="Sleep",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps({"event_id": "e02", "type": "Sleep"}),
            ),
            PiyologRecord(
                event_id="e03",
                recorded_at=datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc),  # JST 03:30 起床
                event_type="WakeUp",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps({"event_id": "e03", "type": "WakeUp"}),
            ),
            PiyologRecord(
                event_id="e04",
                recorded_at=datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc),  # JST 08:00
                event_type="Formula",
                numeric_value=120.0,
                unit="ml",
                memo="よく飲む",
                raw_json=json.dumps({"event_id": "e04", "type": "Formula"}),
            ),
            PiyologRecord(
                event_id="e05",
                recorded_at=datetime(2026, 12, 16, 0, 15, tzinfo=timezone.utc),  # JST 09:15
                event_type="Poop",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps(
                    {
                        "event_id": "e05",
                        "type": "Poop",
                        "details": {"amount": "normal", "hardness": "soft", "color": "yellow"},
                    }
                ),
            ),
            PiyologRecord(
                event_id="e06",
                recorded_at=datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc),  # JST 10:00
                event_type="Pee",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps({"event_id": "e06", "type": "Pee"}),
            ),
            PiyologRecord(
                event_id="e07",
                recorded_at=datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc),  # JST 11:00
                event_type="Formula",
                numeric_value=140.0,
                unit="ml",
                memo=None,
                raw_json=json.dumps({"event_id": "e07", "type": "Formula"}),
            ),
            PiyologRecord(
                event_id="e08",
                recorded_at=datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc),  # JST 13:00
                event_type="Weight",
                numeric_value=3200.0,
                unit="g",
                memo=None,
                raw_json=json.dumps({"event_id": "e08", "type": "Weight"}),
            ),
            PiyologRecord(
                event_id="e09",
                recorded_at=datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc),  # JST 15:00
                event_type="BreastFeeding",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps({"event_id": "e09", "type": "BreastFeeding"}),
            ),
            PiyologRecord(
                event_id="e10",
                recorded_at=datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc),  # JST 15:30
                event_type="UnknownFutureType",
                numeric_value=42.0,
                unit="g",
                memo="memo <b>bold</b>",
                raw_json=json.dumps(
                    {
                        "event_id": "e10",
                        "type": "UnknownFutureType",
                        "details": {"note": "詳細"},
                    },
                    ensure_ascii=False,
                ),
            ),
            PiyologRecord(
                event_id="e11",
                recorded_at=datetime(2026, 12, 16, 6, 50, tzinfo=timezone.utc),  # JST 15:50 就寝中
                event_type="Sleep",
                numeric_value=None,
                unit=None,
                memo=None,
                raw_json=json.dumps({"event_id": "e11", "type": "Sleep"}),
            ),
        ]
        sensor = None
        if include_sensor:
            sensor = SensorReading(
                recorded_at=datetime(2026, 12, 16, 7, 25, tzinfo=timezone.utc),
                device_id="bedroom",
                temperature_c=22.34,
                humidity_pct=48.6,
            )
        return build_dashboard_data(
            records,
            sensor,
            now=now,
            tz=ZoneInfo("Asia/Tokyo"),
            display_tz="Asia/Tokyo",
            error_message=error_message,
            last_milk_change=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),  # JST 12/15 21:00
        )

    return _make
