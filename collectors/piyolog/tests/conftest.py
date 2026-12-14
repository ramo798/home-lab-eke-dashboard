"""テスト共通設定。

- ``src/`` を import パスに追加する（パッケージをインストールせずにテストするため）
- httpx の INFO ログを抑止する（本番の ``configure_logging()`` と同じ理由:
  httpx は INFO レベルでリクエスト URL 全文＝シークレットを出力するため）
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


@pytest.fixture(autouse=True)
def _quiet_httpx_logging():
    """httpx/httpcore の INFO ログを抑制し、シークレットを含む URL ログが出ないようにする。"""
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
