"""ぴよログ データフィード JSON のパース・正規化（設計書 02 §3.3）。

各 record を :class:`PiyologEvent` dataclass へ変換する。将来ぴよログ側に
新フィールド・新種別が追加されても落ちないよう、未知のキーは無視しつつ
``raw_json`` に丸ごと保持する。
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Mapping, Optional, Tuple, Union

logger = logging.getLogger(__name__)

#: 現行のデータ仕様バージョン（これ以外は警告付きで処理を試みる）
SUPPORTED_SCHEMA_VERSION = 1


class FeedParseError(Exception):
    """フィードの JSON 構造がデータフィード仕様に適合しない。"""


@dataclass(frozen=True)
class PiyologEvent:
    """正規化済みのぴよログ記録 1 件分。"""

    event_id: str
    # UTC のタイムゾーン付き datetime
    recorded_at: datetime
    event_type: str
    numeric_value: Optional[float]
    unit: Optional[str]
    memo: Optional[str]
    # 元の record JSON 全体（未知フィールドも含めて保持）
    raw_json: str


def _parse_utc_datetime(value: str) -> Optional[datetime]:
    """UTC ISO 8601 日時文字列をタイムゾーン付き ``datetime`` にパースする。

    - 末尾 ``Z`` を ``+00:00`` に置換して ``fromisoformat`` で解釈する
    - タイムゾーンなしの値は UTC とみなす
    - 解釈失敗時は ``None`` を返す
    """
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _extract_value(value: object) -> Tuple[Optional[float], Optional[str]]:
    """record の ``value`` を (numeric_value, unit) に正規化する（設計書 §3.3）。

    - dict で ``"value"`` が数値なら ``float``（それ以外は ``None``）
    - 数値単体も ``float``
    - ``unit`` は dict かつ文字列の場合のみ採用
    - ``Foot`` 型のような ``left``/``right`` 構造は unit のみ採り、数値は持たない
    - ``bool`` は数値とみなさない
    """
    if isinstance(value, Mapping):
        unit = value.get("unit")
        unit = unit if isinstance(unit, str) else None
        inner = value.get("value")
        if isinstance(inner, bool):
            return None, unit
        if isinstance(inner, (int, float)):
            number = float(inner)
            # JSON の NaN/Infinity のような非有限値は数値として扱わない
            if not math.isfinite(number):
                return None, unit
            return number, unit
        return None, unit
    if isinstance(value, bool):
        return None, None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None, None
        return number, None
    return None, None


def parse_record(record: object) -> PiyologEvent:
    """record オブジェクト 1 件を :class:`PiyologEvent` に変換する。

    必須項目（event_id / datetime / type）が欠落・不正な場合は ``ValueError``
    を送出する。未知のキーは無視するが ``raw_json`` には保持する。
    """
    if not isinstance(record, Mapping):
        raise ValueError("record must be a JSON object")

    event_id = record.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("required field 'event_id' is missing or not a string")

    datetime_raw = record.get("datetime")
    if not isinstance(datetime_raw, str):
        raise ValueError("required field 'datetime' is missing or not a string")
    recorded_at = _parse_utc_datetime(datetime_raw)
    if recorded_at is None:
        raise ValueError(f"field 'datetime' is not an ISO 8601 timestamp: {datetime_raw!r}")

    event_type = record.get("type")
    if not isinstance(event_type, str) or not event_type:
        raise ValueError("required field 'type' is missing or not a string")

    numeric_value, unit = _extract_value(record.get("value"))

    memo = record.get("memo")
    memo = memo if isinstance(memo, str) else None

    raw_json = json.dumps(record, ensure_ascii=False)

    return PiyologEvent(
        event_id=event_id,
        recorded_at=recorded_at,
        event_type=event_type,
        numeric_value=numeric_value,
        unit=unit,
        memo=memo,
        raw_json=raw_json,
    )


def parse_feed_payload(payload: object) -> List[PiyologEvent]:
    """フィード全体の JSON を :class:`PiyologEvent` のリストに変換する。

    - トップレベルは ``records`` 配列を持つ JSON オブジェクトであること
    - 不正な個々の record はスキップして警告を出す（1 件の不良でバッチ全体を落とさない）
    - ``schema_version`` が未対応の場合は警告のみ出して処理を続行する
      （未知フィールドは ``raw_json`` に保持されるため）
    """
    if not isinstance(payload, Mapping):
        raise FeedParseError("feed payload must be a JSON object")

    schema_version = payload.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        logger.warning(
            "feed payload has no valid 'schema_version' (%r); parsing records anyway",
            schema_version,
        )
    elif schema_version != SUPPORTED_SCHEMA_VERSION:
        logger.warning(
            "feed reports unsupported schema_version=%d (expected %d); "
            "parsing records anyway (unknown fields are kept in raw_json)",
            schema_version,
            SUPPORTED_SCHEMA_VERSION,
        )

    records = payload.get("records")
    if not isinstance(records, list):
        raise FeedParseError("feed payload must contain a 'records' array")

    events: List[PiyologEvent] = []
    skipped = 0
    for index, record in enumerate(records):
        try:
            events.append(parse_record(record))
        except ValueError as exc:
            skipped += 1
            event_id = record.get("event_id") if isinstance(record, Mapping) else None
            hint = f" (event_id={event_id!r})" if isinstance(event_id, str) else ""
            logger.warning("skipping malformed record at index %d%s: %s", index, hint, exc)
    if skipped:
        logger.warning("skipped %d malformed record(s) out of %d", skipped, len(records))
    return events
