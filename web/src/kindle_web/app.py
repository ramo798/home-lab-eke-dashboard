"""FastAPI HTTP サーバ（設計書 03 §3.5）。

- ``GET /dashboard.png`` : 最新ダッシュボードの 8-bit グレースケール PNG
- ``GET /`` / ``GET /preview`` : ブラウザ確認用 HTML プレビュー
- ``GET /health`` : ヘルスチェック
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response

from kindle_web.config import WebConfig
from kindle_web.dashboard import DashboardRepository
from kindle_web.renderer import DashboardRenderer
from kindle_web.service import DashboardService

logger = logging.getLogger(__name__)

_TRUTHY = ("1", "true", "yes", "on")


def _is_truthy(raw: Optional[str]) -> bool:
    return (raw or "").strip().lower() in _TRUTHY


def create_app(
    config: Optional[WebConfig] = None,
    *,
    repository: Optional[DashboardRepository] = None,
    renderer: Optional[DashboardRenderer] = None,
    service: Optional[DashboardService] = None,
) -> FastAPI:
    """FastAPI アプリを構築する（テスト用に依存を注入可能）。"""
    cfg = config or WebConfig.from_env()
    renderer = renderer or DashboardRenderer(width=cfg.width, height=cfg.height)
    repository = repository or DashboardRepository(cfg)
    service = service or DashboardService(cfg, repository, renderer)

    app = FastAPI(title="Eke Dashboard Kindle Web", docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    @app.get("/preview", response_class=HTMLResponse)
    def preview() -> Response:
        try:
            html = service.get_preview_html()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "preview generation failed: %s: %s",
                type(exc).__name__,
                cfg.scrub(str(exc)),
            )
            return HTMLResponse(
                "<!doctype html><html lang='ja'><meta charset='utf-8'>"
                "<body style='font-family:sans-serif;padding:24px'>"
                "<h1>プレビューを生成できませんでした</h1>"
                "<p>サーバのログを確認してください。</p></body></html>",
                status_code=503,
            )
        return HTMLResponse(
            content=html,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/dashboard.png")
    def dashboard_png(refresh: Optional[str] = Query(default=None)) -> Response:
        try:
            png = service.get_png(force_refresh=_is_truthy(refresh))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "dashboard png generation failed: %s: %s",
                type(exc).__name__,
                cfg.scrub(str(exc)),
            )
            return JSONResponse(
                status_code=503,
                content={"detail": "ダッシュボード画像の生成に失敗しました"},
                headers={"Cache-Control": "no-store"},
            )
        return Response(
            content=png,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    return app
