FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 日本語フォント（Noto Sans JP Regular / Bold の SubsetOTF のみ、計 ~9MB）を取得する。
# 日中韓フルパックの fonts-noto-cjk (~180MB) を入れずにイメージサイズを抑える。
RUN python -c "\
import pathlib, urllib.request; \
dst = pathlib.Path('/usr/share/fonts/opentype/noto'); \
dst.mkdir(parents=True, exist_ok=True); \
base = 'https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/SubsetOTF/JP'; \
[urllib.request.urlretrieve(f'{base}/{n}', dst / n) for n in ('NotoSansJP-Regular.otf', 'NotoSansJP-Bold.otf')]"

# DuckDB の quack 拡張（クライアント接続用）をビルド時に事前インストールする。
# quack クライアントは httpfs の HTTP 実装を使うため併せて導入する。
RUN python -c "import duckdb; con = duckdb.connect(); con.execute('INSTALL quack'); con.execute('INSTALL httpfs'); con.close()"

COPY pytest.ini ./
COPY src/ ./src/
COPY queries/ ./queries/
COPY templates/ ./templates/
COPY tests/ ./tests/

EXPOSE 8080

# テストはネイティブアーキテクチャでビルドし --rm --init + timeout 付きで実行:
#   make test-web
#   docker run --rm --init eke-dashboard/web:local-test timeout -k 5 120 python -m pytest tests -q
CMD ["python", "-u", "-m", "kindle_web.main"]
