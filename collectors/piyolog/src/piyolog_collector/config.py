"""コレクター設定（環境変数）とシークレットのマスク処理。

設計書 02 §3.1 の環境変数を読み込む。重要なセキュリティ要件として、
``PIYOLOG_FEED_URL`` は URL 自体にシークレットが含まれるため
(:RFC: ``https://feed.piyolog.com/v1/feed/{period}/{feed_id}/{secret}``)、
本モジュールはログ・例外メッセージに出してよい「マスク済み URL」と
任意の文字列からシークレットを除去する ``scrub()`` を提供する。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional
from urllib.parse import urlsplit

#: マスク済み断片を表す文字列
MASK = "***"

#: マスクに失敗した/無効な URL を表すプレースホルダー
INVALID_URL_PLACEHOLDER = "<invalid PIYOLOG_FEED_URL>"

DEFAULT_QUACK_HOST = "db"
DEFAULT_QUACK_PORT = 9494
DEFAULT_POLL_INTERVAL_SECONDS = 300.0


class ConfigError(Exception):
    """必須環境変数の欠落や不正。

    メッセージはログ出力可能な形にしてある（フィード URL やトークンの
    値そのものは含めない）。
    """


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


def _last_non_empty_index(segments: list[str]) -> int:
    """パスセグメント列の中で、空でない最後の要素のインデックスを返す。"""
    for index in range(len(segments) - 1, -1, -1):
        if segments[index]:
            return index
    return -1


def mask_feed_url(url: str) -> str:
    """フィード URL のシークレット（末尾パスセグメント）を ``***`` で隠した表示を返す。

    例::

        >>> mask_feed_url("https://feed.piyolog.com/v1/feed/24h/ab12cd/S3CRET")
        'https://feed.piyolog.com/v1/feed/24h/ab12cd/***'

    - クエリ・フラグメントは（トークンを含みうるため）落とす
    - userinfo (user:pass@host) も隠す
    - http/https 以外やパース不能な値はプレースホルダーに置き換える
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return INVALID_URL_PLACEHOLDER
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return INVALID_URL_PLACEHOLDER

    netloc = parts.netloc.rsplit("@", 1)[-1]  # userinfo があれば除去
    segments = parts.path.split("/")
    last = _last_non_empty_index(segments)
    if last >= 0:
        segments[last] = MASK
    masked_path = "/".join(segments)
    return f"{parts.scheme}://{netloc}{masked_path}"


@dataclass(frozen=True)
class CollectorConfig:
    """環境変数から構築されるコレクター設定。"""

    feed_url: str
    quack_host: str
    quack_port: int
    quack_token: str
    poll_interval_seconds: float
    run_once: bool
    # None のとき quack クライアントのデフォルト挙動（localhost は HTTP、
    # それ以外は HTTPS）に従う。True/False は明示的に指定する。
    quack_disable_ssl: Optional[bool]

    # ------------------------------------------------------------------
    # シークレットの取り扱い
    # ------------------------------------------------------------------
    @property
    def masked_feed_url(self) -> str:
        """ログ出力用にシークレットをマスクしたフィード URL。"""
        return mask_feed_url(self.feed_url)

    @property
    def feed_secret(self) -> str:
        """URL 末尾のシークレット部分（取り出せない場合は空文字列）。"""
        try:
            parts = urlsplit(self.feed_url)
        except ValueError:
            return ""
        segments = [segment for segment in parts.path.split("/") if segment]
        return segments[-1] if segments else ""

    def scrub(self, text: str) -> str:
        """任意の文字列からフィード URL 全文・シークレット・quack トークンを除去する。

        例外メッセージやログに出す前に必ず通す。httpx 等の例外は URL 全文を
        メッセージに含むことがあるため、それらの値が折り返し露出しないための
        最終防護線として機能する。
        """
        if not text:
            return text
        # 1) URL 全文をマスク済み表現に置換（先にやらないと部分的置換で形跡が残る）
        text = text.replace(self.feed_url, self.masked_feed_url)
        # 2) 残ったシークレット断片を隠す
        secret = self.feed_secret
        if secret:
            text = text.replace(secret, MASK)
        # 3) quack 認証トークンも対象外に出さない
        if self.quack_token:
            text = text.replace(self.quack_token, MASK)
        return text

    # ------------------------------------------------------------------
    # 構築
    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "CollectorConfig":
        """環境変数から設定を構築する（テスト用に ``env`` を差し替え可能）。"""
        source = os.environ if env is None else env

        feed_url = (source.get("PIYOLOG_FEED_URL") or "").strip()
        if not feed_url:
            raise ConfigError(
                "PIYOLOG_FEED_URL is required: set the piyolog data-feed URL "
                "(https://feed.piyolog.com/v1/feed/{period}/{feed_id}/{secret})"
            )
        try:
            parts = urlsplit(feed_url)
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
            # 不正な URL の値そのものはシークレットを含みうるためメッセージに出さない
            raise ConfigError("PIYOLOG_FEED_URL must be a valid http(s) URL")

        quack_token = (source.get("QUACK_TOKEN") or "").strip()
        if not quack_token:
            raise ConfigError("QUACK_TOKEN is required: set the quack server auth token")

        quack_host = (source.get("QUACK_HOST") or "").strip() or DEFAULT_QUACK_HOST

        quack_port_raw = (source.get("QUACK_PORT") or "").strip() or str(DEFAULT_QUACK_PORT)
        try:
            quack_port = int(quack_port_raw)
        except ValueError:
            raise ConfigError(f"QUACK_PORT must be an integer, got {quack_port_raw!r}") from None
        if not 1 <= quack_port <= 65535:
            raise ConfigError(f"QUACK_PORT must be between 1 and 65535, got {quack_port}")

        interval_raw = (
            source.get("PIYOLOG_POLL_INTERVAL_SECONDS") or ""
        ).strip() or str(DEFAULT_POLL_INTERVAL_SECONDS)
        try:
            poll_interval_seconds = float(interval_raw)
        except ValueError:
            raise ConfigError(
                f"PIYOLOG_POLL_INTERVAL_SECONDS must be a number, got {interval_raw!r}"
            ) from None
        if poll_interval_seconds <= 0:
            raise ConfigError(
                f"PIYOLOG_POLL_INTERVAL_SECONDS must be positive, got {interval_raw!r}"
            )

        run_once = parse_bool(source.get("RUN_ONCE"), name="RUN_ONCE")

        disable_ssl_raw = (source.get("QUACK_DISABLE_SSL") or "").strip()
        if not disable_ssl_raw:
            quack_disable_ssl = None
        else:
            quack_disable_ssl = parse_bool(disable_ssl_raw, name="QUACK_DISABLE_SSL")

        return cls(
            feed_url=feed_url,
            quack_host=quack_host,
            quack_port=quack_port,
            quack_token=quack_token,
            poll_interval_seconds=poll_interval_seconds,
            run_once=run_once,
            quack_disable_ssl=quack_disable_ssl,
        )
