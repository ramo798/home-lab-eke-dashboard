"""HTML テンプレート・PNG 変換・Playwright レンダリングのテスト。"""

from __future__ import annotations

import io

from PIL import Image

from kindle_web.renderer import DashboardRenderer, to_grayscale_png


def _png_header(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    # 8(sig) + 4(length) + 4("IHDR") の直後: width(4) height(4) bit_depth(1) color_type(1)
    assert data[12:16] == b"IHDR"
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    bit_depth = data[24]
    color_type = data[25]
    return width, height, bit_depth, color_type


def _make_rgb_png(width: int, height: int, color=(200, 100, 50)) -> bytes:
    image = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_render_html_contains_japanese_labels_and_escapes(sample_data):
    data = sample_data(include_sensor=False)
    renderer = DashboardRenderer(width=1072, height=1448)
    html = renderer.render_html(data)

    assert "12月16日" in html
    assert "(水)" in html
    assert "最終更新" in html
    assert "16:30" in html
    assert "最終授乳・ミルクから" in html
    assert "1時間30分前" in html
    assert "今日のミルク" in html
    assert "260 ml" in html
    assert "今日のおむつ" in html
    assert "室内温湿度" in html
    assert "23.5℃ / 50%" in html
    assert "(仮)" in html
    assert "直近24時間のタイムライン" in html
    assert "睡眠" in html
    assert "1時間30分" in html
    assert "UnknownFutureType" in html
    # ユーザー入力由来のメモはエスケープされる
    assert "memo &lt;b&gt;bold&lt;/b&gt;" in html
    assert "memo <b>bold</b>" not in html


def test_render_html_error_and_empty_states(sample_data):
    renderer = DashboardRenderer(width=1072, height=1448)
    error_html = renderer.render_html(sample_data(error_message="DB接続エラー <script>"))
    assert "データ取得エラー" in error_html
    assert "DB接続エラー &lt;script&gt;" in error_html
    assert "<script>" not in error_html

    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from kindle_web.dashboard import build_dashboard_data

    empty = build_dashboard_data(
        [],
        None,
        now=datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc),
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )
    empty_html = renderer.render_html(empty)
    assert "直近24時間の記録はありません" in empty_html
    assert "記録なし" in empty_html


def test_to_grayscale_png_produces_8bit_grayscale_and_resizes():
    src = _make_rgb_png(40, 30)
    out = to_grayscale_png(src, 60, 45)
    width, height, bit_depth, color_type = _png_header(out)
    assert (width, height) == (60, 45)
    assert bit_depth == 8
    assert color_type == 0  # grayscale

    with Image.open(io.BytesIO(out)) as image:
        assert image.mode == "L"
        assert image.size == (60, 45)


def test_render_png_with_headless_shell_1072x1448_grayscale(sample_data):
    data = sample_data()
    renderer = DashboardRenderer(width=1072, height=1448)
    png = renderer.render_png(data)

    width, height, bit_depth, color_type = _png_header(png)
    assert (width, height) == (1072, 1448)
    assert bit_depth == 8
    assert color_type == 0

    with Image.open(io.BytesIO(png)) as image:
        assert image.mode == "L"
        assert image.size == (1072, 1448)
        low, high = image.getextrema()
        # 白背景と黒文字が描画されている（真っ白/真っ黒な単色画像ではない）
        assert low < 60
        assert high > 220
