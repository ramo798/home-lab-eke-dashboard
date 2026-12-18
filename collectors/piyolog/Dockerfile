FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# DuckDB の quack 拡張（クライアント・サーバ接続用）をビルド時に事前インストールし、
# 実行時（オフライン含む）に LOAD できるようにしておく。
# quack クライアントは httpfs の HTTP 実装を使うため、併せて事前インストールする。
RUN python -c "import duckdb; con = duckdb.connect(); con.execute('INSTALL quack'); con.execute('INSTALL httpfs'); con.close()"

COPY pytest.ini ./
COPY src/ ./src/
COPY tests/ ./tests/

# テストはネイティブアーキテクチャでビルドし --rm --init + timeout 付きで実行:
#   make test-piyolog
#   docker run --rm --init eke-dashboard/piyolog:local-test timeout -k 5 120 python -m pytest tests -q
CMD ["python", "-u", "-m", "piyolog_collector.main"]
