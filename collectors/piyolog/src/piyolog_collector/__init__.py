"""ぴよログ「データフィード」収集コレクター。

ぴよログ公式の読み取り専用 API から JSON を定期取得し、
DuckDB (quack サーバ) の ``piyolog_events`` テーブルへ冪等に保存する。
設計: docs/design/02-collector-piyolog.md
"""

from piyolog_collector.config import CollectorConfig, ConfigError, parse_bool
from piyolog_collector.fetcher import FeedFetchError, PiyologFetcher
from piyolog_collector.parser import FeedParseError, PiyologEvent, parse_feed_payload, parse_record
from piyolog_collector.storage import PiyologStorage, StorageError, UpsertResult, connect_quack

__version__ = "0.1.0"

__all__ = [
    "CollectorConfig",
    "ConfigError",
    "FeedFetchError",
    "FeedParseError",
    "PiyologEvent",
    "PiyologFetcher",
    "PiyologStorage",
    "StorageError",
    "UpsertResult",
    "connect_quack",
    "parse_bool",
    "parse_feed_payload",
    "parse_record",
    "__version__",
]
