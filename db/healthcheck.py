#!/usr/bin/env python3
"""Healthcheck for the DuckDB quack server container.

Runs inside the db container (docker-compose healthcheck) and verifies that
the quack server accepts a connection and answers a trivial query through
the quack protocol, exactly like external clients do. Exit code 0 = healthy.

Later services (piyolog-collector, sensor-ingest) rely on
`depends_on: { db: { condition: service_healthy } }`, so this probe is what
gates their startup.
"""

from __future__ import annotations

import os
import sys

import duckdb

DEFAULT_QUACK_PORT = 9494


def main() -> int:
    port = os.environ.get("QUACK_PORT", str(DEFAULT_QUACK_PORT)).strip()
    token = os.environ.get("QUACK_TOKEN", "").strip()
    # localhost URIs use plain HTTP on the client side, which matches the
    # server started with disable_ssl => true by server.py.
    uri = f"quack:localhost:{port}"

    conn = duckdb.connect()
    try:
        # httpfs provides the quack HTTP client transport.
        conn.execute("LOAD httpfs;")
        conn.execute("LOAD quack;")
        rows = conn.execute(
            "SELECT * FROM quack_query(?, 'SELECT 1', token => ?)",
            [uri, token],
        ).fetchall()
        if rows == [(1,)]:
            return 0
        print(f"healthcheck failed: unexpected response {rows!r}", file=sys.stderr)
        return 1
    except Exception as exc:  # any failure means unhealthy
        print(f"healthcheck failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
