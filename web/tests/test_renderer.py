"""HTML テンプレートと Pillow 直接描画 PNG レンダラーのテスト。"""

from __future__ import annotations

import io
import math
from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from kindle_web.dashboard import TimelineRow, build_dashboard_data
from kindle_web.renderer import (
    DashboardRenderer,
    _draw_dotted_polyline,
    _draw_patterned_polyline,
)


def _png_header(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    # 8(sig) + 4(length) + 4("IHDR") の直後: width(4) height(4) bit_depth(1) color_type(1)
    assert data[12:16] == b"IHDR"
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    bit_depth = data[24]
    color_type = data[25]
    return width, height, bit_depth, color_type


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
    assert "ミルトンの前回の交換" in html
    assert "12/15 21:00" in html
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
    assert "ミルトンの前回の交換" in empty_html


def test_render_png_1072x1448_grayscale(sample_data):
    data = sample_data(include_sensor=False)
    renderer = DashboardRenderer(width=1072, height=1448)
    png = renderer.render_png(data)

    width, height, bit_depth, color_type = _png_header(png)
    assert (width, height) == (1072, 1448)
    assert bit_depth == 8
    assert color_type == 0  # grayscale

    with Image.open(io.BytesIO(png)) as image:
        assert image.mode == "L"
        assert image.size == (1072, 1448)
        low, high = image.getextrema()
        # 白背景と黒文字が描画されている（真っ白/真っ黒な単色画像ではない）
        assert low < 60
        assert high > 220


def test_render_png_dense_error_empty_and_custom_size(sample_data):
    base = sample_data()
    many_rows = tuple(
        TimelineRow(
            time_label=f"{i % 24:02d}:00",
            sub_time_label="→ 01:00" if i % 4 == 0 else "",
            badge="ミルク" if i % 3 == 0 else ("睡眠" if i % 3 == 1 else "おしっこ"),
            value="120 ml" if i % 3 == 0 else "",
            memo="とても長いメモテキスト" * 10,
            css_class="feed" if i % 3 == 0 else ("sleep" if i % 3 == 1 else "diaper"),
        )
        for i in range(30)
    )
    dense_data = replace(base, rows=many_rows, dense=True)
    error_data = sample_data(error_message="DB接続エラー " * 20)
    empty_data = build_dashboard_data(
        [],
        None,
        now=datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc),
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
    )

    renderer = DashboardRenderer(width=800, height=1000)
    for case in (dense_data, error_data, empty_data):
        png = renderer.render_png(case)
        width, height, bit_depth, color_type = _png_header(png)
        assert (width, height) == (800, 1000)
        assert bit_depth == 8
        assert color_type == 0


def test_polyline_helpers_terminate_on_degenerate_inputs():
    image = Image.new("L", (64, 64), 255)
    draw = ImageDraw.Draw(image)
    pts = [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)]

    for dash_len, gap_len in (
        (0.0, 5.0),
        (-2.0, 5.0),
        (5.0, -2.0),
        (math.nan, 5.0),
        (5.0, math.inf),
        (1e-12, 1e-12),
    ):
        _draw_patterned_polyline(
            draw, pts, dash_len=dash_len, gap_len=gap_len, fill=0, width=1
        )
    _draw_patterned_polyline(
        draw, [(0.0, 0.0), (math.inf, 0.0)], dash_len=4.0, gap_len=4.0, fill=0, width=1
    )

    for spacing in (0.0, -1.0, math.nan, math.inf, 1e-12):
        _draw_dotted_polyline(draw, pts, spacing=spacing, dot_radius=1.0, fill=0)
    _draw_dotted_polyline(
        draw, [(0.0, 0.0), (math.nan, 0.0)], spacing=4.0, dot_radius=1.0, fill=0
    )


def test_render_html_and_png_include_sensor_chart_and_dated_timeline(sample_data):
    data = sample_data()
    renderer = DashboardRenderer(width=1072, height=1448)

    html = renderer.render_html(data)
    assert "室内温湿度の推移（直近12時間）" in html
    assert "温度 (℃)" in html and "湿度 (%)" in html
    assert "仮データ（実測値なし）" in html
    assert "寝室" in html and "リビング" in html
    assert "<polyline" in html
    # タイムラインは日付＋時刻
    assert "12/16 15:50" in html
    assert "12/16 15:30" in html

    png = renderer.render_png(data)
    width, height, bit_depth, color_type = _png_header(png)
    assert (width, height) == (1072, 1448)
    assert bit_depth == 8
    assert color_type == 0
    with Image.open(io.BytesIO(png)) as image:
        # グラフ領域（カード内）に描画がある = 真っ白でない画素が存在する
        chart_region = image.crop((32, 420, 1040, 780))
        low, high = chart_region.getextrema()
        assert low < 60
        assert high > 220


def test_render_png_with_real_sensor_chart(sample_data):
    from datetime import timedelta

    from kindle_web.dashboard import build_dashboard_data
    from kindle_web.storage import SensorSample

    now = datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc)
    history = [
        SensorSample(
            recorded_at=now - timedelta(hours=6 - i),
            device_id="bedroom",
            temperature_c=22.0 + i * 0.4,
            humidity_pct=50.0 - i * 1.0,
        )
        for i in range(7)
    ] + [
        SensorSample(
            recorded_at=now - timedelta(hours=6 - i),
            device_id="living",
            temperature_c=25.0 - i * 0.2,
            humidity_pct=42.0 + i * 0.5,
        )
        for i in range(7)
    ]
    data = build_dashboard_data(
        [],
        None,
        now=now,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
        sensor_history=history,
    )
    assert data.sensor_chart.is_mock is False
    renderer = DashboardRenderer(width=1072, height=1448)
    png = renderer.render_png(data)
    width, height, bit_depth, color_type = _png_header(png)
    assert (width, height, bit_depth, color_type) == (1072, 1448, 8, 0)


def test_render_header_shows_kindle_battery(sample_data):
    from dataclasses import replace

    renderer = DashboardRenderer(width=1072, height=1448)
    default_html = renderer.render_html(sample_data())
    assert "Kindle バッテリー" in default_html
    assert "電池 --%" in default_html

    data = replace(sample_data(), kindle_battery_label="電池 85%")
    html = renderer.render_html(data)
    assert "電池 85%" in html

    png = renderer.render_png(data)
    width, height, bit_depth, color_type = _png_header(png)
    assert (width, height, bit_depth, color_type) == (1072, 1448, 8, 0)
    with Image.open(io.BytesIO(png)) as image:
        header_region = image.crop((500, 20, 1040, 110))
        low, high = header_region.getextrema()
        assert low < 60
        assert high > 220
