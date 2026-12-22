"""FastAPI HTTP サーバ（設計書 03 §3.5）。

- ``GET /dashboard.png`` : 最新ダッシュボードの 8-bit グレースケール PNG
- ``GET /`` / ``GET /preview`` : ブラウザ確認用 HTML プレビュー
- ``GET /health`` : ヘルスチェック
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import FastAPI, Header, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response

from kindle_web.config import WebConfig
from kindle_web.dashboard import DashboardRepository, KindleBatteryStore
from kindle_web.renderer import DashboardRenderer
from kindle_web.service import DashboardService

logger = logging.getLogger(__name__)

_TRUTHY = ("1", "true", "yes", "on")


def _is_truthy(raw: Optional[str]) -> bool:
    return (raw or "").strip().lower() in _TRUTHY


def _parse_battery_pct(raw: Optional[str]) -> Optional[float]:
    """``85`` / ``85%`` のようなバッテリー残量表現を 0〜100 の数値へ。不正は None。"""
    if raw is None:
        return None
    text = raw.strip().rstrip("%").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value < 0.0 or value > 100.0:  # NaN も弾く
        return None
    return value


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
    battery_store = KindleBatteryStore()
    if repository is None:
        repository = DashboardRepository(cfg, battery_store=battery_store)
    else:
        setter = getattr(repository, "set_battery_store", None)
        if callable(setter):
            setter(battery_store)
    service = service or DashboardService(cfg, repository, renderer)

    app = FastAPI(title="Eke Dashboard Kindle Web", docs_url=None, redoc_url=None)
    app.state.battery_store = battery_store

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
    def dashboard_png(
        refresh: Optional[str] = Query(default=None),
        battery: Optional[str] = Query(default=None),
        x_kindle_battery: Optional[str] = Header(default=None, alias="X-Kindle-Battery"),
    ) -> Response:
        force_refresh = _is_truthy(refresh)
        battery_raw = battery if battery is not None else x_kindle_battery
        parsed_battery = _parse_battery_pct(battery_raw)
        if parsed_battery is not None and battery_store.update(parsed_battery):
            # 残量が変わったらキャッシュを無視して再描画する
            force_refresh = True
        try:
            png = service.get_png(force_refresh=force_refresh)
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
