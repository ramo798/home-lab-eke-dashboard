FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Pillow 直接描画で使う日本語フォント（Noto Sans CJK）と TLS 証明書のみ導入する。
# 使わない NotoSerifCJK は削除してイメージサイズを抑える。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/share/fonts/opentype/noto/NotoSerifCJK-*.ttc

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
