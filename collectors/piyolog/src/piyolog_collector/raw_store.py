"""API レスポンス全体の生データ保存。

取得したフィードの HTTP レスポンスボディを、マウントされたディレクトリへ
1 回の取得につき 1 ファイル（UTF-8 JSON）として保存する。パース前の
レスポンスそのものを残すため、トップレベルのメタデータや不正な record も
欠落せず保持される。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


class RawArchiveError(Exception):
    """生レスポンスのファイル保存に失敗した。"""


class RawFeedArchive:
    """フィードの生レスポンスをディレクトリへ保存する。"""

    def __init__(self, directory: str | Path) -> None:
        self._directory = Path(directory)

    @property
    def directory(self) -> Path:
        return self._directory

    def save(self, raw_body: bytes, *, fetched_at: Optional[datetime] = None) -> Path:
        """レスポンスボディを書き出し、保存先パスを返す。

        ファイル名は UTC の取得時刻（マイクロ秒まで）ベース。衝突した場合は
        連番を付与する。一時ファイルへ書いてから ``os.replace`` するため、
        途中終了時に不完全なファイルが残らない。
        """
        timestamp = fetched_at or datetime.now(timezone.utc)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        timestamp = timestamp.astimezone(timezone.utc)
        stem = timestamp.strftime("%Y%m%dT%H%M%S.%fZ")

        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            path = self._unique_path(stem)
            tmp_path = path.with_name(f".{path.name}.tmp-{os.getpid()}")
            try:
                tmp_path.write_bytes(raw_body)
                os.replace(tmp_path, path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise RawArchiveError(
                f"failed to save raw feed response to {self._directory}: "
                f"{type(exc).__name__}: {exc}"
            ) from None
        return path

    def _unique_path(self, stem: str) -> Path:
        path = self._directory / f"{stem}.json"
        counter = 1
        while path.exists():
            path = self._directory / f"{stem}-{counter}.json"
            counter += 1
        return path
