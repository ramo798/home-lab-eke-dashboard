"""HTML テンプレート → Chromium スクリーンショット → 8-bit グレースケール PNG。

Jinja2 で e-ink 向け HTML を生成し、Playwright (Chromium headless) で
``KINDLE_WIDTH × KINDLE_HEIGHT`` にレンダリングし、Pillow で ``L`` モード
（8-bit グレースケール）PNG に変換する。Chromium はレンダリングごとに起動し、
例外時も含めて context / browser を確実にクローズする。
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Callable, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image

from kindle_web.dashboard import DashboardData

logger = logging.getLogger(__name__)


class RendererError(Exception):
    """HTML/PNG レンダリングに失敗した。"""


#: 2 vCPU / 2GB RAM の LXC でも動くよう最小限の Chromium オプション
CHROMIUM_ARGS = (
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-default-apps",
    "--disable-sync",
    "--disable-translate",
    "--metrics-recording-only",
    "--mute-audio",
    "--no-first-run",
    "--hide-scrollbars",
    "--disable-software-rasterizer",
)


def default_templates_dir() -> Path:
    """``web/templates`` の場所（ローカル開発・コンテナ共通）。"""
    return Path(__file__).resolve().parents[2] / "templates"


def screenshot_html(html: str, width: int, height: int) -> bytes:
    """HTML を Chromium headless で ``width × height`` に描画し PNG バイト列を返す。"""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 依存不足
        raise RendererError(f"playwright is not available: {exc}") from None

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=list(CHROMIUM_ARGS))
            try:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                )
                try:
                    page = context.new_page()
                    page.set_content(html, wait_until="load", timeout=20_000)
                    # Web フォント/システムフォントの読み込み完了を待つ
                    page.evaluate("() => document.fonts.ready.then(() => true)")
                    png_bytes = page.screenshot(type="png", full_page=False, timeout=20_000)
                finally:
                    context.close()
            finally:
                browser.close()
    except PlaywrightError as exc:
        raise RendererError(f"chromium screenshot failed: {exc}") from None
    return png_bytes


def to_grayscale_png(png_bytes: bytes, width: int, height: int) -> bytes:
    """PNG バイト列を指定サイズの 8-bit グレースケール PNG へ変換する。"""
    try:
        with Image.open(io.BytesIO(png_bytes)) as image:
            gray = image.convert("L")
    except Exception as exc:  # noqa: BLE001
        raise RendererError(f"failed to decode screenshot png: {type(exc).__name__}: {exc}") from None

    if gray.size != (width, height):
        gray = gray.resize((width, height), Image.Resampling.LANCZOS)

    output = io.BytesIO()
    gray.save(output, format="PNG", optimize=True)
    return output.getvalue()


class DashboardRenderer:
    """``DashboardData`` を HTML とグレースケール PNG へ変換する。"""

    def __init__(
        self,
        *,
        width: int,
        height: int,
        templates_dir: Optional[Path | str] = None,
        screenshot_fn: Optional[Callable[[str, int, int], bytes]] = None,
    ) -> None:
        self.width = width
        self.height = height
        self._screenshot_fn = screenshot_fn or screenshot_html
        tdir = Path(templates_dir) if templates_dir is not None else default_templates_dir()
        self._env = Environment(
            loader=FileSystemLoader(str(tdir)),
            autoescape=select_autoescape(["html", "xml", "j2"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    def render_html(self, data: DashboardData) -> str:
        try:
            template = self._env.get_template("dashboard.html")
            return template.render(
                data=data,
                width=self.width,
                height=self.height,
            )
        except Exception as exc:  # noqa: BLE001
            raise RendererError(f"failed to render template: {type(exc).__name__}: {exc}") from None

    def render_png(self, data: DashboardData) -> bytes:
        html = self.render_html(data)
        raw_png = self._screenshot_fn(html, self.width, self.height)
        return to_grayscale_png(raw_png, self.width, self.height)
