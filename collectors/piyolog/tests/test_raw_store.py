"""raw_store モジュールのテスト（API レスポンス全体の生データ保存）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from piyolog_collector.raw_store import RawArchiveError, RawFeedArchive


def test_save_writes_exact_bytes_to_timestamped_file(tmp_path):
    raw = b'{"schema_version": 1, "records": [{"event_id": "ev-1"}]}'
    archive = RawFeedArchive(tmp_path / "nested")
    fetched_at = datetime(2026, 12, 16, 15, 30, 0, 123456, tzinfo=timezone.utc)

    path = archive.save(raw, fetched_at=fetched_at)

    assert path.parent == tmp_path / "nested"
    assert path.name == "20261216T153000.123456Z.json"
    assert path.read_bytes() == raw
    assert json.loads(path.read_text(encoding="utf-8"))["records"][0]["event_id"] == "ev-1"


def test_save_uses_unique_names_on_collision(tmp_path):
    archive = RawFeedArchive(tmp_path)
    fetched_at = datetime(2026, 12, 16, 15, 30, 0, tzinfo=timezone.utc)

    first = archive.save(b"{}", fetched_at=fetched_at)
    second = archive.save(b"{}", fetched_at=fetched_at)

    assert first != second
    assert second.name == "20261216T153000.000000Z-1.json"
    assert first.exists() and second.exists()


def test_save_raises_raw_archive_error_when_directory_is_a_file(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    archive = RawFeedArchive(blocker)

    with pytest.raises(RawArchiveError, match="failed to save raw feed response"):
        archive.save(b"{}")
