"""HTML テンプレート → Chromium headless screenshot → 8-bit グレースケール PNG。

Jinja2 で e-ink 向け HTML を生成し、Chromium headless shell の CLI で
``KINDLE_WIDTH × KINDLE_HEIGHT`` にレンダリングし、Pillow で ``L`` モード
（8-bit グレースケール）PNG に変換する。Playwright の Node ドライバを
同梱せず、headless shell を直接起動することで実行イメージを小さく保つ。
"""

from __future__ import annotations

import glob
import io
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image

from kindle_web.dashboard import DashboardData

logger = logging.getLogger(__name__)


class RendererError(Exception):
    """HTML/PNG レンダリングに失敗した。"""


#: 2 vCPU / 2GB RAM の LXC でも動くよう最小限の Chromium オプション
HEADLESS_SHELL_ARGS = (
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
    "--force-device-scale-factor=1",
)
SCREENSHOT_TIMEOUT_SECONDS = 30
VIRTUAL_TIME_BUDGET_MS = 5000


def default_templates_dir() -> Path:
    """``web/templates`` の場所（ローカル開発・コンテナ共通）。"""
    return Path(__file__).resolve().parents[2] / "templates"


def find_headless_shell() -> str:
    """``chrome-headless-shell`` 実行ファイルのパスを返す。"""
    configured = os.environ.get("CHROME_HEADLESS_SHELL", "").strip()
    if configured:
        if Path(configured).is_file():
            return configured
        raise RendererError(f"CHROME_HEADLESS_SHELL does not exist: {configured}")

    found = shutil.which("chrome-headless-shell")
    if found:
        return found

    matches = sorted(
        glob.glob("/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")
    )
    if matches:
        return matches[-1]

    raise RendererError(
        "chrome-headless-shell not found; set CHROME_HEADLESS_SHELL or install the headless shell"
    )


def _error_tail(text: str, limit: int = 500) -> str:
    compact = " ".join(text.split())
    return compact[-limit:]


def screenshot_html(html: str, width: int, height: int) -> bytes:
    """HTML を Chromium headless shell で ``width × height`` に描画し PNG バイト列を返す。"""
    shell = find_headless_shell()
    with tempfile.TemporaryDirectory(prefix="kindle-web-render-") as tmp_dir:
        html_path = Path(tmp_dir) / "dashboard.html"
        png_path = Path(tmp_dir) / "screenshot.png"
        html_path.write_text(html, encoding="utf-8")

        command = [
            shell,
            *HEADLESS_SHELL_ARGS,
            f"--window-size={width},{height}",
            f"--virtual-time-budget={VIRTUAL_TIME_BUDGET_MS}",
            f"--screenshot={png_path}",
            html_path.as_uri(),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=SCREENSHOT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RendererError(
                f"chromium screenshot failed: {type(exc).__name__}: {exc}"
            ) from None

        if result.returncode != 0:
            detail = _error_tail(result.stderr)
            raise RendererError(
                f"chromium screenshot failed (exit {result.returncode}): {detail}"
            )
        try:
            png_bytes = png_path.read_bytes()
        except OSError as exc:
            raise RendererError(
                f"chromium screenshot produced no file: {type(exc).__name__}: {exc}"
            ) from None

    if not png_bytes:
        raise RendererError("chromium screenshot produced an empty png")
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
