FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 日本語（Noto CJK）フォントと Chromium 実行に必要な最小限のシステムライブラリ。
# Playwright は headless shell のみ導入してイメージサイズを抑える。
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk libatomic1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* /root/.cache /tmp/* /var/tmp/*

# DuckDB の quack 拡張（クライアント接続用）をビルド時に事前インストールする。
# quack クライアントは httpfs の HTTP 実装を使うため併せて導入する。
RUN python -c "import duckdb; con = duckdb.connect(); con.execute('INSTALL quack'); con.execute('INSTALL httpfs'); con.close()"

COPY src/ ./src/
COPY queries/ ./queries/
COPY templates/ ./templates/
COPY tests/ ./tests/

EXPOSE 8080

# テストはコマンドを上書きして実行: docker run --rm eke-dashboard/web python -m pytest tests -q
CMD ["python", "-u", "-m", "kindle_web.main"]
