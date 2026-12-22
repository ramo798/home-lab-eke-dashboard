"""モックデータからサンプル PNG を生成する（DB 不要）。

使い方:
    PYTHONPATH=web/src python web/scripts/generate_sample.py
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kindle_web.dashboard import build_dashboard_data  # noqa: E402
from kindle_web.renderer import DashboardRenderer  # noqa: E402
from kindle_web.storage import PiyologRecord, SensorReading  # noqa: E402

WIDTH = 1072
HEIGHT = 1448
DEFAULT_TIMEOUT_SECONDS = 30


def _install_timeout(seconds: int) -> None:
    """暴走・ハング時にプロセスを確実に終了させる（SIGALRM 対応環境のみ）。"""
    if seconds <= 0 or not hasattr(signal, "SIGALRM"):
        return

    def _on_timeout(_signum, _frame):
        sys.stderr.write(
            f"generate_sample.py timed out after {seconds}s; aborting\n"
        )
        faulthandler.dump_traceback(file=sys.stderr)
        sys.exit(124)

    signal.signal(signal.SIGALRM, _on_timeout)
    signal.alarm(seconds)


def _record(event_id, when, event_type, *, value=None, unit=None, memo=None, raw=None):
    return PiyologRecord(
        event_id=event_id,
        recorded_at=when,
        event_type=event_type,
        numeric_value=value,
        unit=unit,
        memo=memo,
        raw_json=json.dumps(
            raw if raw is not None else {"event_id": event_id, "type": event_type},
            ensure_ascii=False,
        ),
    )


def build_mock_data():
    now = datetime(2026, 12, 16, 7, 30, tzinfo=timezone.utc)  # JST 16:30
    jst = timezone(timedelta(hours=9))

    def at(day, hour, minute=0):
        return datetime(2026, 12, day, hour, minute, tzinfo=jst).astimezone(timezone.utc)

    records = [
        _record("e01", at(15, 20), "Formula", value=100, unit="ml"),
        _record("e02", at(16, 1, 10), "Sleep"),
        _record("e03", at(16, 3, 20), "WakeUp"),
        _record("e04", at(16, 3, 30), "Pee"),
        _record(
            "e05",
            at(16, 5, 40),
            "Poop",
            raw={
                "event_id": "e05",
                "type": "Poop",
                "details": {"amount": "normal", "hardness": "soft", "color": "yellow"},
            },
        ),
        _record("e06", at(16, 5, 50), "Formula", value=120, unit="ml", memo="よく飲む"),
        _record("e07", at(16, 7, 10), "Sleep"),
        _record("e08", at(16, 8, 15), "WakeUp"),
        _record("e09", at(16, 8, 20), "Pee"),
        _record("e10", at(16, 9, 0), "BreastFeeding", memo="左 10分"),
        _record("e11", at(16, 9, 50), "Sleep"),
        _record("e12", at(16, 11, 5), "WakeUp"),
        _record(
            "e13",
            at(16, 11, 15),
            "Poop",
            raw={
                "event_id": "e13",
                "type": "Poop",
                "details": {"amount": "small", "hardness": "normal", "color": "green"},
            },
        ),
        _record("e14", at(16, 11, 20), "Formula", value=140, unit="ml"),
        _record("e15", at(16, 12, 30), "Weight", value=6420, unit="g"),
        _record("e16", at(16, 13, 0), "Pee"),
        _record("e17", at(16, 13, 40), "Sleep"),
        _record("e18", at(16, 14, 55), "WakeUp"),
        _record("e19", at(16, 15, 0), "Formula", value=120, unit="ml"),
        _record("e20", at(16, 15, 10), "Pee"),
        _record("e21", at(16, 15, 40), "UnknownFutureType", value=1, unit="回", memo="新種イベント"),
        _record("e22", at(16, 15, 50), "Sleep"),
        _record("e23", at(16, 16, 5), "ExpressedBreastMilk", value=40, unit="ml"),
        _record("e24", at(16, 16, 10), "Custom1"),
    ]
    sensor = SensorReading(
        recorded_at=at(16, 16, 25),
        device_id="bedroom",
        temperature_c=22.34,
        humidity_pct=48.6,
    )
    return build_dashboard_data(
        records,
        sensor,
        now=now,
        tz=ZoneInfo("Asia/Tokyo"),
        display_tz="Asia/Tokyo",
        last_milk_change=at(15, 21),
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="モックデータからサンプル PNG を生成する")
    parser.add_argument(
        "--timeout",
        type=int,
        default=int(os.environ.get("GENERATE_SAMPLE_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)),
        help="最大実行時間（秒、0 で無効、デフォルト 30）",
    )
    args = parser.parse_args(argv)

    faulthandler.enable()
    _install_timeout(args.timeout)
    try:
        data = build_mock_data()
        renderer = DashboardRenderer(width=WIDTH, height=HEIGHT)
        png = renderer.render_png(data)
        out = ROOT / "samples" / "dashboard-sample.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        print(f"wrote {out} ({len(png)} bytes)")
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.alarm(0)


if __name__ == "__main__":
    main()
