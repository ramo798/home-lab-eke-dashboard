"""fetcher / config のテスト（設計書 02 §5 受け入れ基準 3: シークレット非露出）。

- リトライ（指数バックオフ、ネットワークエラー/5xx のみ）
- 例外メッセージ・ログ出力に PIYOLOG_FEED_URL のシークレットが露出しないこと
- フィード URL のマスク表現と scrub()
"""

from __future__ import annotations

import logging

import httpx
import pytest

from piyolog_collector.config import CollectorConfig, ConfigError, mask_feed_url, parse_bool
from piyolog_collector.fetcher import FeedFetchError, PiyologFetcher
from piyolog_collector.main import configure_logging
from piyolog_collector.parser import FeedParseError

# 実際のフィード URL と同形式のモック（シークレット部分はダミー）
SECRET = "S3cr3t-feed-token-xyz"
FEED_URL = f"https://feed.piyolog.com/v1/feed/24h/feed01a/{SECRET}"
MASKED_URL = f"https://feed.piyolog.com/v1/feed/24h/feed01a/***"

VALID_ENV = {
    "PIYOLOG_FEED_URL": FEED_URL,
    "QUACK_TOKEN": "quack-token-1234",
}


def make_config(**overrides) -> CollectorConfig:
    env = dict(VALID_ENV)
    env.update({k: str(v) for k, v in overrides.items()})
    return CollectorConfig.from_env(env)


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def ok_response(payload) -> httpx.Response:
    return httpx.Response(200, json=payload)


OK_PAYLOAD = {
    "schema_version": 1,
    "generated_at": "2026-11-03T09:12:29.954Z",
    "range": {"from": "2026-11-02T09:12:29.954Z", "to": "2026-11-03T09:12:29.954Z"},
    "records": [
        {
            "event_id": "ev-001",
            "datetime": "2026-11-02T10:35:00.000Z",
            "type": "Formula",
            "value": {"value": 60, "unit": "ml"},
        }
    ],
}


# ---------------------------------------------------------------------------
# 正常系
# ---------------------------------------------------------------------------


def test_fetch_feed_returns_payload():
    config = make_config()
    client = make_client(lambda request: ok_response(OK_PAYLOAD))
    fetcher = PiyologFetcher(config, client=client)

    payload = fetcher.fetch_feed()

    assert payload == OK_PAYLOAD
    fetcher.close()


def test_fetch_feed_empty_records_is_valid():
    config = make_config()
    client = make_client(lambda request: ok_response({"schema_version": 1, "records": []}))
    fetcher = PiyologFetcher(config, client=client)

    assert fetcher.fetch_feed() == {"schema_version": 1, "records": []}


# ---------------------------------------------------------------------------
# リトライ（指数バックオフ、ネットワークエラー/5xx 対象）
# ---------------------------------------------------------------------------


def test_retries_on_5xx_then_succeeds():
    attempts: list[str] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx.Response(500, json={"error": {"code": "internal_error", "message": "boom"}})
        return ok_response(OK_PAYLOAD)

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=sleeps.append)

    payload = fetcher.fetch_feed()

    assert payload == OK_PAYLOAD
    assert len(attempts) == 2
    # 1 回目のバックオフは 2s（ジッタ込みで 2.0〜2.5s）
    assert len(sleeps) == 1
    assert 2.0 <= sleeps[0] <= 2.5


def test_retries_exhausted_on_persistent_500():
    attempts = []
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        return httpx.Response(500, json={"error": {"code": "internal_error", "message": "boom"}})

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=sleeps.append)

    with pytest.raises(FeedFetchError) as excinfo:
        fetcher.fetch_feed()

    # 初回 + リトライ 3 回 = 計 4 回試行
    assert len(attempts) == 4
    assert len(sleeps) == 3
    # 待機時間は単調に増える（2s → 4s → 8s、ジッタは +25% 以内）
    assert 2.0 <= sleeps[0] <= 2.5
    assert 4.0 <= sleeps[1] <= 5.0
    assert 8.0 <= sleeps[2] <= 10.0
    assert sleeps[0] < sleeps[1] < sleeps[2]

    error = excinfo.value
    assert error.retryable is True
    assert error.status_code == 500
    assert error.error_code == "internal_error"


def test_retries_on_network_errors():
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        raise httpx.ConnectError("all connection attempts failed", request=request)

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=lambda seconds: None)

    with pytest.raises(FeedFetchError) as excinfo:
        fetcher.fetch_feed()

    assert len(attempts) == 4  # 初回 + リトライ 3 回
    assert excinfo.value.retryable is True


@pytest.mark.parametrize("status", [404, 413, 429])
def test_4xx_is_not_retried(status):
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        return httpx.Response(
            status,
            json={"error": {"code": "some_error", "message": "no"}, "request_id": "req-1"},
        )

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=lambda seconds: None)

    with pytest.raises(FeedFetchError) as excinfo:
        fetcher.fetch_feed()

    assert len(attempts) == 1
    error = excinfo.value
    assert error.status_code == status
    assert error.retryable is False
    assert error.error_code == "some_error"


def test_non_json_success_response_raises_parse_error():
    config = make_config()
    client = make_client(lambda request: httpx.Response(200, text="not json at all"))
    fetcher = PiyologFetcher(config, client=client)

    with pytest.raises(FeedParseError):
        fetcher.fetch_feed()


# ---------------------------------------------------------------------------
# 受け入れ基準 3: シークレットが露出しないこと
# ---------------------------------------------------------------------------


def _assert_no_secret(text: str) -> None:
    assert SECRET not in text
    assert FEED_URL not in text


def test_fetch_error_message_and_logs_never_leak_secret(caplog):
    """404 エラー時: 例外メッセージにもログにもシークレットが出ない。"""
    caplog.set_level(logging.INFO)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"code": "feed_unavailable", "message": "The requested feed is unavailable."}},
        )

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=lambda seconds: None)

    with pytest.raises(FeedFetchError) as excinfo:
        fetcher.fetch_feed()

    _assert_no_secret(str(excinfo.value))
    assert "feed returned HTTP 404 (error_code=feed_unavailable)" in str(excinfo.value)
    # 例外チェーンに httpx の例外が繋がっていない（traceback 経由での露出防止）
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
    _assert_no_secret(caplog.text)


def test_network_error_message_and_logs_never_leak_secret(caplog):
    """ネットワークエラー時: 例外メッセージにもログにもシークレットが出ない。"""
    caplog.set_level(logging.INFO)

    def handler(request: httpx.Request) -> httpx.Response:
        # httpx 例外のメッセージに URL 全文が紛れ込むケースを模擬
        raise httpx.ConnectError(f"connection refused for {FEED_URL}", request=request)

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=lambda seconds: None)

    with pytest.raises(FeedFetchError) as excinfo:
        fetcher.fetch_feed()

    _assert_no_secret(str(excinfo.value))
    _assert_no_secret(caplog.text)
    # シークレット部分はマスク済み表現に置き換わっている
    assert "***" in str(excinfo.value)


def test_retry_logging_never_leaks_secret(caplog):
    """リトライ中の警告ログにもシークレットが出ない。"""
    caplog.set_level(logging.INFO)
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        raise httpx.ConnectError(f"failed to connect to {FEED_URL}", request=request)

    config = make_config()
    fetcher = PiyologFetcher(config, client=make_client(handler), sleep_fn=lambda seconds: None)

    with pytest.raises(FeedFetchError):
        fetcher.fetch_feed()

    assert len(attempts) == 4
    _assert_no_secret(caplog.text)
    # リトライログ自体は出力されている
    assert "fetch attempt 1/4 failed" in caplog.text


def test_configure_logging_silences_httpx_info_logs():
    """httpx は INFO でリクエスト URL 全文をログに出すため、抑制されていること。"""
    configure_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_successful_fetch_logs_no_secret(caplog):
    """正常時も httpx の INFO ログ（URL 全文を含む）は出ない。"""
    caplog.set_level(logging.INFO)

    config = make_config()
    client = make_client(lambda request: ok_response(OK_PAYLOAD))
    fetcher = PiyologFetcher(config, client=client)

    fetcher.fetch_feed()

    _assert_no_secret(caplog.text)


# ---------------------------------------------------------------------------
# mask_feed_url / scrub
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://feed.piyolog.com/v1/feed/24h/feed01a/S3CRET123",
            "https://feed.piyolog.com/v1/feed/24h/feed01a/***",
        ),
        # 末尾スラッシュがあっても最後の空でないセグメントを隠す
        (
            "https://feed.piyolog.com/v1/feed/24h/feed01a/S3CRET123/",
            "https://feed.piyolog.com/v1/feed/24h/feed01a/***/",
        ),
        # クエリ・フラグメントは（トークンを含みうるため）落とす
        (
            "https://feed.piyolog.com/v1/feed/24h/feed01a/S3CRET123?x=1#frag",
            "https://feed.piyolog.com/v1/feed/24h/feed01a/***",
        ),
        # userinfo も隠す
        (
            "https://user:pass@feed.piyolog.com/v1/feed/24h/S3CRET123",
            "https://feed.piyolog.com/v1/feed/24h/***",
        ),
        ("http://localhost:8080/v1/feed/S3CRET", "http://localhost:8080/v1/feed/***"),
        ("http://localhost:8080/", "http://localhost:8080/"),
        ("not a url", "<invalid PIYOLOG_FEED_URL>"),
        ("ftp://example.com/feed/S3CRET", "<invalid PIYOLOG_FEED_URL>"),
        ("", "<invalid PIYOLOG_FEED_URL>"),
    ],
)
def test_mask_feed_url(url, expected):
    assert mask_feed_url(url) == expected


def test_masked_feed_url_on_config():
    config = make_config()
    assert config.masked_feed_url == MASKED_URL
    assert config.feed_secret == SECRET


def test_scrub_replaces_url_secret_and_token():
    config = make_config()
    text = (
        f"failed to GET {FEED_URL} "
        f"while authenticating with token quack-token-1234 "
        f"and secret {SECRET}"
    )
    scrubbed = config.scrub(text)

    assert SECRET not in scrubbed
    assert FEED_URL not in scrubbed
    assert "quack-token-1234" not in scrubbed
    # URL はマスク済み表現に、シークレット・トークンは *** に置換される
    assert MASKED_URL in scrubbed
    assert scrubbed.count("***") >= 2


def test_scrub_handles_empty_text():
    config = make_config()
    assert config.scrub("") == ""


# ---------------------------------------------------------------------------
# config: 環境変数の読み込み
# ---------------------------------------------------------------------------


def test_config_defaults():
    config = CollectorConfig.from_env(VALID_ENV)
    assert config.feed_url == FEED_URL
    assert config.quack_host == "db"
    assert config.quack_port == 9494
    assert config.quack_token == "quack-token-1234"
    assert config.poll_interval_seconds == 300.0
    assert config.run_once is False
    assert config.quack_disable_ssl is None


def test_config_reads_optional_env():
    env = dict(VALID_ENV)
    env.update(
        {
            "PIYOLOG_POLL_INTERVAL_SECONDS": "600",
            "RUN_ONCE": "true",
            "QUACK_HOST": "quack.internal",
            "QUACK_PORT": "9500",
            "QUACK_DISABLE_SSL": "true",
        }
    )
    config = CollectorConfig.from_env(env)
    assert config.poll_interval_seconds == 600.0
    assert config.run_once is True
    assert config.quack_host == "quack.internal"
    assert config.quack_port == 9500
    assert config.quack_disable_ssl is True


def test_config_missing_feed_url():
    with pytest.raises(ConfigError) as excinfo:
        CollectorConfig.from_env({"QUACK_TOKEN": "tok"})
    assert "PIYOLOG_FEED_URL is required" in str(excinfo.value)


def test_config_missing_quack_token():
    with pytest.raises(ConfigError) as excinfo:
        CollectorConfig.from_env({"PIYOLOG_FEED_URL": FEED_URL})
    assert "QUACK_TOKEN is required" in str(excinfo.value)


def test_config_invalid_feed_url_does_not_echo_value():
    """不正な URL を指定した際、エラーメッセージに値そのものが出ない。"""
    with pytest.raises(ConfigError) as excinfo:
        CollectorConfig.from_env({"PIYOLOG_FEED_URL": "not a url at all", "QUACK_TOKEN": "t"})
    assert "valid http(s) URL" in str(excinfo.value)

    # シークレットを含む URL でも、非 http(s) スキームなら値を反映せず弾く
    secret_url = "ftp://feed.piyolog.com/v1/feed/24h/ab12/" + SECRET

    with pytest.raises(ConfigError) as ftp_error:
        CollectorConfig.from_env({"PIYOLOG_FEED_URL": secret_url, "QUACK_TOKEN": "t"})
    assert SECRET not in str(ftp_error.value)


def test_config_invalid_values_report_field_names():
    env = dict(VALID_ENV)
    env["QUACK_PORT"] = "not-a-port"
    with pytest.raises(ConfigError, match="QUACK_PORT"):
        CollectorConfig.from_env(env)

    env = dict(VALID_ENV)
    env["PIYOLOG_POLL_INTERVAL_SECONDS"] = "0"
    with pytest.raises(ConfigError, match="PIYOLOG_POLL_INTERVAL_SECONDS"):
        CollectorConfig.from_env(env)

    env = dict(VALID_ENV)
    env["RUN_ONCE"] = "maybe"
    with pytest.raises(ConfigError, match="RUN_ONCE"):
        CollectorConfig.from_env(env)


def test_parse_bool():
    assert parse_bool("true") is True
    assert parse_bool("TRUE") is True
    assert parse_bool("1") is True
    assert parse_bool("yes") is True
    assert parse_bool("on") is True
    assert parse_bool("false") is False
    assert parse_bool("0") is False
    assert parse_bool("") is False
    assert parse_bool(None) is False
    with pytest.raises(ConfigError):
        parse_bool("maybe")


def test_config_strips_surrounding_whitespace():
    """コピペ由来の前後空白を許容し、シークレットは保持する。"""
    env = {"PIYOLOG_FEED_URL": f"  {FEED_URL}  ", "QUACK_TOKEN": "  tok  "}
    config = CollectorConfig.from_env(env)
    assert config.feed_url == FEED_URL
    assert config.quack_token == "tok"
    assert config.feed_secret == SECRET
