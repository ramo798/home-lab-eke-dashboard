"""ダッシュボード表示用データの集計・タイムライン構築（設計書 03）。

DB 取得 (``storage.py``) と描画 (``renderer.py``) の中間にある純粋な変換
ロジック。イベント 0 件・未知の event_type・DB エラーでも例外を投げず、
テンプレートが描画できる ``DashboardData`` を返す。
"""

from __future__ import annotations

import json
import logging
import math
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping, Optional
from zoneinfo import ZoneInfo

import duckdb

from kindle_web.config import (
    MOCK_HUMIDITY_PCT,
    MOCK_TEMPERATURE_C,
    WebConfig,
)
from kindle_web.storage import (
    PiyologRecord,
    SensorReading,
    SensorSample,
    StorageError,
    connect_quack,
    default_queries_dir,
    fetch_last_milk_change,
    fetch_latest_sensor,
    fetch_recent_events,
    fetch_sensor_history,
    load_query,
)

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
SENSOR_WINDOW = timedelta(hours=12)

#: タイムラインの表示高（基準 1072×1448 の px）。この高さに収まる行数だけ表示する。
TIMELINE_MAX_HEIGHT_PX = 600
TIMELINE_ROW_HEIGHT_PX = 48
TIMELINE_DENSE_ROW_HEIGHT_PX = 33
DENSE_ROW_THRESHOLD = 20

EVENT_LABELS: dict[str, str] = {
    "Formula": "ミルク",
    "BreastFeeding": "母乳",
    "Sleep": "睡眠",
    "WakeUp": "起床",
    "Pee": "おしっこ",
    "Poop": "うんち",
    "Weight": "体重",
    "Height": "身長",
    "Temperature": "体温",
    "Medicine": "薬",
    "MedicineInjection": "薬",
    "Bath": "お風呂",
    "Pump": "搾乳",
    "ExpressedBreastMilk": "搾母乳",
    "Custom1": "ミルトン",
    "Memo": "メモ",
}

EVENT_CSS_CLASSES: dict[str, str] = {
    "Formula": "feed",
    "BreastFeeding": "feed",
    "Sleep": "sleep",
    "WakeUp": "sleep",
    "Pee": "diaper",
    "Poop": "diaper",
}

FEED_TYPES = ("Formula", "BreastFeeding")
DIAPER_TYPES = ("Pee", "Poop")

_WEEKDAYS_JA = ("月", "火", "水", "木", "金", "土", "日")

_DETAIL_VALUE_LABELS: dict[str, str] = {
    # うんち・おしっこの詳細（ぴよログの英語表現を日本語へ）
    "small": "少なめ",
    "medium": "普通",
    "large": "多め",
    "normal": "普通",
    "much": "多め",
    "a little": "少なめ",
    "soft": "ゆるめ",
    "hard": "硬め",
    "watery": "水っぽい",
    "yellow": "黄色",
    "green": "緑色",
    "brown": "茶色",
    "black": "黒色",
    "red": "赤色",
    "white": "白色",
    "orange": "オレンジ色",
    "left": "左",
    "right": "右",
    "both": "両方",
}

_DETAIL_KEYS_JA: dict[str, str] = {
    "amount": "量",
    "hardness": "硬さ",
    "color": "色",
    "left": "左",
    "right": "右",
    "duration": "時間",
    "note": "メモ",
    "temperature": "体温",
}

_UNIT_LABELS: dict[str, str] = {
    "ml": "ml",
    "min": "分",
    "g": "g",
    "kg": "kg",
    "cm": "cm",
    "%": "%",
    "℃": "℃",
    "°C": "℃",
}


@dataclass(frozen=True)
class TimelineRow:
    """タイムライン 1 行分の表示用データ。"""

    time_label: str
    sub_time_label: str
    badge: str
    value: str
    memo: str
    css_class: str


@dataclass(frozen=True)
class SensorDisplay:
    """温湿度センサー枠の表示用データ。"""

    temperature_label: str
    humidity_label: str
    detail: str
    is_mock: bool


@dataclass(frozen=True)
class SensorChartSeries:
    """グラフ 1 系列（計測器 1 台）分の正規化座標。

    座標は ``(x, y)`` ともに 0.0〜1.0。``y=0`` が軸の下限、``y=1`` が上限。
    """

    device_id: str
    label: str
    style: str  # solid / dashed / dotted / dashdot
    marker: str  # circle / square / triangle / diamond
    temp_points: tuple[tuple[float, float], ...]
    humidity_points: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class SensorChart:
    """室内温湿度の 12 時間推移グラフ用データ。"""

    series: tuple[SensorChartSeries, ...]
    temp_min: float
    temp_max: float
    humidity_min: float
    humidity_max: float
    temp_ticks: tuple[tuple[float, str], ...]
    humidity_ticks: tuple[tuple[float, str], ...]
    time_ticks: tuple[tuple[float, str], ...]
    is_mock: bool



_SERIES_STYLES = ("solid", "dashed", "dotted", "dashdot")
_SERIES_MARKERS = ("circle", "square", "triangle", "diamond")

#: 実データがないときにグラフへ表示する仮系列
#: (device_id, temp_base, temp_amp, temp_phase, humidity_base, humidity_amp, humidity_phase)
_MOCK_SENSOR_SPECS = (
    ("寝室", 23.4, 1.1, 0.0, 50.0, 4.5, 0.0),
    ("リビング", 25.2, 1.4, 1.1, 44.0, 3.5, 0.8),
)


@dataclass(frozen=True)
class DashboardData:
    """テンプレートへ渡すダッシュボード全体の表示用データ。"""

    date_label: str
    weekday_label: str
    updated_label: str
    display_tz: str
    rows: tuple[TimelineRow, ...]
    last_feed_elapsed: str
    last_feed_detail: str
    milk_total_label: str
    milk_count_label: str
    diaper_count_label: str
    diaper_detail_label: str
    milk_change_label: str
    sensor: SensorDisplay
    sensor_chart: SensorChart
    kindle_battery_label: str
    error_message: Optional[str] = None
    is_empty: bool = False
    dense: bool = False
    rows_total: int = 0


def _fmt_number(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value)):,}"
    return f"{value:,.1f}"


def _translate_detail(value: object) -> str:
    if isinstance(value, str):
        key = value.strip()
        return _DETAIL_VALUE_LABELS.get(key.lower(), key)
    if isinstance(value, bool):
        return "はい" if value else "いいえ"
    if isinstance(value, (int, float)):
        return _fmt_number(float(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _parse_raw_json(raw_json: str) -> dict:
    try:
        parsed = json.loads(raw_json) if raw_json else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _format_value(record: PiyologRecord, raw: Mapping[str, object]) -> str:
    if record.numeric_value is not None:
        number = _fmt_number(record.numeric_value)
        if not record.unit:
            return number
        unit = _UNIT_LABELS.get(record.unit, record.unit)
        if unit in ("分", "℃", "%"):
            return f"{number}{unit}"
        return f"{number} {unit}"
    raw_value = raw.get("value")
    if isinstance(raw_value, dict):
        raw_value = raw_value.get("value")
    if raw_value is not None and not isinstance(raw_value, (dict, list, bool)):
        return str(raw_value)
    return ""


def _format_detail_pairs(details: Mapping[str, object]) -> str:
    parts: list[str] = []
    for key, value in details.items():
        if value is None or value == "":
            continue
        label = _DETAIL_KEYS_JA.get(key, key)
        parts.append(f"{label}: {_translate_detail(value)}")
    return " / ".join(parts)


def _describe_memo(record: PiyologRecord, raw: Mapping[str, object]) -> str:
    parts: list[str] = []
    details = raw.get("details")
    if isinstance(details, Mapping) and details:
        if record.event_type == "Poop":
            # うんちは量・硬さ・色の順で読みやすく並べる
            ordered: list[str] = []
            for key in ("amount", "hardness", "color"):
                if key in details and details[key] not in (None, ""):
                    ordered.append(_translate_detail(details[key]))
            for key, value in details.items():
                if key not in ("amount", "hardness", "color") and value not in (None, ""):
                    ordered.append(f"{_DETAIL_KEYS_JA.get(key, key)}: {_translate_detail(value)}")
            if ordered:
                parts.append(" / ".join(ordered))
        else:
            formatted = _format_detail_pairs(details)
            if formatted:
                parts.append(formatted)

    if record.memo and record.memo.strip():
        parts.append(record.memo.strip())

    # 未知のイベントも情報を落とさない: 既知キー以外のトップレベル項目を表示
    if record.event_type not in EVENT_LABELS:
        ignored = {
            "event_id",
            "datetime",
            "type",
            "value",
            "details",
            "memo",
        }
        extras = []
        for key, value in raw.items():
            if key in ignored or value is None or value == "":
                continue
            extras.append(f"{key}: {_translate_detail(value)}")
        if extras:
            parts.append(" / ".join(extras))

    text = " ／ ".join(part for part in parts if part)
    if len(text) > 140:
        text = text[:139] + "…"
    return text


def _event_row(record: PiyologRecord, tz: ZoneInfo) -> TimelineRow:
    local_time = record.recorded_at.astimezone(tz)
    raw = _parse_raw_json(record.raw_json)
    event_type = record.event_type or "不明"
    return TimelineRow(
        time_label=local_time.strftime("%m/%d %H:%M"),
        sub_time_label="",
        badge=EVENT_LABELS.get(event_type, event_type),
        value=_format_value(record, raw),
        memo=_describe_memo(record, raw),
        css_class=EVENT_CSS_CLASSES.get(event_type, "other"),
    )


def _format_duration(duration: timedelta) -> str:
    total_minutes = max(0, int(duration.total_seconds() // 60))
    hours, minutes = divmod(total_minutes, 60)
    if hours and minutes:
        return f"{hours}時間{minutes}分"
    if hours:
        return f"{hours}時間"
    return f"{minutes}分"


def _sleep_row(
    sleep_record: PiyologRecord,
    end_time: datetime,
    *,
    wake_record: Optional[PiyologRecord],
    ongoing: bool,
    tz: ZoneInfo,
) -> TimelineRow:
    start_local = sleep_record.recorded_at.astimezone(tz)
    end_local = end_time.astimezone(tz)
    duration = end_time - sleep_record.recorded_at
    if duration.total_seconds() < 0:
        duration = timedelta(0)
    memos = []
    if ongoing:
        memos.append("就寝中")
    if sleep_record.memo and sleep_record.memo.strip():
        memos.append(sleep_record.memo.strip())
    if wake_record is not None and wake_record.memo and wake_record.memo.strip():
        memos.append(wake_record.memo.strip())
    if ongoing:
        sub_time_label = "→ 就寝中"
    elif end_local.date() != start_local.date():
        sub_time_label = f"→ {end_local.strftime('%m/%d %H:%M')}"
    else:
        sub_time_label = f"→ {end_local.strftime('%H:%M')}"
    return TimelineRow(
        time_label=start_local.strftime("%m/%d %H:%M"),
        sub_time_label=sub_time_label,
        badge="睡眠",
        value=_format_duration(duration),
        memo=" ／ ".join(memos),
        css_class="sleep",
    )


def build_timeline_rows(
    records: list[PiyologRecord], *, now: datetime, tz: ZoneInfo
) -> list[TimelineRow]:
    """イベント列を表示用タイムライン行（新しい順）へ変換する。

    - ``Sleep``〜``WakeUp`` は 1 行の睡眠ブロックにまとめ、時間を表示する。
    - ``WakeUp`` に対応する ``Sleep`` がない場合はそのまま 1 行として表示する。
    - 対応する ``WakeUp`` がない ``Sleep`` は現在時刻まで「就寝中」として表示する。
    - 未知の ``event_type`` はそのままバッジに表示する。
    """
    ordered = sorted(records, key=lambda r: (r.recorded_at, r.event_id))
    rows_asc: list[TimelineRow] = []
    pending_sleep: Optional[PiyologRecord] = None

    for record in ordered:
        if record.event_type == "Sleep":
            if pending_sleep is not None:
                rows_asc.append(
                    _sleep_row(
                        pending_sleep,
                        record.recorded_at,
                        wake_record=None,
                        ongoing=False,
                        tz=tz,
                    )
                )
            pending_sleep = record
            continue
        if record.event_type == "WakeUp" and pending_sleep is not None:
            rows_asc.append(
                _sleep_row(
                    pending_sleep,
                    record.recorded_at,
                    wake_record=record,
                    ongoing=False,
                    tz=tz,
                )
            )
            pending_sleep = None
            continue
        rows_asc.append(_event_row(record, tz))

    if pending_sleep is not None:
        end_time = now if now >= pending_sleep.recorded_at else pending_sleep.recorded_at
        rows_asc.append(
            _sleep_row(
                pending_sleep,
                end_time,
                wake_record=None,
                ongoing=True,
                tz=tz,
            )
        )

    return list(reversed(rows_asc))


def format_elapsed(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}分前"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}時間{mins}分前" if mins else f"{hours}時間前"
    days, rem_hours = divmod(hours, 24)
    if rem_hours:
        return f"{days}日{rem_hours}時間前"
    return f"{days}日前"


def _build_sensor_display(reading: Optional[SensorReading], tz: ZoneInfo) -> SensorDisplay:
    if reading is not None and (
        reading.temperature_c is not None or reading.humidity_pct is not None
    ):
        temperature_label = (
            f"{reading.temperature_c:.1f}℃"
            if reading.temperature_c is not None
            else "--℃"
        )
        humidity_label = (
            f"{reading.humidity_pct:.0f}%" if reading.humidity_pct is not None else "--%"
        )
        local_time = reading.recorded_at.astimezone(tz).strftime("%m/%d %H:%M")
        device = reading.device_id or "sensor"
        return SensorDisplay(
            temperature_label=temperature_label,
            humidity_label=humidity_label,
            detail=f"{device} ／ {local_time}",
            is_mock=False,
        )
    return SensorDisplay(
        temperature_label=f"{MOCK_TEMPERATURE_C:.1f}℃",
        humidity_label=f"{MOCK_HUMIDITY_PCT:.0f}%",
        detail="センサー未接続 (仮)",
        is_mock=True,
    )


def _nice_bounds(values: list[float], step: float) -> tuple[float, float]:
    """値域を ``step`` 刻みの切りのよい下限・上限へ広げる（目盛中央をきれいにする）。"""
    lo = math.floor(min(values) / step) * step
    hi = math.ceil(max(values) / step) * step
    steps = round((hi - lo) / step)
    if steps < 2:
        hi = lo + 2 * step
    elif steps % 2 == 1:
        hi += step
    return lo, hi


def _format_temp_tick(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value))}℃"
    return f"{value:.1f}℃"


def _mock_sensor_samples(now: datetime) -> list[SensorSample]:
    """実データがないときに表示する仮の 12 時間系列（30 分刻み、25 点）。"""
    start = now - SENSOR_WINDOW
    count = 24  # 30 分刻みで 12 時間 → 25 点
    samples: list[SensorSample] = []
    for (
        device_id,
        temp_base,
        temp_amp,
        temp_phase,
        hum_base,
        hum_amp,
        hum_phase,
    ) in _MOCK_SENSOR_SPECS:
        for i in range(count + 1):
            frac = i / count
            angle = 2.0 * math.pi * frac
            ts = start + SENSOR_WINDOW * frac
            temperature = temp_base + temp_amp * math.sin(angle + temp_phase)
            humidity = hum_base + hum_amp * math.sin(angle + hum_phase)
            samples.append(
                SensorSample(
                    recorded_at=ts,
                    device_id=device_id,
                    temperature_c=round(temperature, 1),
                    humidity_pct=round(humidity, 1),
                )
            )
    return samples


def build_sensor_chart(
    samples: list[SensorSample], *, now: datetime, tz: ZoneInfo
) -> SensorChart:
    """計測器別の温湿度系列を 12 時間グラフ用に正規化する。

    実データがなければ仮系列（``is_mock=True``）へフォールバックする。
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    end = now.astimezone(timezone.utc)
    start = end - SENSOR_WINDOW
    span = (end - start).total_seconds() or 1.0

    grouped: dict[str, list[SensorSample]] = {}
    for sample in samples:
        if sample.recorded_at < start or sample.recorded_at > end:
            continue
        if sample.temperature_c is None and sample.humidity_pct is None:
            continue
        key = sample.device_id or "sensor"
        grouped.setdefault(key, []).append(sample)

    raw_series: list[tuple[str, list[SensorSample]]] = []
    for device_id in sorted(grouped):
        points = sorted(grouped[device_id], key=lambda s: s.recorded_at)
        if points:
            raw_series.append((device_id, points))

    is_mock = not raw_series
    if is_mock:
        mock_grouped: dict[str, list[SensorSample]] = {}
        for sample in _mock_sensor_samples(end):
            mock_grouped.setdefault(sample.device_id, []).append(sample)
        raw_series = [(device_id, mock_grouped[device_id]) for device_id in mock_grouped]

    temps = [
        s.temperature_c
        for _, pts in raw_series
        for s in pts
        if s.temperature_c is not None
    ]
    hums = [
        s.humidity_pct
        for _, pts in raw_series
        for s in pts
        if s.humidity_pct is not None
    ]

    if temps:
        temp_step = 1.0 if max(temps) - min(temps) <= 12.0 else 2.0
        temp_min, temp_max = _nice_bounds(temps, temp_step)
    else:
        temp_step = 5.0
        temp_min, temp_max = 0.0, 40.0

    if hums:
        hum_step = 5.0 if max(hums) - min(hums) <= 40.0 else 10.0
        hum_min, hum_max = _nice_bounds(hums, hum_step)
    else:
        hum_step = 10.0
        hum_min, hum_max = 0.0, 100.0

    temp_span = (temp_max - temp_min) or 1.0
    hum_span = (hum_max - hum_min) or 1.0

    series: list[SensorChartSeries] = []
    for index, (device_id, pts) in enumerate(raw_series):
        temp_points: list[tuple[float, float]] = []
        hum_points: list[tuple[float, float]] = []
        for sample in pts:
            x = (sample.recorded_at - start).total_seconds() / span
            x = min(1.0, max(0.0, x))
            if sample.temperature_c is not None:
                y = (sample.temperature_c - temp_min) / temp_span
                temp_points.append((x, min(1.0, max(0.0, y))))
            if sample.humidity_pct is not None:
                y = (sample.humidity_pct - hum_min) / hum_span
                hum_points.append((x, min(1.0, max(0.0, y))))
        series.append(
            SensorChartSeries(
                device_id=device_id,
                label=device_id or f"計測器{index + 1}",
                style=_SERIES_STYLES[index % len(_SERIES_STYLES)],
                marker=_SERIES_MARKERS[index % len(_SERIES_MARKERS)],
                temp_points=tuple(temp_points),
                humidity_points=tuple(hum_points),
            )
        )

    temp_mid = (temp_min + temp_max) / 2.0
    hum_mid = (hum_min + hum_max) / 2.0
    temp_ticks = (
        (0.0, _format_temp_tick(temp_min)),
        (0.5, _format_temp_tick(temp_mid)),
        (1.0, _format_temp_tick(temp_max)),
    )
    humidity_ticks = (
        (0.0, f"{hum_min:.0f}%"),
        (0.5, f"{hum_mid:.0f}%"),
        (1.0, f"{hum_max:.0f}%"),
    )
    time_ticks = tuple(
        (
            i / 4.0,
            (start + SENSOR_WINDOW * (i / 4.0)).astimezone(tz).strftime("%H:%M"),
        )
        for i in range(5)
    )

    return SensorChart(
        series=tuple(series),
        temp_min=temp_min,
        temp_max=temp_max,
        humidity_min=hum_min,
        humidity_max=hum_max,
        temp_ticks=temp_ticks,
        humidity_ticks=humidity_ticks,
        time_ticks=time_ticks,
        is_mock=is_mock,
    )


def build_dashboard_data(
    records: list[PiyologRecord],
    sensor_reading: Optional[SensorReading],
    *,
    now: datetime,
    tz: ZoneInfo,
    display_tz: str,
    error_message: Optional[str] = None,
    last_milk_change: Optional[datetime] = None,
    sensor_history: Optional[list[SensorSample]] = None,
    kindle_battery_pct: Optional[float] = None,
) -> DashboardData:
    """取得済みレコードからテンプレート用の ``DashboardData`` を構築する。"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    local_now = now.astimezone(tz)
    today = local_now.date()

    rows = build_timeline_rows(records, now=now, tz=tz)
    rows_total = len(rows)
    dense = rows_total > DENSE_ROW_THRESHOLD
    row_height = TIMELINE_DENSE_ROW_HEIGHT_PX if dense else TIMELINE_ROW_HEIGHT_PX
    max_rows = max(1, TIMELINE_MAX_HEIGHT_PX // row_height)
    rows = rows[:max_rows]

    feed_records = [r for r in records if r.event_type in FEED_TYPES]
    if feed_records:
        last_feed = max(feed_records, key=lambda r: r.recorded_at)
        last_feed_elapsed = format_elapsed(now - last_feed.recorded_at)
        last_feed_local = last_feed.recorded_at.astimezone(tz).strftime("%H:%M")
        value = _format_value(last_feed, _parse_raw_json(last_feed.raw_json))
        label = EVENT_LABELS.get(last_feed.event_type, last_feed.event_type)
        detail_parts = [last_feed_local, label]
        if value:
            detail_parts.append(value)
        last_feed_detail = " ".join(detail_parts)
    else:
        last_feed_elapsed = "記録なし"
        last_feed_detail = "直近24時間"

    today_records = [r for r in records if r.recorded_at.astimezone(tz).date() == today]

    formula_today = [
        r
        for r in today_records
        if r.event_type == "Formula" and r.numeric_value is not None
    ]
    milk_total = sum(r.numeric_value or 0.0 for r in formula_today)
    milk_count = sum(1 for r in today_records if r.event_type == "Formula")
    milk_total_label = f"{_fmt_number(milk_total)} ml"
    milk_count_label = f"{milk_count}回"

    pee_count = sum(1 for r in today_records if r.event_type == "Pee")
    poop_count = sum(1 for r in today_records if r.event_type == "Poop")
    diaper_total = pee_count + poop_count
    diaper_count_label = f"{diaper_total}回"
    diaper_detail_label = f"おしっこ {pee_count} ／ うんち {poop_count}"

    # 「ミルトン」（粉ミルクの交換 = Custom1）の最新記録（24h 窓外も含む）
    if last_milk_change is not None:
        milk_change_label = last_milk_change.astimezone(tz).strftime("%m/%d %H:%M")
    else:
        milk_change_label = "記録なし"

    sensor = _build_sensor_display(sensor_reading, tz)
    sensor_chart = build_sensor_chart(sensor_history or [], now=now, tz=tz)
    if kindle_battery_pct is not None:
        kindle_battery_label = f"電池 {kindle_battery_pct:.0f}%"
    else:
        kindle_battery_label = "電池 --%"
    weekday = _WEEKDAYS_JA[local_now.weekday()]
    date_label = f"{local_now.month}月{local_now.day}日"
    updated_label = local_now.strftime("%H:%M")

    return DashboardData(
        date_label=date_label,
        weekday_label=weekday,
        updated_label=updated_label,
        display_tz=display_tz,
        rows=tuple(rows),
        last_feed_elapsed=last_feed_elapsed,
        last_feed_detail=last_feed_detail,
        milk_total_label=milk_total_label,
        milk_count_label=milk_count_label,
        diaper_count_label=diaper_count_label,
        diaper_detail_label=diaper_detail_label,
        milk_change_label=milk_change_label,
        sensor=sensor,
        sensor_chart=sensor_chart,
        kindle_battery_label=kindle_battery_label,
        error_message=error_message,
        is_empty=(not rows and not error_message),
        dense=dense,
        rows_total=rows_total,
    )


class KindleBatteryStore:
    """Kindle クライアントから報告された本体バッテリー残量（%）の最新値を保持する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pct: Optional[float] = None

    def update(self, pct: float) -> bool:
        """残量（0〜100）を更新し、表示が変わる程度に変化したら True を返す。"""
        value = max(0.0, min(100.0, float(pct)))
        with self._lock:
            changed = self._pct is None or abs(self._pct - value) >= 0.5
            self._pct = value
            return changed

    def get(self) -> Optional[float]:
        with self._lock:
            return self._pct


def load_dashboard_data(
    config: WebConfig,
    *,
    conn: Optional[duckdb.DuckDBPyConnection] = None,
    now: Optional[datetime] = None,
    queries_dir: Optional[Path | str] = None,
    connect_fn: Optional[Callable[[WebConfig], duckdb.DuckDBPyConnection]] = None,
    kindle_battery_pct: Optional[float] = None,
) -> DashboardData:
    """DuckDB からデータを取得して ``DashboardData`` を返す。

    ``conn`` を渡すとその接続を再利用し（テスト用インメモリ DuckDB 注入）、
    クローズしない。渡さない場合は ``connect_fn`` または ``connect_quack`` で
    毎回接続を開き、必ず閉じる。DB エラー時も例外を外へ出さず、scrub 済みの
    エラーメッセージを持つエラー状態の ``DashboardData`` を返す。
    """
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_utc = now_utc.astimezone(timezone.utc)
    tz = ZoneInfo(config.display_tz)
    qdir = Path(queries_dir) if queries_dir is not None else default_queries_dir()

    active_conn = conn
    opened_conn = None
    records: list[PiyologRecord] = []
    sensor_reading: Optional[SensorReading] = None
    sensor_history: list[SensorSample] = []
    last_milk_change: Optional[datetime] = None
    error_message: Optional[str] = None

    if active_conn is None:
        opener = connect_fn or connect_quack
        try:
            active_conn = opener(config)
            opened_conn = active_conn
        except Exception as exc:  # noqa: BLE001 - エラー画面にフォールバックする
            error_message = config.scrub(f"{type(exc).__name__}: {exc}")
            logger.warning("failed to connect to database: %s", error_message)
            active_conn = None

    if active_conn is not None:
        try:
            try:
                events_query = load_query(qdir, "recent_events.sql")
                records = fetch_recent_events(
                    active_conn,
                    table=config.piyolog_table,
                    since=now_utc - WINDOW,
                    until=now_utc,
                    query_text=events_query,
                    scrub=config.scrub,
                )
            except Exception as exc:  # noqa: BLE001
                error_message = config.scrub(f"{type(exc).__name__}: {exc}")
                logger.warning("failed to fetch piyolog events: %s", error_message)

            try:
                sensor_query = load_query(qdir, "latest_sensor.sql")
                sensor_reading = fetch_latest_sensor(
                    active_conn,
                    table=config.sensor_table,
                    query_text=sensor_query,
                    scrub=config.scrub,
                )
            except Exception as exc:  # noqa: BLE001 - センサー未実装は仮値へ
                sensor_reading = None
                logger.info(
                    "sensor reading unavailable, using mock: %s: %s",
                    type(exc).__name__,
                    config.scrub(str(exc)),
                )
            try:
                history_query = load_query(qdir, "sensor_history.sql")
                sensor_history = fetch_sensor_history(
                    active_conn,
                    table=config.sensor_table,
                    since=now_utc - SENSOR_WINDOW,
                    until=now_utc,
                    query_text=history_query,
                    scrub=config.scrub,
                )
            except Exception as exc:  # noqa: BLE001 - 履歴未実装は仮グラフへ
                sensor_history = []
                logger.info(
                    "sensor history unavailable, using mock: %s: %s",
                    type(exc).__name__,
                    config.scrub(str(exc)),
                )
            try:
                milk_change_query = load_query(qdir, "latest_milk_change.sql")
                last_milk_change = fetch_last_milk_change(
                    active_conn,
                    table=config.piyolog_table,
                    query_text=milk_change_query,
                    scrub=config.scrub,
                )
            except Exception as exc:  # noqa: BLE001 - 取得失敗時は「記録なし」へフォールバック
                logger.warning(
                    "failed to fetch last milk change: %s: %s",
                    type(exc).__name__,
                    config.scrub(str(exc)),
                )
        finally:
            if opened_conn is not None:
                try:
                    opened_conn.close()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "error while closing database connection: %s: %s",
                        type(exc).__name__,
                        config.scrub(str(exc)),
                    )

    data = build_dashboard_data(
        records,
        sensor_reading,
        now=now_utc,
        tz=tz,
        display_tz=config.display_tz,
        error_message=error_message,
        last_milk_change=last_milk_change,
        sensor_history=sensor_history,
        kindle_battery_pct=kindle_battery_pct,
    )
    if error_message is not None:
        # error_message は scrub 済みだが、念のため最終防護線を通す
        data = DashboardData(
            **{
                **data.__dict__,
                "error_message": config.scrub(data.error_message),
            }
        )
    return data


class DashboardRepository:
    """リクエストごとに DB から最新の ``DashboardData`` を取得するリポジトリ。"""

    def __init__(
        self,
        config: WebConfig,
        *,
        connect_fn: Optional[Callable[[WebConfig], duckdb.DuckDBPyConnection]] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        queries_dir: Optional[Path | str] = None,
        battery_store: Optional[KindleBatteryStore] = None,
    ) -> None:
        self._config = config
        self._connect_fn = connect_fn
        self._now_fn = now_fn
        self._queries_dir = queries_dir
        self._battery_store = battery_store

    def set_battery_store(self, battery_store: KindleBatteryStore) -> None:
        self._battery_store = battery_store

    def fetch(self) -> DashboardData:
        battery_pct = (
            self._battery_store.get() if self._battery_store is not None else None
        )
        return load_dashboard_data(
            self._config,
            now=self._now_fn() if self._now_fn is not None else None,
            queries_dir=self._queries_dir,
            connect_fn=self._connect_fn,
            kindle_battery_pct=battery_pct,
        )
