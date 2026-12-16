"""PNG キャッシュ（インメモリ TTL）と排他ロック（設計書 03 §3.4）。

Proxmox LXC (2 vCPU / 2GB RAM) で Chromium が多重起動しないよう、
キャッシュミス時のレンダリングを単一ロックで直列化する。ロック取得後にも
キャッシュを再確認する（double-checked locking）ため、同時アクセスした
待機スレッドは先頭スレッドの生成結果をそのまま受け取る。
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from kindle_web.config import WebConfig
from kindle_web.dashboard import DashboardRepository
from kindle_web.renderer import DashboardRenderer


class DashboardService:
    """最新 PNG の生成・キャッシュ・HTML プレビューを提供する。"""

    def __init__(
        self,
        config: WebConfig,
        repository: DashboardRepository,
        renderer: DashboardRenderer,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._repository = repository
        self._renderer = renderer
        self._clock = clock
        self._cache_seconds = config.render_cache_seconds
        self._lock = threading.Lock()
        self._cached_png: Optional[bytes] = None
        self._cached_at: Optional[float] = None

    def _cache_is_fresh(self, now: float) -> bool:
        if self._cache_seconds <= 0:
            return False
        if self._cached_png is None or self._cached_at is None:
            return False
        age = now - self._cached_at
        return 0 <= age < self._cache_seconds

    def get_png(self, *, force_refresh: bool = False) -> bytes:
        """最新のグレースケール PNG を返す。

        ``force_refresh=True``（``?refresh=1``）はキャッシュを無視して再生成する。
        ただし排他ロックは常に通るため、強制更新が同時に来てもレンダリングは
        直列化される。
        """
        if not force_refresh and self._cache_is_fresh(self._clock()):
            cached = self._cached_png
            if cached is not None:
                return cached

        with self._lock:
            now = self._clock()
            if not force_refresh and self._cache_is_fresh(now):
                cached = self._cached_png
                if cached is not None:
                    return cached

            data = self._repository.fetch()
            png = self._renderer.render_png(data)

            if self._cache_seconds > 0:
                self._cached_png = png
                self._cached_at = now
            else:
                self._cached_png = None
                self._cached_at = None
            return png

    def get_preview_html(self) -> str:
        data = self._repository.fetch()
        return self._renderer.render_html(data)
