"""キャッシュ・排他制御のテスト。"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from kindle_web.service import DashboardService


class FakeRepository:
    def __init__(self, data=None, delay: float = 0.0):
        self.data = data
        self.delay = delay
        self.fetch_count = 0

    def fetch(self):
        self.fetch_count += 1
        if self.delay:
            time.sleep(self.delay)
        return self.data


class FakeRenderer:
    def __init__(self, png: bytes = b"fake-png", render_delay: float = 0.0):
        self.png = png
        self.render_delay = render_delay
        self.render_count = 0
        self.html_count = 0

    def render_png(self, data) -> bytes:
        self.render_count += 1
        if self.render_delay:
            time.sleep(self.render_delay)
        return self.png

    def render_html(self, data) -> str:
        self.html_count += 1
        return "<html>preview</html>"


class FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_cache_hit_within_ttl(web_config):
    clock = FakeClock()
    repo = FakeRepository(object())
    renderer = FakeRenderer()
    service = DashboardService(web_config, repo, renderer, clock=clock)

    assert service.get_png() == b"fake-png"
    clock.now += 59.9
    assert service.get_png() == b"fake-png"
    assert repo.fetch_count == 1
    assert renderer.render_count == 1


def test_cache_expires_after_ttl(web_config):
    clock = FakeClock()
    repo = FakeRepository(object())
    renderer = FakeRenderer()
    service = DashboardService(web_config, repo, renderer, clock=clock)

    service.get_png()
    clock.now += 60.0
    service.get_png()
    assert repo.fetch_count == 2
    assert renderer.render_count == 2


def test_force_refresh_bypasses_cache(web_config):
    repo = FakeRepository(object())
    renderer = FakeRenderer()
    service = DashboardService(web_config, repo, renderer, clock=FakeClock())

    service.get_png()
    service.get_png(force_refresh=True)
    assert renderer.render_count == 2


def test_cache_disabled_with_zero_seconds(web_config):
    config = replace(web_config, render_cache_seconds=0.0)
    repo = FakeRepository(object())
    renderer = FakeRenderer()
    service = DashboardService(config, repo, renderer, clock=FakeClock())

    service.get_png()
    service.get_png()
    assert renderer.render_count == 2


def test_concurrent_requests_render_only_once(web_config):
    repo = FakeRepository(object(), delay=0.05)
    renderer = FakeRenderer(render_delay=0.1)
    service = DashboardService(web_config, repo, renderer, clock=FakeClock())

    workers = 6
    barrier = threading.Barrier(workers, timeout=5.0)

    def call(_index):
        barrier.wait()
        return service.get_png()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(call, range(workers)))

    assert results == [b"fake-png"] * workers
    assert repo.fetch_count == 1
    assert renderer.render_count == 1


def test_preview_uses_repository_and_renderer(web_config):
    repo = FakeRepository(object())
    renderer = FakeRenderer()
    service = DashboardService(web_config, repo, renderer, clock=FakeClock())
    assert service.get_preview_html() == "<html>preview</html>"
    assert repo.fetch_count == 1
    assert renderer.html_count == 1


def test_battery_pct_is_per_request_and_not_cached(web_config):
    class BatteryRepo:
        def __init__(self, data):
            self.data = data
            self.calls = []

        def fetch(self, *, battery_pct=None):
            self.calls.append(battery_pct)
            return self.data

    repo = BatteryRepo(object())
    renderer = FakeRenderer(png=b"png")
    service = DashboardService(web_config, repo, renderer, clock=FakeClock())

    service.get_png()
    assert repo.calls == [None]
    assert renderer.render_count == 1

    service.get_png(battery_pct=85.0)
    assert repo.calls == [None, 85.0]
    assert renderer.render_count == 2

    # バッテリー付きの描画はキャッシュを上書きしない
    service.get_png()
    assert repo.calls == [None, 85.0]
    assert renderer.render_count == 2
