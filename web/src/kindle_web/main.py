"""コンテナ起動エントリポイント。"""

from __future__ import annotations

import logging
import os
import sys

import uvicorn

from kindle_web.app import create_app
from kindle_web.config import ConfigError, WebConfig

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = WebConfig.from_env()
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        sys.exit(1)

    app = create_app(config)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=config.listen_port,
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )


if __name__ == "__main__":
    main()
