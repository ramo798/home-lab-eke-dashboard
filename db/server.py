#!/usr/bin/env python3
"""DuckDB `quack` server wrapper.

`CALL quack_serve(...)` starts an asynchronous server thread inside the
DuckDB process, but the process (and with it the server) exits as soon as
this script ends. This wrapper keeps the process alive and:

  1. reads the environment (QUACK_HOST, QUACK_PORT, QUACK_TOKEN, DUCKDB_PATH)
     and fails fast when QUACK_TOKEN is unset or shorter than 4 characters,
  2. opens the persistent database file (DUCKDB_PATH),
  3. installs and loads the `quack` extension (pre-cached at docker build
     time, so INSTALL is a no-op and startup works offline),
  4. applies db/init.sql (idempotent: CREATE TABLE IF NOT EXISTS ...),
  5. starts the quack server on 0.0.0.0:$QUACK_PORT,
  6. waits for SIGTERM/SIGINT, then stops the server and closes the
     connection (checkpointing the database) before exiting cleanly.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import duckdb

logger = logging.getLogger("quack-server")

DEFAULT_QUACK_PORT = 9494
DEFAULT_DUCKDB_PATH = "/data/warehouse.duckdb"
MIN_TOKEN_CHARS = 4


class StartupError(RuntimeError):
    """Fatal configuration or environment error; fail fast with exit code 1."""


@dataclass(frozen=True)
class ServerConfig:
    client_host: str
    port: int
    token: str
    duckdb_path: str
    init_sql_path: Path
    listen_uri: str

    @property
    def client_uri(self) -> str:
        return f"quack:{self.client_host}:{self.port}"


def load_config(env: Mapping[str, str] | None = None) -> ServerConfig:
    """Read and validate environment variables."""
    if env is None:
        env = os.environ
    token = env.get("QUACK_TOKEN", "").strip()
    if not token:
        raise StartupError(
            "QUACK_TOKEN is not set. Copy .env.example to .env and set a secret token."
        )
    if len(token) < MIN_TOKEN_CHARS:
        raise StartupError(
            f"QUACK_TOKEN must be at least {MIN_TOKEN_CHARS} characters long "
            f"(got {len(token)})."
        )

    port_raw = env.get("QUACK_PORT", str(DEFAULT_QUACK_PORT)).strip()
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise StartupError(f"QUACK_PORT must be an integer, got {port_raw!r}.") from exc
    if not 1 <= port <= 65535:
        raise StartupError(f"QUACK_PORT is out of range: {port}.")

    client_host = env.get("QUACK_HOST", "localhost").strip() or "localhost"
    duckdb_path = env.get("DUCKDB_PATH", DEFAULT_DUCKDB_PATH).strip() or DEFAULT_DUCKDB_PATH
    init_sql_path = Path(__file__).resolve().with_name("init.sql")

    return ServerConfig(
        client_host=client_host,
        port=port,
        token=token,
        duckdb_path=duckdb_path,
        init_sql_path=init_sql_path,
        # Bind the wildcard address so containers on the compose network can
        # reach us (allow_other_hostname is required for non-local binds).
        listen_uri=f"quack:0.0.0.0:{port}",
    )


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
    )


def open_database(cfg: ServerConfig) -> duckdb.DuckDBPyConnection:
    """Open (or create) the persistent DuckDB file."""
    parent = Path(cfg.duckdb_path).parent
    try:
        if not parent.exists():
            parent.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(cfg.duckdb_path)
    except OSError as exc:
        raise StartupError(
            f"cannot create/open data directory or file under {cfg.duckdb_path}: {exc}"
        ) from exc
    except duckdb.Error as exc:
        raise StartupError(f"cannot open DuckDB database {cfg.duckdb_path}: {exc}") from exc
    logger.info("opened DuckDB database: %s", cfg.duckdb_path)
    return conn


def load_quack(conn: duckdb.DuckDBPyConnection) -> None:
    """Install and load the quack extension and its HTTP transport."""
    try:
        # INSTALL is a no-op when the matching extension version is already
        # cached locally (pre-installed at docker build time), so this also
        # works without network access at runtime. httpfs provides quack's
        # HTTP transport; loading it explicitly keeps startup deterministic
        # (and offline-safe) instead of relying on extension autoloading.
        conn.execute("INSTALL quack;")
        conn.execute("LOAD quack;")
        conn.execute("INSTALL httpfs;")
        conn.execute("LOAD httpfs;")
    except duckdb.Error as exc:
        raise StartupError(f"cannot install/load the quack extension: {exc}") from exc
    logger.info("quack extension loaded")


def init_schema(conn: duckdb.DuckDBPyConnection, cfg: ServerConfig) -> None:
    """Apply db/init.sql (idempotent table initialization)."""
    try:
        init_sql = cfg.init_sql_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise StartupError(f"cannot read {cfg.init_sql_path}: {exc}") from exc
    try:
        conn.execute(init_sql)
    except duckdb.Error as exc:
        raise StartupError(f"init.sql failed: {exc}") from exc
    tables = [row[0] for row in conn.execute("SHOW TABLES").fetchall()]
    logger.info("schema initialized; tables: %s", ", ".join(tables) or "(none)")


def start_server(conn: duckdb.DuckDBPyConnection, cfg: ServerConfig) -> None:
    """Start the quack server thread on cfg.listen_uri.

    disable_ssl => true: quack_serve defaults to HTTPS with a self-signed
    certificate for non-local listen URIs such as 0.0.0.0, while clients
    default to plain HTTP for localhost URIs (and would need certificate
    fingerprint pinning otherwise). This service is reachable only from the
    private compose network and a loopback-published port, so plain HTTP
    with token authentication is the intended mode. For internet-facing
    deployments, put a TLS-terminating reverse proxy in front instead.
    """
    try:
        conn.execute(
            "CALL quack_serve("
            "?, token => ?, allow_other_hostname => true, disable_ssl => true"
            ")",
            [cfg.listen_uri, cfg.token],
        )
    except duckdb.Error as exc:
        raise StartupError(f"quack_serve failed on {cfg.listen_uri}: {exc}") from exc
    try:
        servers = conn.execute(
            "SELECT listen_uri, listen_url FROM quack_server_list()"
        ).fetchall()
    except duckdb.Error as exc:
        # Purely informational logging; never fail a running server over it.
        servers = [(cfg.listen_uri, "(quack_server_list unavailable: %s)" % exc)]
    for listen_uri, listen_url in servers:
        logger.info("quack server listening: %s (%s)", listen_uri, listen_url)
    logger.info(
        "clients can connect with: ATTACH '%s' AS remote (TYPE quack, TOKEN '<QUACK_TOKEN>')",
        cfg.client_uri,
    )


def stop_server(conn: duckdb.DuckDBPyConnection, cfg: ServerConfig) -> None:
    """Stop the quack server and close the database (checkpoint + close)."""
    try:
        conn.execute("CALL quack_stop(?)", [cfg.listen_uri])
        logger.info("quack server stopped: %s", cfg.listen_uri)
    except duckdb.Error as exc:
        logger.warning("quack_stop failed (server may already be down): %s", exc)
    try:
        conn.close()
        logger.info("DuckDB connection closed; database checkpointed")
    except duckdb.Error as exc:
        logger.warning("closing DuckDB connection failed: %s", exc)


def main() -> int:
    setup_logging()

    # Registered before any state is opened so a SIGTERM during config load,
    # database open, or schema init still leads to a clean shutdown instead
    # of being dropped by the PID 1 default disposition.
    shutdown = threading.Event()

    def request_shutdown(signum: int, _frame: object) -> None:
        logger.info("received signal %s: shutting down", signal.Signals(signum).name)
        shutdown.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

    try:
        cfg = load_config()
    except StartupError as exc:
        logger.error("startup failed: %s", exc)
        return 1

    logger.info(
        "starting DuckDB quack server: db=%s, listen=%s, client_host=%s, init_sql=%s",
        cfg.duckdb_path,
        cfg.listen_uri,
        cfg.client_host,
        cfg.init_sql_path,
    )

    conn: duckdb.DuckDBPyConnection | None = None
    try:
        conn = open_database(cfg)
        load_quack(conn)
        init_schema(conn, cfg)
    except StartupError as exc:
        logger.error("startup failed: %s", exc)
        if conn is not None:
            try:
                conn.close()
            except duckdb.Error:
                pass
        return 1

    try:
        start_server(conn, cfg)
    except StartupError as exc:
        logger.error("startup failed: %s", exc)
        stop_server(conn, cfg)
        return 1

    # Returns immediately if a signal already arrived during startup.
    shutdown.wait()

    stop_server(conn, cfg)
    logger.info("shutdown complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
