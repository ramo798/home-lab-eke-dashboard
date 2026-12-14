# DuckDB server image running the official `quack` client-server extension,
# kept alive by a thin Python wrapper (db/server.py).

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Python dependencies (pinned in requirements.txt so the pre-built quack
# extension always matches the DuckDB extension ABI).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-install the quack extension at build time so container startup works
# without network access and is fast (INSTALL is a no-op when cached).
# httpfs provides quack's HTTP transport and is autoinstalled at runtime
# otherwise, so cache it as well for offline startup tolerance.
RUN python -c "import duckdb; duckdb.sql('INSTALL quack; INSTALL httpfs;')"

COPY init.sql healthcheck.py server.py ./

RUN mkdir -p /data

EXPOSE 9494

CMD ["python", "-u", "server.py"]
