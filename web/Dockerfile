# trixie の libgbm1 は mesa-libgallium / libllvm19 を引き込み約 180MB 増えるため bookworm を使う。
FROM python:3.12-slim-bookworm AS browser

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Playwright は headless shell の取得にだけ使い、実行イメージには含めない。
# 不要な ffmpeg・追加ロケール・SwiftShader もここで削ってからコピーする。
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "playwright>=1.50" \
    && playwright install --only-shell chromium \
    && rm -rf /ms-playwright/ffmpeg-* \
    && rm -f /ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux*/libvk_swiftshader.so \
    && find /ms-playwright -type d -name locales -exec sh -c 'find "$1" -type f ! -name en-US.pak ! -name ja.pak -delete' _ {} \; \
    && rm -rf /root/.cache /tmp/* /var/tmp/*

FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    CHROME_HEADLESS_SHELL=/usr/local/bin/chrome-headless-shell

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 日本語フォントと headless shell の実行に必要な共有ライブラリだけを導入する。
# `playwright install --with-deps` は Xvfb・Mesa/LLVM・追加フォントを大量に
# 入れてしまうため、ldd で必要なものを明示的に指定する。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        fontconfig \
        fonts-noto-cjk \
        libasound2 \
        libatk-bridge2.0-0 \
        libatk1.0-0 \
        libatspi2.0-0 \
        libatomic1 \
        libdbus-1-3 \
        libdrm2 \
        libgbm1 \
        libglib2.0-0 \
        libnspr4 \
        libnss3 \
        libx11-6 \
        libxcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxext6 \
        libxfixes3 \
        libxkbcommon0 \
        libxrandr2 \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/share/fonts/opentype/noto/NotoSerifCJK-*.ttc \
    && fc-cache -f

COPY --from=browser /ms-playwright /ms-playwright
RUN ln -s "$(find /ms-playwright -type f -name chrome-headless-shell | head -n 1)" /usr/local/bin/chrome-headless-shell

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
