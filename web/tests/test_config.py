"""config モジュールのテスト。"""

from __future__ import annotations

import pytest

from kindle_web.config import ConfigError, MASK, WebConfig


def test_from_env_defaults():
    config = WebConfig.from_env({"QUACK_TOKEN": "tok-123"})
    assert config.width == 1072
    assert config.height == 1448
    assert config.display_tz == "Asia/Tokyo"
    assert config.render_cache_seconds == 60.0
    assert config.quack_host == "db"
    assert config.quack_port == 9494
    assert config.quack_disable_ssl is None
    assert config.piyolog_table == "remote.piyolog_events"
    assert config.sensor_table == "remote.sensor_readings"


def test_from_env_overrides():
    config = WebConfig.from_env(
        {
            "QUACK_TOKEN": "tok-123",
            "QUACK_HOST": "db.internal",
            "QUACK_PORT": "9500",
            "QUACK_DISABLE_SSL": "true",
            "KINDLE_WIDTH": "800",
            "KINDLE_HEIGHT": "1000",
            "DISPLAY_TZ": "UTC",
            "RENDER_CACHE_SECONDS": "15",
        }
    )
    assert config.width == 800
    assert config.height == 1000
    assert config.display_tz == "UTC"
    assert config.render_cache_seconds == 15.0
    assert config.quack_host == "db.internal"
    assert config.quack_port == 9500
    assert config.quack_disable_ssl is True


def test_missing_token_raises_config_error():
    with pytest.raises(ConfigError, match="QUACK_TOKEN"):
        WebConfig.from_env({})


@pytest.mark.parametrize(
    ("env", "needle"),
    [
        ({"QUACK_TOKEN": "t", "KINDLE_WIDTH": "abc"}, "KINDLE_WIDTH"),
        ({"QUACK_TOKEN": "t", "KINDLE_WIDTH": "100"}, "KINDLE_WIDTH"),
        ({"QUACK_TOKEN": "t", "QUACK_PORT": "70000"}, "QUACK_PORT"),
        ({"QUACK_TOKEN": "t", "RENDER_CACHE_SECONDS": "-1"}, "RENDER_CACHE_SECONDS"),
        ({"QUACK_TOKEN": "t", "DISPLAY_TZ": "Mars/Olympus"}, "DISPLAY_TZ"),
        ({"QUACK_TOKEN": "t", "QUACK_DISABLE_SSL": "maybe"}, "QUACK_DISABLE_SSL"),
    ],
)
def test_invalid_env_raises_config_error(env, needle):
    with pytest.raises(ConfigError, match=needle):
        WebConfig.from_env(env)


def test_config_error_does_not_leak_token():
    secret = "very-secret-quack-token"
    with pytest.raises(ConfigError) as excinfo:
        WebConfig.from_env({"QUACK_TOKEN": secret, "KINDLE_WIDTH": "0"})
    assert secret not in str(excinfo.value)


def test_scrub_masks_quack_token():
    config = WebConfig.from_env({"QUACK_TOKEN": "secret-token-xyz"})
    scrubbed = config.scrub("ATTACH ... TOKEN 'secret-token-xyz' failed secret-token-xyz")
    assert "secret-token-xyz" not in scrubbed
    assert MASK in scrubbed
    assert config.scrub("") == ""
