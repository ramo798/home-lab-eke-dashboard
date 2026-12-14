"""メインループ（設計書 02 §3.5）。

- 起動時に 1 回取得・保存し、以降は ``PIYOLOG_POLL_INTERVAL_SECONDS`` ごとに繰り返す
- 1 サイクルの失敗でプロセスを落とさず、次回インターバルでリトライする
- ``SIGTERM`` / ``SIGINT`` でスリープを即座に中断して正常終了する
- ``RUN_ONCE=true`` なら 1 回だけ実行して終了する

実行::

    python -m piyolog_collector.main
"""

from __future__ import annotations

import logging
import signal
import sys
import threading

from piyolog_collector.config import CollectorConfig, ConfigError
from piyolog_collector.fetcher import FeedFetchError, PiyologFetcher
from piyolog_collector.parser import FeedParseError, parse_feed_payload
from piyolog_collector.storage import PiyologStorage, StorageError, connect_quack

logger = logging.getLogger("piyolog_collector")

#: ぴよログ公式仕様が推奨する同一 URL への最大アクセス頻度（1 分に 1 回程度）
RECOMMENDED_MIN_INTERVAL_SECONDS = 60.0


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx は INFO レベルで "HTTP Request: GET <URL 全文>" をログ出力する。
    # フィード URL はシークレットを含むため、このログを抑止（WARNING 以下に）する。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


class Collector:
    """取得 → パース → 保存の 1 サイクルとポーリングループを管理する。"""

    def __init__(self, config: CollectorConfig) -> None:
        self._config = config
        self._stop_event = threading.Event()
        self._fetcher = PiyologFetcher(config)
        self._storage: PiyologStorage | None = None

    # ------------------------------------------------------------------
    # シグナルハンドリング（スリープを即座に中断する）
    # ------------------------------------------------------------------
    def request_stop(self, signum=None, frame=None) -> None:
        logger.info("stop requested (signal=%s)", signum)
        self._stop_event.set()

    # ------------------------------------------------------------------
    # ストレージ接続の遅延確立と復旧
    # ------------------------------------------------------------------
    def _get_storage(self) -> PiyologStorage:
        if self._storage is None:
            conn = connect_quack(self._config)
            storage = PiyologStorage(conn, table="remote.piyolog_events", scrub=self._config.scrub)
            storage.ensure_table()
            self._storage = storage
        return self._storage

    def _drop_storage(self) -> None:
        """接続を破棄し、次サイクルでつくり直す（db 再起動への追従用）。"""
        if self._storage is not None:
            try:
                self._storage.close()
            finally:
                self._storage = None

    # ------------------------------------------------------------------
    def run_cycle(self) -> None:
        """1 回分の取得・保存。失敗時は例外を送出する（呼び出し側で処理）。"""
        payload = self._fetcher.fetch_feed()
        events = parse_feed_payload(payload)
        storage = self._get_storage()
        try:
            result = storage.upsert_events(events)
        except StorageError:
            # 接続が壊れている可能性があるので破棄し、次サイクルで再接続する
            self._drop_storage()
            raise
        logger.info(
            "cycle complete: fetched=%d inserted=%d updated=%d",
            len(events),
            result.inserted,
            result.updated,
        )

    def run(self) -> int:
        """メインループ。終了コードを返す（0=正常終了）。"""
        config = self._config

        if config.run_once:
            try:
                self.run_cycle()
            except Exception as exc:
                logger.error("run_once cycle failed: %s", self._sanitize_exception(exc))
                return 1
            return 0

        while not self._stop_event.is_set():
            try:
                self.run_cycle()
            except Exception as exc:
                # 1 サイクルの失敗でクラッシュさせず、次回インターバルでリトライ
                logger.error(
                    "cycle failed; will retry next interval: %s", self._sanitize_exception(exc)
                )
            if self._stop_event.is_set():
                break
            logger.info("sleeping %.0fs until next poll", config.poll_interval_seconds)
            if self._stop_event.wait(config.poll_interval_seconds):
                break
        return 0

    def shutdown(self) -> None:
        logger.info("piyolog-collector shutting down")
        self._drop_storage()
        try:
            self._fetcher.close()
        except Exception as exc:  # close 失敗は握りつぶして終了を優先
            logger.warning("error while closing fetcher: %s", self._sanitize_exception(exc))

    # ------------------------------------------------------------------
    def _sanitize_exception(self, exc: Exception) -> str:
        """例外をログに出せる文字列にする（シークレットの最終防護線）。"""
        return self._config.scrub(f"{type(exc).__name__}: {exc}")

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event


def main() -> int:
    configure_logging()

    try:
        config = CollectorConfig.from_env()
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return 2

    logger.info(
        "piyolog-collector starting: quack=%s:%d poll_interval=%ss run_once=%s",
        config.quack_host,
        config.quack_port,
        config.poll_interval_seconds,
        config.run_once,
    )
    # URL 全文は絶対にログに出せないため、マスク済み表現のみ出力する
    logger.info("fetching piyolog data feed: %s", config.masked_feed_url)
    if config.poll_interval_seconds < RECOMMENDED_MIN_INTERVAL_SECONDS:
        logger.warning(
            "PIYOLOG_POLL_INTERVAL_SECONDS=%.0fs is below the ~%.0fs recommended "
            "by the piyolog data-feed spec; consider a longer interval",
            config.poll_interval_seconds,
            RECOMMENDED_MIN_INTERVAL_SECONDS,
        )

    collector = Collector(config)
    signal.signal(signal.SIGTERM, collector.request_stop)
    signal.signal(signal.SIGINT, collector.request_stop)

    try:
        return collector.run()
    finally:
        collector.shutdown()


if __name__ == "__main__":
    sys.exit(main())
