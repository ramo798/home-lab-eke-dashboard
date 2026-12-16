"""Web ダッシュボード設定（環境変数）とトークンのマスク処理。

設計書 03 の環境変数を読み込む。``QUACK_TOKEN`` はログ・例外メッセージ・
HTML プレビュー/エラー画面に一切出さないため、``scrub()`` を提供する。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MASK = "***"

DEFAULT_WIDTH = 1072
DEFAULT_HEIGHT = 1448
DEFAULT_DISPLAY_TZ = "Asia/Tokyo"
DEFAULT_RENDER_CACHE_SECONDS = 60.0
DEFAULT_QUACK_HOST = "db"
DEFAULT_QUACK_PORT = 9494
DEFAULT_PIYOLOG_TABLE = "remote.piyolog_events"
DEFAULT_SENSOR_TABLE = "remote.sensor_readings"
DEFAULT_LISTEN_PORT = 8080

#: sensor_readings に実データがないときに表示する仮値
MOCK_TEMPERATURE_C = 23.5
MOCK_HUMIDITY_PCT = 50.0


class ConfigError(Exception):
    """必須環境変数の欠落や不正。メッセージにトークン値は含めない。"""


def parse_bool(raw: Optional[str], *, name: str = "boolean flag") -> bool:
    """環境変数の真偽値表現をパースする（true/1/yes/on、false/0/no/off）。"""
    if raw is None:
        return False
    text = raw.strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off", ""):
        return False
    raise ConfigError(f"{name} must be a boolean value (true/false), got {raw.strip()!r}")


def _parse_int(raw: Optional[str], default: int, *, name: str, minimum: int) -> int:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = int(text)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {text!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _parse_float(raw: Optional[str], default: float, *, name: str, minimum: float) -> float:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {text!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


@dataclass(frozen=True)
class WebConfig:
    """環境変数から構築されるダッシュボード配信設定。"""

    width: int
    height: int
    display_tz: str
    render_cache_seconds: float
    quack_host: str
    quack_port: int
    quack_token: str
    quack_disable_ssl: Optional[bool]
    piyolog_table: str
    sensor_table: str
    listen_port: int = DEFAULT_LISTEN_PORT

    def scrub(self, text: str) -> str:
        """任意の文字列から quack トークンを除去する。"""
        if not text:
            return text
        if self.quack_token:
            text = text.replace(self.quack_token, MASK)
        return text

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "WebConfig":
        """環境変数から設定を構築する（テスト用に ``env`` を差し替え可能）。"""
        source = os.environ if env is None else env

        width = _parse_int(source.get("KINDLE_WIDTH"), DEFAULT_WIDTH, name="KINDLE_WIDTH", minimum=320)
        height = _parse_int(
            source.get("KINDLE_HEIGHT"), DEFAULT_HEIGHT, name="KINDLE_HEIGHT", minimum=320
        )

        display_tz = (source.get("DISPLAY_TZ") or "").strip() or DEFAULT_DISPLAY_TZ
        try:
            ZoneInfo(display_tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError(f"DISPLAY_TZ is not a valid timezone: {display_tz!r}") from None

        render_cache_seconds = _parse_float(
            source.get("RENDER_CACHE_SECONDS"),
            DEFAULT_RENDER_CACHE_SECONDS,
            name="RENDER_CACHE_SECONDS",
            minimum=0.0,
        )

        quack_token = (source.get("QUACK_TOKEN") or "").strip()
        if not quack_token:
            raise ConfigError("QUACK_TOKEN is required: set the quack server auth token")

        quack_host = (source.get("QUACK_HOST") or "").strip() or DEFAULT_QUACK_HOST
        quack_port = _parse_int(
            source.get("QUACK_PORT"),
            DEFAULT_QUACK_PORT,
            name="QUACK_PORT",
            minimum=1,
        )
        if quack_port > 65535:
            raise ConfigError(f"QUACK_PORT must be between 1 and 65535, got {quack_port}")

        disable_ssl_raw = (source.get("QUACK_DISABLE_SSL") or "").strip()
        if not disable_ssl_raw:
            quack_disable_ssl: Optional[bool] = None
        else:
            quack_disable_ssl = parse_bool(disable_ssl_raw, name="QUACK_DISABLE_SSL")

        piyolog_table = (source.get("PIYOLOG_TABLE") or "").strip() or DEFAULT_PIYOLOG_TABLE
        sensor_table = (source.get("SENSOR_TABLE") or "").strip() or DEFAULT_SENSOR_TABLE

        listen_port = _parse_int(
            source.get("WEB_LISTEN_PORT"),
            DEFAULT_LISTEN_PORT,
            name="WEB_LISTEN_PORT",
            minimum=1,
        )
        if listen_port > 65535:
            raise ConfigError(f"WEB_LISTEN_PORT must be between 1 and 65535, got {listen_port}")

        return cls(
            width=width,
            height=height,
            display_tz=display_tz,
            render_cache_seconds=render_cache_seconds,
            quack_host=quack_host,
            quack_port=quack_port,
            quack_token=quack_token,
            quack_disable_ssl=quack_disable_ssl,
            piyolog_table=piyolog_table,
            sensor_table=sensor_table,
            listen_port=listen_port,
        )
