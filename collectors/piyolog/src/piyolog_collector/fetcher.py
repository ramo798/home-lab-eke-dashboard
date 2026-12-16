"""データフィードの HTTP 取得（設計書 02 §3.2）。

- ``httpx`` を使用し、タイムアウト 30 秒
- ネットワークエラー / 5xx は指数バックオフ＋ジッター付きで最大 3 回リトライ
- セキュリティ要件として、``PIYOLOG_FEED_URL`` のシークレット部分がログ・例外に
  絶対に出ないよう、例外はすべてシークレットを含まない自前のメッセージに
  置き換えて送出する（httpx 例外の文字列表現は URL 全文を含みうるため、
  使う場合も ``config.scrub()`` を通す）
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Optional

import httpx

from piyolog_collector.config import CollectorConfig
from piyolog_collector.parser import FeedParseError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_BASE_SECONDS = 2.0
#: バックオフ待機に加えるジッターの最大割合（ぴよログ公式仕様の推奨に従う）
BACKOFF_JITTER_FRACTION = 0.25
DEFAULT_USER_AGENT = "home-lab-eke-dashboard/piyolog-collector"


@dataclass(frozen=True)
class FetchedFeed:
    """取得成功したフィード。``raw_body`` は HTTP レスポンスボディそのもの。"""

    payload: dict
    raw_body: bytes


class FeedFetchError(Exception):
    """フィード取得に失敗した。メッセージにはフィード URL のシークレットを含まない。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.retryable = retryable


class PiyologFetcher:
    """データフィードを GET して JSON ペイロードを返す。"""

    def __init__(
        self,
        config: CollectorConfig,
        *,
        client: Optional[httpx.Client] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        sleep_fn: Callable[[float], None] = time.sleep,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": user_agent},
        )
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep_fn = sleep_fn

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def fetch_feed(self) -> dict:
        """フィードを取得して JSON オブジェクト（dict）を返す。

        ネットワークエラー/5xx はリトライし、それでも失敗した場合と
        4xx などのリトライ不能な場合は :class:`FeedFetchError` を送出する。
        """
        return self.fetch_feed_with_raw().payload

    def fetch_feed_with_raw(self) -> FetchedFeed:
        """フィードを取得し、パース済み JSON と生のレスポンスボディを返す。"""
        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                response = self._client.get(self._config.feed_url)
            except httpx.HTTPError as exc:
                # httpx の例外メッセージには URL 全文が入りうるため scrub して使う
                message = self._config.scrub(
                    f"network error while fetching feed: {type(exc).__name__}: {exc}"
                )
                if attempt >= attempts:
                    raise FeedFetchError(message, retryable=True) from None
                self._retry_later(attempt, attempts, message)
                continue

            if response.status_code == 200:
                payload = self._decode_json(response)
                return FetchedFeed(payload=payload, raw_body=response.content)

            error_code = self._extract_error_code(response)
            message = self._describe_status(response.status_code, error_code)
            retryable = response.status_code >= 500
            if not retryable or attempt >= attempts:
                raise FeedFetchError(
                    message,
                    status_code=response.status_code,
                    error_code=error_code,
                    retryable=retryable,
                ) from None
            self._retry_later(attempt, attempts, message)

        raise FeedFetchError(self._config.scrub("fetch loop exited unexpectedly"))

    def _decode_json(self, response: httpx.Response) -> dict:
        try:
            payload = response.json()
        except ValueError as exc:
            raise FeedParseError(
                self._config.scrub(f"feed returned a non-JSON body ({type(exc).__name__})")
            ) from None
        if not isinstance(payload, dict):
            raise FeedParseError(self._config.scrub("feed returned a JSON value that is not an object"))
        return payload

    @staticmethod
    def _extract_error_code(response: httpx.Response) -> Optional[str]:
        """ぴよログのエラーレスポンスから ``error.code`` を取り出す。"""
        try:
            body = response.json()
        except ValueError:
            return None
        if isinstance(body, Mapping):
            error = body.get("error")
            if isinstance(error, Mapping):
                code = error.get("code")
                if isinstance(code, str):
                    return code
        return None

    @staticmethod
    def _describe_status(status_code: int, error_code: Optional[str]) -> str:
        detail = f" (error_code={error_code})" if error_code else ""
        return f"feed returned HTTP {status_code}{detail}"

    def _retry_later(self, attempt: int, attempts: int, reason: str) -> None:
        """指数バックオフ＋ジッターで待機してから再試行する（reason は scrub 済み）。"""
        delay = self._backoff_base_seconds * (2 ** (attempt - 1))
        delay *= 1.0 + random.uniform(0.0, BACKOFF_JITTER_FRACTION)
        logger.warning(
            "fetch attempt %d/%d failed (%s); retrying in %.1fs",
            attempt,
            attempts,
            reason,
            delay,
        )
        self._sleep_fn(delay)
