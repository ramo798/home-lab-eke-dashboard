# 設計書 03: Kindle Paperwhite 向けダッシュボード配信 (`web` / `kindle-web`)

## 1. 目的とスコープ
- 育児記録（ピヨログ）の実データを DuckDB (`quack`) から取得・集計し、Kindle Paperwhite 第3世代（PW3, 1072×1448 px）向けの **8-bit グレースケール PNG** を生成・配信する `web` サービス（Compose サービス名 `kindle-web`）を構築する。
- 脱獄済み Kindle から cron で `GET /dashboard.png` を取得し、`fbink` / `eips` でそのまま画面に描画する運用を想定する。
- 対象ディレクトリ・ファイル：
  - `web/Dockerfile`
  - `web/requirements.txt`
  - `web/src/kindle_web/__init__.py`
  - `web/src/kindle_web/config.py`
  - `web/src/kindle_web/storage.py`
  - `web/src/kindle_web/dashboard.py`
  - `web/src/kindle_web/renderer.py`
  - `web/src/kindle_web/service.py`
  - `web/src/kindle_web/app.py`
  - `web/src/kindle_web/main.py`
  - `web/queries/recent_events.sql`
  - `web/queries/latest_sensor.sql`
  - `web/templates/dashboard.html`
  - `web/tests/`（pytest）
  - `web/scripts/generate_sample.py`（モックデータからサンプル PNG 生成）
  - `infra/kindle/fetch-dashboard.sh`, `infra/kindle/crontab.example`
  - `docker-compose.yml`, `compose.prod.yml`, `deploy.sh`, `.env.example`
- 初期バージョンでは温湿度センサー収集 (`collectors/sensor-ingest`) は未実装のため、`sensor_readings` に実データがあれば表示し、無ければ仮の数値（`23.5℃ / 50% (仮)`）へフォールバックする。

---

## 2. アーキテクチャ & 技術仕様

### 2.1 対象端末・画像仕様
- **対象端末**: Kindle Paperwhite 第3世代（2015–2016年 / PW3）
- **解像度**: デフォルト `1072 × 1448` px（縦向き）。環境変数 `KINDLE_WIDTH` / `KINDLE_HEIGHT` で変更可能。
- **画像形式**: 8-bit グレースケール PNG（Pillow の `L` モード、PNG IHDR の bit depth = 8 / color type = 0 = グレースケール）。
  - `eips -g` や `fbink` でそのまま表示できる標準的なグレースケール PNG。
  - 白背景・黒文字・高コントラストの e-ink 向けデザイン（アンチエイリアスで中間階調は使うが、背景は白・文字/枠は黒基調）。

### 2.2 配信方式とエンドポイント
脱獄済み Kindle から LAN 経由で HTTP 取得する。認証は持たない read-only の画像配信とし、LAN 内のみに公開する。

| メソッド / パス | 用途 | レスポンス |
| :--- | :--- | :--- |
| `GET /dashboard.png` | 最新ダッシュボード PNG | `200`, `Content-Type: image/png`, `Cache-Control: no-store`（`Pragma: no-cache`, `Expires: 0` も付与）。クエリ `?refresh=1`（`true`/`yes`/`on` も可）でサーバキャッシュを無視して再生成 |
| `GET /` / `GET /preview` | ブラウザ確認用 HTML プレビュー | `200`, `Content-Type: text/html`, 同じ `DashboardData` を Jinja2 で描画（PNG と同じレイアウト） |
| `GET /health` | ヘルスチェック | `200`, `{"status": "ok"}`（DB 停止時もプロセス生存確認として 200 を返す） |

- エラー時：
  - DB 接続・クエリエラーはクラッシュさせず、HTML/PNG 内に「データ取得エラー」状態（scrub 済みメッセージ）を描画して `200` を返す。
  - テンプレート/Chromium レンダリング自体の失敗は `503` を返す（レスポンス本文・ログにトークン等のシークレットを含めない）。

### 2.3 レンダリングパイプライン
```
DuckDB (quack) ── SQL ──▶ DashboardData ── Jinja2 ──▶ e-ink HTML
                                                       │
                                               Chromium headless shell (CLI)
                                                       │  screenshot PNG (RGB)
                                                       ▼
                                               Pillow convert("L")
                                                       │
                                                       ▼
                                        8-bit グレースケール PNG (1072×1448)
```
- レイアウト重視のため HTML/CSS で設計し、Chromium headless shell の CLI（`--screenshot`）で viewport を `KINDLE_WIDTH × KINDLE_HEIGHT`（`--force-device-scale-factor=1`）に固定してスクリーンショットを取得する。
- コンテナには日本語フォント `fonts-noto-cjk` を導入し、テンプレートの font-family は `"Noto Sans CJK JP", "Noto Sans JP", ...` を指定する。
- スクリーンショットは Pillow で `L` モードへ変換し、サイズが目標と異なる場合のみ LANCZOS でリサイズして PNG（`optimize=True`）で保存する。

### 2.4 リソース制約への配慮（Proxmox LXC: 2 vCPU / 2GB RAM / 16GB ディスク）
- インメモリ TTL キャッシュ（デフォルト `RENDER_CACHE_SECONDS=60`）と `threading.Lock` による排他制御を設ける。
  - キャッシュヒット時は DB 取得・レンダリングを行わない。
  - 同時アクセス・短時間連打時はロック待機し、ロック取得後にキャッシュを再確認（double-checked locking）することで Chromium の多重起動・多重レンダリングを防ぐ。
- Chromium headless shell はレンダリングごとに subprocess で起動し、`--no-sandbox`, `--disable-dev-shm-usage`, `--disable-gpu` 等の最小限オプションで実行する。`--screenshot` の出力を一時ディレクトリ経由で受け取り、終了後に確実に削除する。
- Dockerfile では Playwright を browser ステージでの headless shell 取得にだけ使い、実行イメージには含めない。実行ステージでは `ldd` で必要な共有ライブラリだけを apt で導入し、`NotoSerifCJK`・ffmpeg・追加ロケール・SwiftShader などを削ってイメージサイズを抑える。手元 Mac (arm64) で `linux/amd64` 向けにビルドし、SSH パイプ転送する前提。

### 2.5 DuckDB (`quack`) 接続と SQL リテラル
- `collectors/piyolog/src/piyolog_collector/storage.py` の接続実装を踏襲する：
  ```sql
  INSTALL quack;
  LOAD quack;
  ATTACH 'quack:<QUACK_HOST>:<QUACK_PORT>' AS remote
      (TYPE quack, TOKEN '<QUACK_TOKEN>', DISABLE_SSL true);
  ```
  - 起動時は `LOAD quack` を試し、失敗したら `INSTALL quack` → `LOAD quack`。イメージビルド時に `quack` / `httpfs` 拡張を事前インストールしてオフライン起動を高速化する。
  - `QUACK_DISABLE_SSL=true` のとき `DISABLE_SSL true` オプションを付与する。
- **重要**: `quack`（duckdb 2.0）のリモートカタログ経由ではクライアント側のパラメータバインドが転送されない。そのためクエリ内の値は、シングルクォートを `''` に二重化する `_sql_literal()` で生成した SQL リテラルとして埋め込む。テーブル名は `^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$` で検証してから埋め込む。
- 書き込みは行わず、`remote.piyolog_events` / `remote.sensor_readings` の読み取り専用。
- テスト用に任意の DuckDB 接続（インメモリ等）を `load_dashboard_data(..., conn=...)` へ注入でき、`quack` サーバなしで `pytest` が完結する。

---

## 3. コンポーネント設計

### 3.1 環境変数 (`config.py`)
| 変数名 | 必須 | デフォルト | 説明 |
| :--- | :---: | :--- | :--- |
| `QUACK_HOST` | 任意 | `db` | DuckDB `quack` サーバホスト名 |
| `QUACK_PORT` | 任意 | `9494` | DuckDB `quack` サーバポート |
| `QUACK_TOKEN` | 必須 | - | `quack` 認証トークン（ログ・HTML・例外に出力しない） |
| `QUACK_DISABLE_SSL` | 任意 | 未指定（クライアント既定） | `true` で `DISABLE_SSL true` を付与（Compose では `true`） |
| `KINDLE_WIDTH` | 任意 | `1072` | 出力画像幅（px, 320 以上） |
| `KINDLE_HEIGHT` | 任意 | `1448` | 出力画像高さ（px, 320 以上） |
| `DISPLAY_TZ` | 任意 | `Asia/Tokyo` | 表示・日付集計のタイムゾーン（IANA 名） |
| `RENDER_CACHE_SECONDS` | 任意 | `60` | PNG キャッシュ TTL 秒（0 でキャッシュ無効、ロックは常に有効） |
| `WEB_PORT` | 任意 | `8080` | ホスト側公開ポート（Compose の ports で使用） |
| `WEB_LISTEN_PORT` | 任意 | `8080` | コンテナ内 uvicorn 待受ポート |
| `PIYOLOG_TABLE` | 任意 | `remote.piyolog_events` | 参照テーブル（主にテスト・上級者向け） |
| `SENSOR_TABLE` | 任意 | `remote.sensor_readings` | 参照テーブル（主にテスト・上級者向け） |
| `LOG_LEVEL` | 任意 | `INFO` | ログレベル |

- `WebConfig.from_env(env)` は環境変数マッピングを差し替え可能（テスト用）。不正値は `ConfigError`（トークン値はメッセージに含めない）を送出する。
- `WebConfig.scrub(text)` は任意の文字列から `QUACK_TOKEN` を `***` に置換する。例外メッセージ・ログ・エラー画面へ出す前に必ず通す最終防護線とする。

### 3.2 クエリ・集計 (`web/queries/`, `storage.py`, `dashboard.py`)
- クエリは `web/queries/*.sql` に分離し、`{table}` / `{since}` / `{until}` を検証・エスケープ済みリテラルで置換して実行する。
  - `recent_events.sql`: `piyolog_events` から `recorded_at` が直近 24 時間（`now-24h` 〜 `now`, UTC で比較）のイベントを時刻昇順で取得（`event_id`, `recorded_at`, `event_type`, `numeric_value`, `unit`, `memo`, `raw_json`）。
  - `latest_sensor.sql`: `sensor_readings` の最新 1 件（`recorded_at DESC LIMIT 1`）を取得。
- `load_dashboard_data(config, conn=..., now=...)`：
  1. 接続エラー・イベント取得エラーは捕捉して scrub 済み `error_message` に変換（例外を外へ出さない）。
  2. センサー取得エラー（テーブル未作成・空など）は正常系として扱い、`sensor_reading=None` で仮値へフォールバック（エラー画面にはしない）。
  3. 毎回接続を開いた場合は `finally` で必ずクローズする。
  4. `DashboardRepository` はリクエストごとに `load_dashboard_data` を呼ぶ（`now_fn` / `connect_fn` を注入可能）。
- 集計・タイムライン構築 (`dashboard.py`)：
  - **タイムライン**: 直近 24 時間のイベントを `DISPLAY_TZ`（JST）の `HH:MM` で表示し、新しい順に並べる。
    - `Sleep`〜`WakeUp` は 1 行の睡眠ブロックへ統合し、開始〜終了時刻と睡眠時間（`1時間30分` 等）を表示。
    - 対応する `WakeUp` がない `Sleep` は、現在時刻まで「就寝中」として睡眠時間を算出。
    - 対応する `Sleep` がない `WakeUp` はそのまま「起床」行として表示。
    - 種別ラベル（`Formula`→ミルク, `BreastFeeding`→母乳, `Pee`→おしっこ, `Poop`→うんち, `Weight`→体重 等）と数値+単位を表示。`Poop` の `raw_json.details`（量・硬さ・色）は日本語へ読み替えて表示し、`memo` やその他詳細も表示。
    - **未知の `event_type`** はラベル変換せずそのままバッジに表示し、`raw_json` の既知キー以外のトップレベル項目や `memo` も落とさず表示する。
  - **サマリ**:
    - 最終授乳/ミルク（`Formula` / `BreastFeeding` の最新）からの経過時間（`1時間30分前` 等）と最終記録の時刻・種別・量。
    - 今日（JST の当日）の `Formula` 合計 ml と回数。
    - 今日（JST の当日）のおむつ回数（`Pee` + `Poop`）と内訳（おしっこ / うんち）。
  - **温湿度センサー枠**:
    - `sensor_readings` に温度/湿度の値があれば実データ（温度小数1桁、湿度整数、`device_id` と計測時刻）を表示。
    - 無ければ `23.5℃ / 50%` と `(仮)` バッジ、`センサー未接続 (仮)` を表示。
  - **空・エラー状態**: 0 件時は「直近24時間の記録はありません」、エラー時は「データ取得エラー」と scrub 済みメッセージを表示。どちらも例外にせず PNG を生成できる。
  - イベント数が 20 件を超える場合はテンプレートへ `dense=True` を渡し、行高・文字サイズを詰めて 24 時間分を画面内に収める。

### 3.3 e-ink HTML/CSS テンプレート (`web/templates/dashboard.html`)
- 固定キャンバス `KINDLE_WIDTH × KINDLE_HEIGHT`（CSS px）、`overflow: hidden`、白背景 `#fff`・黒 `#000`・補助グレーのみ。
- 構成（上から）：
  1. ヘッダー：日付・曜日（大きく表示）、最終更新時刻・`DISPLAY_TZ`。
  2. 2×2 サマリカード：最終授乳・ミルクからの経過時間 / 今日のミルク / 今日のおむつ / 室内温湿度（仮バッジ付き）。
  3. タイムライン見出し（件数・新しい順）。
  4. タイムライン：時刻（睡眠は開始＋`→ 終了`）、種別バッジ、数値/単位、メモ・詳細。授乳は黒地白文字、睡眠は太枠グレー、おむつは点線枠、その他/未知は破線枠で視認性を確保。
- Jinja2 は `autoescape=True` で描画し、メモや未知イベントの詳細に HTML が含まれてもエスケープされる。

### 3.4 レンダリング & グレースケール変換 (`renderer.py`)
- `DashboardRenderer(width, height, templates_dir=..., screenshot_fn=...)`：
  - `render_html(data)`: Jinja2 で HTML 文字列を生成。
  - `render_png(data)`: HTML → スクリーンショット → `to_grayscale_png()` で 8-bit グレースケール PNG バイト列を返す。
- `screenshot_html(html, width, height)`：
  - `find_headless_shell()` で `CHROME_HEADLESS_SHELL` 環境変数、`PATH`、`/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell` の順に実行ファイルを解決する。
  - `HEADLESS_SHELL_ARGS`: `--no-sandbox`, `--disable-dev-shm-usage`, `--disable-gpu`, `--disable-extensions`, `--disable-background-networking`, `--disable-default-apps`, `--disable-sync`, `--disable-translate`, `--metrics-recording-only`, `--mute-audio`, `--no-first-run`, `--hide-scrollbars`, `--force-device-scale-factor=1`。
  - HTML を一時ファイルへ書いて `chrome-headless-shell --window-size=W,H --virtual-time-budget=5000 --screenshot=... file://...` を実行し、PNG を読み取る。
  - タイムアウト・異常終了・出力なしは `RendererError` へ変換し、一時ディレクトリは `TemporaryDirectory` で必ず削除する。
- `to_grayscale_png(png_bytes, width, height)`：
  - Pillow で開いて `convert("L")`、サイズ不一致時のみ LANCZOS でリサイズし、PNG で保存。

### 3.5 キャッシュと排他ロック (`service.py`)
- `DashboardService(config, repository, renderer, clock=time.monotonic)`：
  - `get_png(force_refresh=False)`：
    1. キャッシュ有効（`RENDER_CACHE_SECONDS > 0` かつ経過時間 < TTL）ならロックなしでキャッシュ返却。
    2. それ以外は `threading.Lock` を取得し、ロック内で再度キャッシュ確認（同時アクセス時に先頭スレッドの結果を共有）。
    3. キャッシュミス時のみ `repository.fetch()` → `renderer.render_png(data)`。成功時にキャッシュ更新（失敗時は旧キャッシュを保持したまま例外）。
    4. `force_refresh=True`（`?refresh=1`）はキャッシュ確認をスキップして再生成するが、ロックは必ず通るため同時に来ても直列化される。
  - `get_preview_html()`：`repository.fetch()` → `renderer.render_html(data)`（PNG キャッシュとは独立）。

### 3.6 HTTP サーバ (`app.py`, `main.py`)
- `create_app(config=None, repository=..., renderer=..., service=...)` で FastAPI アプリを構築（テスト時は依存を注入可能）。`main.py` は環境変数から設定を読み、`0.0.0.0:${WEB_LISTEN_PORT:-8080}` で uvicorn を起動する。
- `/dashboard.png`：`refresh` クエリを真偽値として解釈し、`service.get_png(force_refresh=...)` の結果を `image/png`・`Cache-Control: no-store` で返す。生成失敗は `503` JSON（汎用メッセージのみ）を返し、ログには scrub 済み詳細のみ出力する。
- `/` `/preview`：`service.get_preview_html()` を HTML で返す（`Cache-Control: no-store`）。失敗時は `503` の汎用エラー HTML。
- `/health`：`{"status": "ok"}`。
- シークレット保護：`config.scrub()` を経由しない生の例外文字列・トークンをログ/レスポンス/HTML に出さない。`DashboardData.error_message` も scrub 後に確定する。

---

## 4. Docker / Compose / デプロイ構成

### 4.1 `web/Dockerfile`
- マルチステージビルド:
  - `browser` ステージ: `python:3.12-slim-bookworm` に Playwright を一時インストールし、`playwright install --only-shell chromium` で headless shell を取得。ffmpeg、en-US/ja 以外のロケール、SwiftShader を削除してから `COPY --from=browser /ms-playwright /ms-playwright` で実行ステージへコピーする（Playwright の Node ドライバは実行イメージに含めない）。
  - 実行ステージ: `python:3.12-slim-bookworm`（trixie の `libgbm1` は Mesa/LLVM を引き込むため bookworm 固定）。環境変数は `PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONPATH=/app/src`, `CHROME_HEADLESS_SHELL=/usr/local/bin/chrome-headless-shell`。
- `requirements.txt` を `pip install --no-cache-dir`（`duckdb==2.0.1` で `db` サーバと ABI を固定）。
- apt では `fonts-noto-cjk` と headless shell が必要とする共有ライブラリ（`ldd` で確認したもの）だけを `--no-install-recommends` で導入し、apt リストを削除。使わない `NotoSerifCJK-*.ttc` は削除して `fc-cache -f` を実行する。
- ビルド時に `duckdb` の `quack` / `httpfs` 拡張を事前 `INSTALL`。
- `src/`, `queries/`, `templates/`, `tests/` をコピーし `EXPOSE 8080`、`CMD ["python", "-u", "-m", "kindle_web.main"]`。
- `.dockerignore` で `.venv/`, `samples/`, `__pycache__`, `.pytest_cache` 等を除外。

### 4.2 `docker-compose.yml`
- `kindle-web` サービスを追加：
  - `build: ./web`, `restart: unless-stopped`, `env_file: .env`
  - `depends_on: { db: { condition: service_healthy } }`
  - `environment`: `QUACK_DISABLE_SSL: "true"`, `KINDLE_WIDTH`, `KINDLE_HEIGHT`, `DISPLAY_TZ`, `RENDER_CACHE_SECONDS`（`.env` の値を使用、デフォルト 1072/1448/Asia/Tokyo/60）
  - `ports: ["${WEB_PORT:-8080}:8080"]`（LAN 内の Kindle から取得可能）
  - `healthcheck`: `python -c "urllib.request.urlopen('http://127.0.0.1:8080/health')"`
  - `networks: [home-lab-net]`（`db` へは `quack:db:9494`）

### 4.3 `compose.prod.yml` / `deploy.sh`
- `compose.prod.yml` に `kindle-web: { image: eke-dashboard/web:${DEPLOY_TAG:-latest}, pull_policy: never }` を追加。
- `deploy.sh` は `eke-dashboard/db`, `eke-dashboard/piyolog` に加えて `eke-dashboard/web` を `linux/amd64` でビルドし、3 イメージを `docker save | gzip | ssh 'gunzip | docker load'` で転送して `compose up -d --no-build` する。
- ビルドは手元 Mac で行い、LXC 上ではビルドしない（AGENTS.md の方針どおり）。

### 4.4 `.env.example`
- `KINDLE_WIDTH=1072`, `KINDLE_HEIGHT=1448`（PW3 縦向き）、`DISPLAY_TZ=Asia/Tokyo`, `RENDER_CACHE_SECONDS=60` を追加・更新。

---

## 5. Kindle 側設定例
サンプルを `infra/kindle/` に配置する。

### 5.1 取得・描画スクリプト (`infra/kindle/fetch-dashboard.sh`)
```sh
DASHBOARD_URL="${DASHBOARD_URL:-http://lxc-data-service.tailfa0d5.ts.net:8080/dashboard.png}"
OUT="${DASHBOARD_OUT:-/mnt/us/dashboard/dashboard.png}"
TMP="${OUT}.tmp"
mkdir -p "$(dirname "$OUT")"
if curl -fsS --connect-timeout 5 --max-time 25 "${DASHBOARD_URL}?refresh=1" -o "$TMP"; then
  mv "$TMP" "$OUT"
  if command -v fbink >/dev/null 2>&1; then
    fbink -c -f -W GC16 -D ORDERED -i "$OUT"
  else
    eips -g "$OUT"
  fi
else
  rm -f "$TMP"; exit 1
fi
```
- `/mnt/us/dashboard/fetch-dashboard.sh` として実行権限付きで配置し、`DASHBOARD_URL` を自宅 LAN の URL に合わせる。
- `fbink` は GC16 waveform + ordered dithering、未導入環境では標準 `eips -g` にフォールバックする。
- 動作確認：`curl -fsS "http://<host>:8080/dashboard.png?refresh=1" -o /tmp/dashboard.png`

### 5.2 cron 設定例 (`infra/kindle/crontab.example`)
```cron
SHELL=/bin/sh
PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/mnt/us/bin

*/5 * * * * /mnt/us/dashboard/fetch-dashboard.sh >> /mnt/us/dashboard/fetch.log 2>&1
```
- Kindle 側で `mntroot rw` して `/etc/crontab` を編集、`crond` を起動する（環境に応じて `mntroot ro` で戻す）。ovz 等の Kindle 固有事情は端末の脱獄環境に合わせる。

---

## 6. テスト方針 (`web/tests/`)
`pytest` は `quack` サーバ・実機なしで完結する（インメモリ DuckDB 注入、HTTP は FastAPI `TestClient`、PNG は実 Playwright を 1 件含む）。
- `test_config.py`: デフォルト値（1072×1448 / Asia/Tokyo / キャッシュ 60 秒）、環境変数上書き、必須・不正値の `ConfigError`、トークン非漏洩、`scrub()`。
- `test_storage.py`: SQL 文字列リテラルエスケープ、テーブル名検証。
- `test_data.py`: 24 時間窓フィルタ、JST の日付境界、最終授乳経過・今日のミルク合計・おむつ回数、睡眠 `Sleep`〜`WakeUp` 統合・就寝中・孤立 `WakeUp`、`Poop` details の日本語化、未知 `event_type` の表示、0 件状態、センサー実データ表示と仮値フォールバック、DB 接続/クエリエラー時のエラー状態とトークン scrub（ログ含む）。
- `test_renderer.py`: テンプレートの日本語ラベル・HTML エスケープ・エラー/空状態、RGB→8-bit グレースケール PNG 変換（IHDR bit depth 8 / color type 0, リサイズ）、Chromium headless shell 実レンダリングでの `1072×1448` / `L` モード / 非単色の確認。
- `test_service.py`: TTL キャッシュヒット・期限切れ、`force_refresh`、キャッシュ 0 秒無効化、6 スレッド同時アクセス時のレンダリング 1 回への直列化、プレビュー。
- `test_app.py`: `/health`、`/` `/preview`、`/dashboard.png`（`image/png`、`Cache-Control: no-store`、1072×1448 グレースケール、`?refresh=1` で再生成）、解像度変更、DB エラー時の親切な表示とトークン非漏洩、レンダリング失敗時の 503 とトークン非漏洩。

---

## 7. 受け入れ基準 (Done の定義)
1. `cd web && pytest tests -q` が全通過すること（DB 集計・タイムライン・センサー仮値・HTML・PNG・キャッシュ/排他・HTTP・トークン非漏洩を含む）。
2. モックデータから生成したサンプル PNG が `1072×1448` px、`L` モード（8-bit グレースケール、PNG color type 0 / bit depth 8）で、日本語が文字化けせず主要要素（ヘッダー、サマリ、温湿度枠、タイムライン）が描画されていること。
3. `docker build ./web`（および `linux/amd64` ビルドを想定した `deploy.sh`）が成功すること。
4. `docker compose` で `kindle-web` が `db` healthy 後に起動し、`GET /health`・`GET /preview`・`GET /dashboard.png` が動作すること（本番デプロイ実行は別途）。
5. Kindle 側の `curl` + `fbink`/`eips` サンプルと cron 例が `infra/kindle/` と本設計書に記載されていること。

## 8. 将来拡張
- `collectors/sensor-ingest` 実装後は、`sensor_readings` に保存された最新値が自動的に温湿度枠へ表示される（仮バッジが消える）。追加の Web 側変更は不要。
- 必要に応じて認証（トークン付き URL）、履歴グラフ、複数端末向け解像度プリセットを追加する。
