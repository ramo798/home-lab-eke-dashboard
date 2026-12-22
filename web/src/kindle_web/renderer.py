"""Pillow 直接描画による 8-bit グレースケール PNG レンダラーと HTML プレビュー。

Chromium を使わず Pillow (``ImageDraw``) で ``KINDLE_WIDTH × KINDLE_HEIGHT`` の
8-bit グレースケール (``L`` モード) PNG を直接生成する。ブラウザ確認用の
``/preview`` 向けに Jinja2 による HTML レンダリングも併せて提供する。
"""

from __future__ import annotations

import io
import math
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image, ImageDraw, ImageFont

from kindle_web.dashboard import DashboardData, TimelineRow

BASE_WIDTH = 1072
BASE_HEIGHT = 1448

#: グレースケール色定義（0=黒, 255=白）
COLOR_BLACK = 0
COLOR_DARK = 17  # #111
COLOR_TEXT_SUB = 34  # #222
COLOR_MUTED = 51  # #333
COLOR_BORDER_ROW = 138  # #8a8a8a
COLOR_SLEEP_BG = 217  # #d9d9d9
COLOR_ROW_ALT = 241  # #f1f1f1
COLOR_DIAPER_BG = 245  # #f5f5f5
COLOR_GRID_LIGHT = 205  # #cdcdcd
COLOR_WHITE = 255

_REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansJP-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansJP-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
)

_BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansJP-Bold.otf",
    "/usr/share/fonts/truetype/noto/NotoSansJP-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/ヒラギノ角ゴシック W7.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
)


class RendererError(Exception):
    """HTML/PNG レンダリングに失敗した。"""


def default_templates_dir() -> Path:
    """``web/templates`` の場所（ローカル開発・コンテナ共通）。"""
    return Path(__file__).resolve().parents[2] / "templates"


def _find_font_path(env_var: str, candidates: tuple[str, ...]) -> Path:
    configured = os.environ.get(env_var, "").strip()
    if configured:
        path = Path(configured)
        if path.is_file():
            return path
        raise RendererError(f"{env_var} does not exist: {configured}")

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path

    raise RendererError(
        f"no usable font found for {env_var}; install fonts-noto-cjk or set {env_var}"
    )


@lru_cache(maxsize=16)
def _select_ttc_index(font_path: str) -> int:
    """TTC フォントから日本語（JP）向けフェイス index を選ぶ。"""
    if not font_path.lower().endswith(".ttc"):
        return 0
    for index in range(8):
        try:
            font = ImageFont.truetype(font_path, size=16, index=index)
        except OSError:
            break
        family = " ".join(part for part in font.getname() if part)
        if "JP" in family or "Hiragino" in family or "ヒラギノ" in family:
            return index
    return 0


@lru_cache(maxsize=128)
def _load_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    index = _select_ttc_index(font_path)
    return ImageFont.truetype(font_path, size=max(1, size), index=index)


def _truncate_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: float,
) -> str:
    """``max_width`` を超える文字列を末尾 ``…`` で省略する。"""
    if not text or max_width <= 0:
        return ""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    if draw.textlength(ellipsis, font=font) > max_width:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(text[:mid] + ellipsis, font=font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low] + ellipsis


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: float,
) -> list[str]:
    """``max_width`` で文字列を折り返す（日本語対応の文字単位折り返し）。"""
    if not text:
        return []
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for ch in paragraph:
            candidate = current + ch
            if current and draw.textlength(candidate, font=font) > max_width:
                lines.append(current)
                current = ch
            else:
                current = candidate
        if current:
            lines.append(current)
    return lines


def _rounded_rect_perimeter_points(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    radius: float,
    arc_steps: int = 8,
) -> list[tuple[float, float]]:
    """角丸矩形の輪郭に沿った頂点列を時計回りに生成する。"""
    r = max(0.0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    if r <= 0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    pts: list[tuple[float, float]] = []
    corners = (
        (x1 - r, y0 + r, -math.pi / 2, 0.0),  # 右上
        (x1 - r, y1 - r, 0.0, math.pi / 2),  # 右下
        (x0 + r, y1 - r, math.pi / 2, math.pi),  # 左下
        (x0 + r, y0 + r, math.pi, 3 * math.pi / 2),  # 左上
    )
    for cx, cy, start_ang, end_ang in corners:
        for i in range(arc_steps + 1):
            ang = start_ang + (end_ang - start_ang) * (i / arc_steps)
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    pts.append(pts[0])
    return pts


_MAX_POLYLINE_STEPS = 10_000


def _draw_patterned_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    *,
    dash_len: float,
    gap_len: float,
    fill: int,
    width: int,
) -> None:
    """ポリラインを破線・点線パターンで描画する。"""
    if (
        not math.isfinite(dash_len)
        or not math.isfinite(gap_len)
        or dash_len <= 0
        or gap_len < 0
    ):
        return
    pattern = dash_len + gap_len
    if not math.isfinite(pattern) or pattern <= 0:
        return
    dist_along = 0.0
    steps = 0
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        if not (
            math.isfinite(ax)
            and math.isfinite(ay)
            and math.isfinite(bx)
            and math.isfinite(by)
        ):
            continue
        seg_len = math.hypot(bx - ax, by - ay)
        if not math.isfinite(seg_len) or seg_len <= 1e-6:
            continue
        pos = 0.0
        while pos < seg_len - 1e-6:
            if steps >= _MAX_POLYLINE_STEPS:
                return
            steps += 1
            phase = (dist_along + pos) % pattern
            if phase >= pattern - 1e-9:
                phase = 0.0
            if phase < dash_len:
                step = min(dash_len - phase, seg_len - pos)
                t0 = pos / seg_len
                t1 = (pos + step) / seg_len
                draw.line(
                    (
                        ax + (bx - ax) * t0,
                        ay + (by - ay) * t0,
                        ax + (bx - ax) * t1,
                        ay + (by - ay) * t1,
                    ),
                    fill=fill,
                    width=width,
                )
            else:
                step = min(pattern - phase, seg_len - pos)
            if not math.isfinite(step) or step <= 1e-9:
                break
            next_pos = pos + step
            if next_pos <= pos:
                break
            pos = next_pos
        dist_along += seg_len


def _draw_dotted_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    *,
    spacing: float,
    dot_radius: float,
    fill: int,
) -> None:
    """ポリラインに沿って一定間隔で点を描画する。"""
    if not math.isfinite(spacing) or spacing <= 0 or not math.isfinite(dot_radius):
        return
    dist_along = 0.0
    next_dot = 0.0
    steps = 0
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        if not (
            math.isfinite(ax)
            and math.isfinite(ay)
            and math.isfinite(bx)
            and math.isfinite(by)
        ):
            continue
        seg_len = math.hypot(bx - ax, by - ay)
        if not math.isfinite(seg_len) or seg_len <= 1e-6:
            continue
        while next_dot <= dist_along + seg_len + 1e-6:
            if steps >= _MAX_POLYLINE_STEPS:
                return
            steps += 1
            t = max(0.0, min(1.0, (next_dot - dist_along) / seg_len))
            px = ax + (bx - ax) * t
            py = ay + (by - ay) * t
            draw.ellipse(
                (px - dot_radius, py - dot_radius, px + dot_radius, py + dot_radius),
                fill=fill,
            )
            advanced = next_dot + spacing
            if advanced <= next_dot:
                return
            next_dot = advanced
        dist_along += seg_len


def _draw_styled_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    *,
    pattern: Optional[tuple[tuple[float, bool], ...]],
    fill: int,
    width: int,
) -> None:
    """実線・破線・点線・一点鎖線のパターンでポリラインを描画する。"""
    if len(points) < 2:
        return
    if not pattern:
        draw.line(points, fill=fill, width=width, joint="curve")
        return
    clean = [
        (length, on)
        for length, on in pattern
        if math.isfinite(length) and length > 1e-9
    ]
    if not clean:
        return
    pat_index = 0
    pat_remaining = clean[0][0]
    pat_on = clean[0][1]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        seg_len = math.hypot(bx - ax, by - ay)
        if seg_len <= 1e-6 or not math.isfinite(seg_len):
            continue
        pos = 0.0
        guard = 0
        while pos < seg_len - 1e-6 and guard < 100000:
            guard += 1
            step = min(pat_remaining, seg_len - pos)
            if pat_on and step > 0:
                t0 = pos / seg_len
                t1 = (pos + step) / seg_len
                draw.line(
                    (
                        ax + (bx - ax) * t0,
                        ay + (by - ay) * t0,
                        ax + (bx - ax) * t1,
                        ay + (by - ay) * t1,
                    ),
                    fill=fill,
                    width=width,
                )
            pos += step
            pat_remaining -= step
            if pat_remaining <= 1e-9:
                pat_index = (pat_index + 1) % len(clean)
                pat_remaining = clean[pat_index][0]
                pat_on = clean[pat_index][1]


def _series_pattern(
    style: str, s: float
) -> Optional[tuple[tuple[float, bool], ...]]:
    if style == "dashed":
        return ((12.0 * s, True), (7.0 * s, False))
    if style == "dotted":
        return ((2.5 * s, True), (5.0 * s, False))
    if style == "dashdot":
        return ((12.0 * s, True), (5.0 * s, False), (2.5 * s, True), (5.0 * s, False))
    return None


def _draw_marker(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    *,
    shape: str,
    radius: float,
    fill: int,
    outline: int,
) -> None:
    """系列を区別するためのマーカー（●■▲◆）を描画する。"""
    r = max(1.5, radius)
    if shape == "circle":
        draw.ellipse((x - r, y - r, x + r, y + r), fill=outline, outline=outline)
    elif shape == "square":
        draw.rectangle(
            (x - r, y - r, x + r, y + r),
            fill=fill,
            outline=outline,
            width=max(1, round(r * 0.5)),
        )
    elif shape == "triangle":
        draw.polygon(
            [(x, y - r * 1.2), (x + r * 1.15, y + r * 0.95), (x - r * 1.15, y + r * 0.95)],
            fill=outline,
        )
    else:  # diamond
        draw.polygon(
            [(x, y - r * 1.25), (x + r * 1.25, y), (x, y + r * 1.25), (x - r * 1.25, y)],
            fill=fill,
            outline=outline,
        )


def _draw_badge_box(
    draw: ImageDraw.ImageDraw,
    box: tuple[float, float, float, float],
    *,
    radius: float,
    fill: int,
    border_width: int,
    border_style: str,
    scale: float,
) -> None:
    """実線・点線・破線の角丸バッジ枠を描画する。"""
    if border_style == "solid":
        draw.rounded_rectangle(
            box,
            radius=radius,
            fill=fill,
            outline=COLOR_BLACK if border_width > 0 else None,
            width=border_width,
        )
        return

    draw.rounded_rectangle(box, radius=radius, fill=fill)
    inset = border_width / 2.0
    pts = _rounded_rect_perimeter_points(
        box[0] + inset,
        box[1] + inset,
        box[2] - inset,
        box[3] - inset,
        max(0.0, radius - inset),
    )
    if border_style == "dotted":
        _draw_dotted_polyline(
            draw,
            pts,
            spacing=max(3.5, 4.8 * scale),
            dot_radius=max(0.9, border_width * 0.5),
            fill=COLOR_BLACK,
        )
        return

    dash_len = max(4.0, 8.0 * scale)
    gap_len = max(3.0, 5.0 * scale)
    _draw_patterned_polyline(
        draw,
        pts,
        dash_len=dash_len,
        gap_len=gap_len,
        fill=COLOR_BLACK,
        width=max(1, border_width),
    )


class _FontPack:
    """Regular / Bold フォントをサイズ別にキャッシュして提供する。"""

    def __init__(self, regular_path: Path, bold_path: Path, scale: float) -> None:
        self._regular = str(regular_path)
        self._bold = str(bold_path)
        self._scale = scale

    def regular(self, px: float) -> ImageFont.FreeTypeFont:
        return _load_font(self._regular, max(8, round(px * self._scale)))

    def bold(self, px: float) -> ImageFont.FreeTypeFont:
        return _load_font(self._bold, max(8, round(px * self._scale)))


def _draw_header(
    draw: ImageDraw.ImageDraw,
    data: DashboardData,
    fonts: _FontPack,
    *,
    x0: float,
    x1: float,
    y0: float,
    s: float,
) -> float:
    """ヘッダを描画し、下端の Y 座標を返す。"""
    f_label = fonts.bold(19)
    f_time = fonts.bold(36)
    f_tz = fonts.bold(16)

    # 右側（最終更新・時刻・タイムゾーン）
    y_right = y0
    draw.text((x1, y_right), "最終更新", font=f_label, fill=COLOR_TEXT_SUB, anchor="ra")
    y_right += round(22 * s)
    draw.text((x1, y_right), data.updated_label, font=f_time, fill=COLOR_BLACK, anchor="ra")
    y_right += round(39 * s)
    draw.text((x1, y_right), data.display_tz, font=f_tz, fill=COLOR_MUTED, anchor="ra")
    right_bottom = y_right + round(20 * s)

    # 左側（日付＋曜日、下揃え）用の幅を先に測る
    f_date = fonts.bold(48)
    f_weekday = fonts.bold(32)
    date_text = data.date_label
    date_w = draw.textlength(date_text, font=f_date)

    # Kindle 本体のバッテリー残量（「最終更新」の左隣、右揃え）
    right_w = max(
        draw.textlength("最終更新", font=f_label),
        draw.textlength(data.updated_label, font=f_time),
        draw.textlength(data.display_tz, font=f_tz),
    )
    batt_right = x1 - right_w - round(26 * s)
    max_batt_w = batt_right - (x0 + date_w + round(90 * s))
    if max_batt_w > round(80 * s):
        f_batt_label = fonts.bold(19)
        f_batt_value = fonts.bold(26)
        draw.text(
            (batt_right, y0 + round(2 * s)),
            "Kindle バッテリー",
            font=f_batt_label,
            fill=COLOR_TEXT_SUB,
            anchor="ra",
        )
        batt_text = _truncate_text(
            draw, data.kindle_battery_label, f_batt_value, max_batt_w
        )
        draw.text(
            (batt_right, y0 + round(27 * s)),
            batt_text,
            font=f_batt_value,
            fill=COLOR_BLACK,
            anchor="ra",
        )

    baseline_y = right_bottom - round(6 * s)
    draw.text((x0, baseline_y), date_text, font=f_date, fill=COLOR_BLACK, anchor="ls")
    draw.text(
        (x0 + date_w + round(6 * s), baseline_y),
        f"({data.weekday_label})",
        font=f_weekday,
        fill=COLOR_BLACK,
        anchor="ls",
    )

    line_y = right_bottom + round(8 * s)
    line_w = max(2, round(4 * s))
    draw.line((x0, line_y, x1, line_y), fill=COLOR_BLACK, width=line_w)
    return line_y + line_w / 2.0


def _draw_card(
    draw: ImageDraw.ImageDraw,
    fonts: _FontPack,
    *,
    box: tuple[float, float, float, float],
    title: str,
    main: str,
    sub: str,
    main_px: float,
    is_mock: bool,
    s: float,
) -> None:
    """サマリーカード 1 枚を描画する。"""
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(
        box,
        radius=round(10 * s),
        fill=COLOR_WHITE,
        outline=COLOR_BLACK,
        width=max(2, round(3 * s)),
    )
    pad_x = round(14 * s)
    inner_x = x0 + pad_x
    inner_w = (x1 - x0) - 2 * pad_x

    f_title = fonts.bold(20)
    f_main = fonts.bold(main_px)
    f_sub = fonts.bold(19)

    title_y = y0 + round(8 * s)
    draw.text((inner_x, title_y), title, font=f_title, fill=COLOR_DARK, anchor="la")
    if is_mock:
        title_w = draw.textlength(title, font=f_title)
        f_mock = fonts.bold(14)
        mock_text = "(仮)"
        mock_w = draw.textlength(mock_text, font=f_mock)
        bx0 = inner_x + title_w + round(6 * s)
        by0 = title_y + round(1 * s)
        bx1 = bx0 + mock_w + round(10 * s)
        by1 = by0 + round(20 * s)
        draw.rounded_rectangle(
            (bx0, by0, bx1, by1),
            radius=round(4 * s),
            fill=COLOR_WHITE,
            outline=COLOR_BLACK,
            width=max(1, round(2 * s)),
        )
        draw.text(
            ((bx0 + bx1) / 2.0, (by0 + by1) / 2.0),
            mock_text,
            font=f_mock,
            fill=COLOR_BLACK,
            anchor="mm",
        )

    main_y = y0 + (y1 - y0) * 0.50
    main_fit = _truncate_text(draw, main, f_main, inner_w)
    draw.text((inner_x, main_y), main_fit, font=f_main, fill=COLOR_BLACK, anchor="lm")

    sub_y = y1 - round(9 * s)
    sub_fit = _truncate_text(draw, sub, f_sub, inner_w)
    draw.text((inner_x, sub_y), sub_fit, font=f_sub, fill=COLOR_TEXT_SUB, anchor="ld")


def _draw_summary(
    draw: ImageDraw.ImageDraw,
    data: DashboardData,
    fonts: _FontPack,
    *,
    x0: float,
    x1: float,
    y0: float,
    s: float,
) -> float:
    """2×2 サマリーカード群を描画し、下端の Y 座標を返す。"""
    gap = round(10 * s)
    card_w = (x1 - x0 - gap) / 2.0
    card_h = round(104 * s)

    cards = (
        (
            0,
            0,
            "最終授乳・ミルクから",
            data.last_feed_elapsed,
            data.last_feed_detail,
            42.0,
            False,
        ),
        (
            1,
            0,
            "今日のミルク",
            data.milk_total_label,
            f"{data.milk_count_label}（Formula 合計）",
            42.0,
            False,
        ),
        (
            0,
            1,
            "今日のおむつ",
            data.diaper_count_label,
            data.diaper_detail_label,
            42.0,
            False,
        ),
        (
            1,
            1,
            "室内温湿度",
            f"{data.sensor.temperature_label} / {data.sensor.humidity_label}",
            data.sensor.detail,
            38.0,
            data.sensor.is_mock,
        ),
    )

    for col, row, title, main, sub, main_px, is_mock in cards:
        cx0 = x0 + col * (card_w + gap)
        cy0 = y0 + row * (card_h + gap)
        _draw_card(
            draw,
            fonts,
            box=(cx0, cy0, cx0 + card_w, cy0 + card_h),
            title=title,
            main=main,
            sub=sub,
            main_px=main_px,
            is_mock=is_mock,
            s=s,
        )

    y = y0 + 2 * card_h + gap

    # 「ミルトンの前回の交換」（Custom1）は全幅の横長カードで表示する
    milk_change_h = round(78 * s)
    _draw_milk_change_card(
        draw,
        fonts,
        box=(x0, y, x1, y + milk_change_h),
        value=data.milk_change_label,
        s=s,
    )
    return y + milk_change_h


def _draw_milk_change_card(
    draw: ImageDraw.ImageDraw,
    fonts: _FontPack,
    *,
    box: tuple[float, float, float, float],
    value: str,
    s: float,
) -> None:
    """「ミルトンの前回の交換」用の全幅カードを描画する。"""
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(
        box,
        radius=round(10 * s),
        fill=COLOR_WHITE,
        outline=COLOR_BLACK,
        width=max(2, round(3 * s)),
    )
    pad_x = round(14 * s)
    inner_x = x0 + pad_x
    inner_w = (x1 - x0) - 2 * pad_x

    f_title = fonts.bold(20)
    f_sub = fonts.bold(17)
    f_main = fonts.bold(36)

    title_y = y0 + round(8 * s)
    draw.text(
        (inner_x, title_y),
        "ミルトンの前回の交換",
        font=f_title,
        fill=COLOR_DARK,
        anchor="la",
    )
    sub_text = "粉ミルクの交換（Custom1）"
    sub_fit = _truncate_text(draw, sub_text, f_sub, inner_w * 0.5)
    draw.text(
        (x1 - pad_x, title_y + round(2 * s)),
        sub_fit,
        font=f_sub,
        fill=COLOR_MUTED,
        anchor="ra",
    )

    main_y = y0 + round(50 * s)
    main_fit = _truncate_text(draw, value, f_main, inner_w)
    draw.text((inner_x, main_y), main_fit, font=f_main, fill=COLOR_BLACK, anchor="lm")


def _draw_sensor_chart(
    draw: ImageDraw.ImageDraw,
    data: DashboardData,
    fonts: _FontPack,
    *,
    x0: float,
    x1: float,
    y0: float,
    s: float,
) -> float:
    """室内温湿度の 12 時間推移グラフ（見出し＋全幅カード）を描画し、下端 Y を返す。"""
    chart = data.sensor_chart
    gap = round(11 * s)
    f_head_title = fonts.bold(28)
    f_head_note = fonts.bold(18)

    head_base_y = y0 + round(28 * s)
    draw.text(
        (x0 + round(2 * s), head_base_y),
        "室内温湿度の推移（直近12時間）",
        font=f_head_title,
        fill=COLOR_BLACK,
        anchor="ls",
    )
    note = "仮データ（実測値なし）" if chart.is_mock else "実測値"
    draw.text(
        (x1 - round(2 * s), head_base_y),
        note,
        font=f_head_note,
        fill=COLOR_MUTED,
        anchor="rs",
    )
    y = head_base_y + gap

    card_h = round(308 * s)
    draw.rounded_rectangle(
        (x0, y, x1, y + card_h),
        radius=round(10 * s),
        fill=COLOR_WHITE,
        outline=COLOR_BLACK,
        width=max(2, round(3 * s)),
    )

    pad_x = round(14 * s)
    inner_x = x0 + pad_x
    inner_w = (x1 - x0) - 2 * pad_x
    series_colors = (COLOR_BLACK, COLOR_MUTED, COLOR_DARK, COLOR_BORDER_ROW)

    # 凡例（線種・マーカー・計測器名）
    legend_y = y + round(20 * s)
    cur_x = inner_x
    f_legend = fonts.bold(17)
    for idx, series in enumerate(chart.series):
        color = series_colors[idx % len(series_colors)]
        sample_x0 = cur_x
        sample_x1 = cur_x + round(36 * s)
        _draw_styled_polyline(
            draw,
            [(sample_x0, legend_y), (sample_x1, legend_y)],
            pattern=_series_pattern(series.style, s),
            fill=color,
            width=max(2, round(3 * s)),
        )
        _draw_marker(
            draw,
            (sample_x0 + sample_x1) / 2.0,
            legend_y,
            shape=series.marker,
            radius=round(4.2 * s),
            fill=COLOR_WHITE,
            outline=color,
        )
        label_x = sample_x1 + round(6 * s)
        label_fit = _truncate_text(draw, series.label, f_legend, round(150 * s))
        draw.text((label_x, legend_y), label_fit, font=f_legend, fill=COLOR_BLACK, anchor="lm")
        cur_x = label_x + draw.textlength(label_fit, font=f_legend) + round(20 * s)

    plot_x0 = inner_x + round(64 * s)
    plot_x1 = x0 + (x1 - x0) - pad_x - round(4 * s)
    plot_w = max(10.0, plot_x1 - plot_x0)
    f_panel_title = fonts.bold(18)
    f_axis = fonts.regular(16)

    def draw_panel(
        panel_top: float,
        title: str,
        ticks: tuple[tuple[float, str], ...],
        points_attr: str,
        show_time_axis: bool,
    ) -> float:
        draw.text((inner_x, panel_top), title, font=f_panel_title, fill=COLOR_DARK, anchor="la")
        plot_top = panel_top + round(30 * s)
        plot_h = round(80 * s)
        plot_bottom = plot_top + plot_h

        # 横グリッドと Y 軸ラベル
        for norm, label in ticks:
            gy = plot_bottom - norm * plot_h
            draw.line((plot_x0, gy, plot_x1, gy), fill=COLOR_BORDER_ROW, width=1)
            draw.text(
                (plot_x0 - round(6 * s), gy),
                label,
                font=f_axis,
                fill=COLOR_MUTED,
                anchor="rm",
            )
        # 縦グリッド
        for norm, _label in chart.time_ticks[1:-1]:
            gx = plot_x0 + norm * plot_w
            draw.line((gx, plot_top, gx, plot_bottom), fill=COLOR_GRID_LIGHT, width=1)

        axis_w = max(2, round(2 * s))
        draw.line((plot_x0, plot_top, plot_x0, plot_bottom), fill=COLOR_BLACK, width=axis_w)
        draw.line((plot_x0, plot_bottom, plot_x1, plot_bottom), fill=COLOR_BLACK, width=axis_w)

        # 系列の線とマーカー
        for idx, series in enumerate(chart.series):
            color = series_colors[idx % len(series_colors)]
            norm_points = getattr(series, points_attr)
            pts = [
                (plot_x0 + px * plot_w, plot_bottom - py * plot_h)
                for px, py in norm_points
            ]
            if len(pts) >= 2:
                _draw_styled_polyline(
                    draw,
                    pts,
                    pattern=_series_pattern(series.style, s),
                    fill=color,
                    width=max(2, round(3 * s)),
                )
            for px, py in pts:
                _draw_marker(
                    draw,
                    px,
                    py,
                    shape=series.marker,
                    radius=round(3.8 * s),
                    fill=COLOR_WHITE,
                    outline=color,
                )

        if show_time_axis:
            label_y = plot_bottom + round(6 * s)
            for norm, label in chart.time_ticks:
                tx = plot_x0 + norm * plot_w
                if norm <= 0.001:
                    anchor = "la"
                    tx = plot_x0
                elif norm >= 0.999:
                    anchor = "ra"
                    tx = plot_x1
                else:
                    anchor = "ma"
                draw.text((tx, label_y), label, font=f_axis, fill=COLOR_MUTED, anchor=anchor)
        return plot_bottom

    temp_bottom = draw_panel(
        y + round(38 * s), "温度 (℃)", chart.temp_ticks, "temp_points", False
    )
    draw_panel(
        temp_bottom + round(12 * s),
        "湿度 (%)",
        chart.humidity_ticks,
        "humidity_points",
        True,
    )
    return y + card_h


def _draw_state_box(
    draw: ImageDraw.ImageDraw,
    fonts: _FontPack,
    *,
    box: tuple[float, float, float, float],
    title: str,
    bodies: tuple[str, ...],
    is_error: bool,
    s: float,
) -> None:
    """エラー・空状態のメッセージ枠を描画する。"""
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(
        box,
        radius=round(10 * s),
        fill=COLOR_WHITE,
        outline=COLOR_BLACK,
        width=max(2, round(3 * s)),
    )
    f_title = fonts.bold(40)
    f_body = fonts.regular(23)
    max_body_w = min(round(820 * s), (x1 - x0) - round(56 * s))

    wrapped_paragraphs = [_wrap_text(draw, body, f_body, max_body_w) for body in bodies]
    title_h = round(50 * s)
    line_h = round(32 * s)
    para_gap = round(14 * s)

    total_h = title_h
    if is_error:
        total_h += round(12 * s)
    for lines in wrapped_paragraphs:
        total_h += para_gap + len(lines) * line_h

    cx = (x0 + x1) / 2.0
    cur_y = max(y0 + round(24 * s), (y0 + y1 - total_h) / 2.0)

    draw.text((cx, cur_y), title, font=f_title, fill=COLOR_BLACK, anchor="ma")
    cur_y += title_h
    if is_error:
        title_w = draw.textlength(title, font=f_title)
        draw.line(
            (cx - title_w / 2.0, cur_y, cx + title_w / 2.0, cur_y),
            fill=COLOR_BLACK,
            width=max(2, round(4 * s)),
        )
        cur_y += round(12 * s)

    for lines in wrapped_paragraphs:
        cur_y += para_gap
        for line in lines:
            if cur_y + line_h > y1 - round(16 * s):
                return
            draw.text((cx, cur_y), line, font=f_body, fill=COLOR_BLACK, anchor="ma")
            cur_y += line_h


def _draw_timeline_row(
    draw: ImageDraw.ImageDraw,
    row: TimelineRow,
    index: int,
    fonts: _FontPack,
    *,
    x0: float,
    x1: float,
    y0: float,
    row_h: float,
    dense: bool,
    s: float,
) -> None:
    """タイムライン 1 行を描画する。"""
    y1 = y0 + row_h
    if index % 2 == 1:
        draw.rectangle((x0, y0, x1, y1), fill=COLOR_ROW_ALT)
    draw.line((x0, y1 - 1, x1, y1 - 1), fill=COLOR_BORDER_ROW, width=1)

    gap = round((7 if dense else 9) * s)
    pad_x = round(5 * s)
    cur_x = x0 + pad_x
    cy = (y0 + y1) / 2.0

    # 時刻列（日付＋時刻）
    time_w = round((168 if dense else 208) * s)
    f_time = fonts.bold(22 if dense else 27)
    if row.sub_time_label:
        f_sub = fonts.bold(11.5 if dense else 14)
        draw.text(
            (cur_x, y0 + row_h * 0.32),
            row.time_label,
            font=f_time,
            fill=COLOR_BLACK,
            anchor="lm",
        )
        draw.text(
            (cur_x, y0 + row_h * 0.77),
            row.sub_time_label,
            font=f_sub,
            fill=COLOR_TEXT_SUB,
            anchor="lm",
        )
    else:
        draw.text((cur_x, cy), row.time_label, font=f_time, fill=COLOR_BLACK, anchor="lm")
    cur_x += time_w + gap

    # バッジ列
    is_other = row.css_class == "other"
    if is_other:
        badge_w = round((180 if dense else 230) * s)
        badge_px = 13.0 if dense else 17.0
    else:
        badge_w = round((108 if dense else 126) * s)
        badge_px = 17.0 if dense else 22.0

    badge_h = round((24 if dense else 32) * s)
    by0 = cy - badge_h / 2.0
    by1 = cy + badge_h / 2.0
    badge_box = (cur_x, by0, cur_x + badge_w, by1)

    if row.css_class == "feed":
        bg, fg, bw, style = COLOR_BLACK, COLOR_WHITE, max(1, round(2 * s)), "solid"
    elif row.css_class == "sleep":
        bw = max(1, round((2 if dense else 3) * s))
        bg, fg, style = COLOR_SLEEP_BG, COLOR_BLACK, "solid"
    elif row.css_class == "diaper":
        bg, fg, bw, style = COLOR_DIAPER_BG, COLOR_BLACK, max(1, round(2 * s)), "dotted"
    else:
        bg, fg, bw, style = COLOR_WHITE, COLOR_BLACK, max(1, round(2 * s)), "dashed"

    _draw_badge_box(
        draw,
        badge_box,
        radius=round(6 * s),
        fill=bg,
        border_width=bw,
        border_style=style,
        scale=s,
    )
    f_badge = fonts.bold(badge_px)
    badge_text = _truncate_text(draw, row.badge, f_badge, badge_w - round(10 * s))
    draw.text((cur_x + badge_w / 2.0, cy), badge_text, font=f_badge, fill=fg, anchor="mm")
    cur_x += badge_w + gap

    # 値列
    if is_other:
        value_w = round((100 if dense else 120) * s)
    else:
        value_w = round((130 if dense else 164) * s)
    if row.value:
        f_val = fonts.bold(20 if dense else 25)
        val_text = _truncate_text(draw, row.value, f_val, value_w)
        draw.text((cur_x, cy), val_text, font=f_val, fill=COLOR_BLACK, anchor="lm")
    cur_x += value_w + gap

    # メモ列
    memo_w = (x1 - pad_x) - cur_x
    if row.memo and memo_w > 10:
        f_memo = fonts.regular(16.5 if dense else 21)
        memo_text = _truncate_text(draw, row.memo, f_memo, memo_w)
        draw.text((cur_x, cy), memo_text, font=f_memo, fill=COLOR_DARK, anchor="lm")


def render_dashboard_png(
    data: DashboardData,
    *,
    width: int,
    height: int,
    regular_font_path: Optional[Path | str] = None,
    bold_font_path: Optional[Path | str] = None,
) -> bytes:
    """``DashboardData`` を Pillow で直接描画し 8-bit グレースケール PNG を返す。"""
    reg_path = (
        Path(regular_font_path)
        if regular_font_path is not None
        else _find_font_path("FONT_REGULAR_PATH", _REGULAR_FONT_CANDIDATES)
    )
    try:
        bold_path = (
            Path(bold_font_path)
            if bold_font_path is not None
            else _find_font_path("FONT_BOLD_PATH", _BOLD_FONT_CANDIDATES)
        )
    except RendererError:
        bold_path = reg_path

    if not reg_path.is_file():
        raise RendererError(f"regular font file does not exist: {reg_path}")
    if not bold_path.is_file():
        raise RendererError(f"bold font file does not exist: {bold_path}")

    s = min(width / BASE_WIDTH, height / BASE_HEIGHT)
    fonts = _FontPack(reg_path, bold_path, s)

    image = Image.new("L", (width, height), COLOR_WHITE)
    draw = ImageDraw.Draw(image)

    pad_x = round(32 * (width / BASE_WIDTH))
    pad_top = round(26 * (height / BASE_HEIGHT))
    pad_bottom = round(24 * (height / BASE_HEIGHT))
    gap = round(11 * s)

    x0 = float(pad_x)
    x1 = float(width - pad_x)
    bottom_limit = float(height - pad_bottom)

    # 1. ヘッダ
    y = _draw_header(draw, data, fonts, x0=x0, x1=x1, y0=float(pad_top), s=s)
    y += gap

    # 3. サマリー 2×2 カード
    y = _draw_summary(draw, data, fonts, x0=x0, x1=x1, y0=y, s=s)
    y += gap

    # 4. 室内温湿度の 12 時間推移グラフ
    y = _draw_sensor_chart(draw, data, fonts, x0=x0, x1=x1, y0=y, s=s)
    y += gap

    # 5. タイムライン見出し
    f_head_title = fonts.bold(28)
    f_head_note = fonts.bold(18)
    head_base_y = y + round(28 * s)
    draw.text(
        (x0 + round(2 * s), head_base_y),
        "直近24時間のタイムライン",
        font=f_head_title,
        fill=COLOR_BLACK,
        anchor="ls",
    )
    timeline_note = f"新しい順 ／ {len(data.rows)}件"
    if data.rows_total > len(data.rows):
        timeline_note += f"（全{data.rows_total}件）"
    draw.text(
        (x1 - round(2 * s), head_base_y),
        timeline_note,
        font=f_head_note,
        fill=COLOR_MUTED,
        anchor="rs",
    )
    y = head_base_y + gap

    # 6. エラー / 空 / タイムライン本体
    if data.error_message:
        _draw_state_box(
            draw,
            fonts,
            box=(x0, y, x1, bottom_limit),
            title="データ取得エラー",
            bodies=(
                data.error_message,
                "DB の状態を確認してください。復旧後は自動的に表示されます。",
            ),
            is_error=True,
            s=s,
        )
    elif data.is_empty:
        _draw_state_box(
            draw,
            fonts,
            box=(x0, y, x1, bottom_limit),
            title="直近24時間の記録はありません",
            bodies=("ピヨログの収集がまだ完了していないか、記録がありません。",),
            is_error=False,
            s=s,
        )
    else:
        border_w = max(2, round(3 * s))
        draw.line((x0, y, x1, y), fill=COLOR_BLACK, width=border_w)
        row_h = float(round((33 if data.dense else 48) * s))
        row_y = y + border_w / 2.0
        max_row_bottom = bottom_limit - border_w / 2.0

        for idx, row in enumerate(data.rows):
            if row_y + row_h > max_row_bottom + 1.0:
                break
            _draw_timeline_row(
                draw,
                row,
                idx,
                fonts,
                x0=x0,
                x1=x1,
                y0=row_y,
                row_h=row_h,
                dense=data.dense,
                s=s,
            )
            row_y += row_h

        draw.line((x0, bottom_limit, x1, bottom_limit), fill=COLOR_BLACK, width=border_w)

    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


class DashboardRenderer:
    """``DashboardData`` を HTML とグレースケール PNG へ変換する。"""

    def __init__(
        self,
        *,
        width: int,
        height: int,
        templates_dir: Optional[Path | str] = None,
        regular_font_path: Optional[Path | str] = None,
        bold_font_path: Optional[Path | str] = None,
    ) -> None:
        self.width = width
        self.height = height
        self._regular_font_path = regular_font_path
        self._bold_font_path = bold_font_path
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
        try:
            return render_dashboard_png(
                data,
                width=self.width,
                height=self.height,
                regular_font_path=self._regular_font_path,
                bold_font_path=self._bold_font_path,
            )
        except RendererError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RendererError(f"failed to render png: {type(exc).__name__}: {exc}") from None
