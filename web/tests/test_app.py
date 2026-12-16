"""HTTP エンドポイントのテスト（FastAPI TestClient）。"""

from __future__ import annotations

import io
import logging
from dataclasses import replace
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from PIL import Image

from kindle_web.app import create_app
from kindle_web.dashboard import DashboardRepository
from kindle_web.renderer import DashboardRenderer, RendererError


class StaticRepository:
    def __init__(self, data):
        self.data = data
        self.fetch_count = 0

    def fetch(self):
        self.fetch_count += 1
        return self.data


def _fake_screenshot_factory(counter: list[int]):
    def _screenshot(html: str, width: int, height: int) -> bytes:
        counter[0] += 1
        image = Image.new("RGB", (width, height), (255, 255, 255))
        # 中央に黒い帯を描いてグレースケール変換を確認できるようにする
        for x in range(width // 4, width * 3 // 4):
            for y in range(height // 3, height * 2 // 3):
                image.putpixel((x, y), (0, 0, 0))
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    return _screenshot


def test_health_endpoint(web_config, sample_data):
    app = create_app(web_config, repository=StaticRepository(sample_data()))
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_preview_endpoints(web_config, sample_data):
    app = create_app(web_config, repository=StaticRepository(sample_data()))
    with TestClient(app) as client:
        for path in ("/", "/preview"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
            assert "直近24時間のタイムライン" in response.text
            assert "12月16日" in response.text
            assert web_config.quack_token not in response.text


def test_dashboard_png_endpoint_and_refresh(web_config, sample_data):
    counter = [0]
    renderer = DashboardRenderer(
        width=web_config.width,
        height=web_config.height,
        screenshot_fn=_fake_screenshot_factory(counter),
    )
    repo = StaticRepository(sample_data())
    app = create_app(web_config, repository=repo, renderer=renderer)

    with TestClient(app) as client:
        first = client.get("/dashboard.png")
        assert first.status_code == 200
        assert first.headers["content-type"] == "image/png"
        assert first.headers["cache-control"] == "no-store"
        with Image.open(io.BytesIO(first.content)) as image:
            assert image.mode == "L"
            assert image.size == (1072, 1448)
            assert image.getextrema() == (0, 255)
        assert counter[0] == 1
        assert repo.fetch_count == 1

        # キャッシュヒット（再レンダリング・再取得なし）
        second = client.get("/dashboard.png")
        assert second.status_code == 200
        assert second.content == first.content
        assert counter[0] == 1
        assert repo.fetch_count == 1

        # ?refresh=1 でキャッシュを無視して再生成
        refreshed = client.get("/dashboard.png?refresh=1")
        assert refreshed.status_code == 200
        assert counter[0] == 2
        assert repo.fetch_count == 2


def test_db_error_shows_friendly_state_without_token(web_config, sample_data):
    secret = web_config.quack_token

    def failing_connect(_config):
        raise RuntimeError(f"could not connect with token {secret}")

    repo = DashboardRepository(
        web_config,
        connect_fn=failing_connect,
        now_fn=lambda: datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc),
    )
    counter = [0]
    renderer = DashboardRenderer(
        width=web_config.width,
        height=web_config.height,
        screenshot_fn=_fake_screenshot_factory(counter),
    )
    app = create_app(web_config, repository=repo, renderer=renderer)

    with TestClient(app) as client:
        preview = client.get("/preview")
        assert preview.status_code == 200
        assert "データ取得エラー" in preview.text
        assert secret not in preview.text
        assert "***" in preview.text

        png = client.get("/dashboard.png")
        assert png.status_code == 200
        assert png.headers["content-type"] == "image/png"


def test_render_failure_returns_503_without_token(web_config, caplog):
    secret = web_config.quack_token

    class BrokenRenderer:
        def render_png(self, data):
            raise RendererError(f"chromium crashed token={secret}")

        def render_html(self, data):
            raise RendererError(f"template crashed token={secret}")

    app = create_app(
        web_config,
        repository=StaticRepository(object()),
        renderer=BrokenRenderer(),
    )
    with caplog.at_level(logging.DEBUG):
        with TestClient(app) as client:
            png = client.get("/dashboard.png")
            preview = client.get("/preview")
    assert png.status_code == 503
    assert preview.status_code == 503
    assert secret not in png.text
    assert secret not in preview.text
    assert secret not in caplog.text


def test_custom_dimensions_from_config(web_config, sample_data):
    config = replace(web_config, width=800, height=1000)
    counter = [0]
    renderer = DashboardRenderer(
        width=config.width,
        height=config.height,
        screenshot_fn=_fake_screenshot_factory(counter),
    )
    app = create_app(config, repository=StaticRepository(sample_data()), renderer=renderer)
    with TestClient(app) as client:
        response = client.get("/dashboard.png")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.mode == "L"
        assert image.size == (800, 1000)
