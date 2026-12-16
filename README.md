# home-lab-eke-dashboard

自宅の育児記録（ピヨログ）と室内環境（BLE 温湿度計）を DuckDB に集約し、Kindle Paperwhite 向けの e-ink ダッシュボード画像を生成・配信するホームラボプロジェクトです。

## 最終的にやりたいこと

1. **ピヨログ API のデータ収集 (`collectors/piyolog`)**
   - 授乳・ミルク・睡眠・おむつなどの育児ログを定期取得し、DuckDB へ保存する。
2. **温湿度データの受信 (`collectors/sensor-ingest`)**
   - ESP32-S3 で BLE 温湿度計のデータを拾い、LAN 経由で HTTP 送信されたデータを受け口サーバで受信して DuckDB へ保存する。
3. **データ基盤 (`db`)**
   - DuckDB をクライアント・サーバモード（`quack` 拡張 / `duckdb -serve`）で稼働させ、複数プロセスからの同時書き込み・集計クエリを受け付ける。
4. **Kindle Paperwhite 用ダッシュボード配信 (`web`)**
   - DuckDB から最新データ・推移を集計し、e-ink 向けの白黒 HTML をレンダリングして画像化（PNG / グレースケール等）、Kindle Paperwhite へ HTTP 配信する。

## システム構成イメージ

```mermaid
flowchart LR
    Piyolog[ピヨログ API] --> CP[collectors/piyolog]
    BLE[BLE 温湿度計] -- BLE --> ESP[ESP32-S3]
    ESP -- "HTTP (LAN)" --> CS[collectors/sensor-ingest]

    CP -- "ATTACH 'quack:...'" --> DB[(DuckDB Server\nquack / duckdb -serve)]
    CS -- "ATTACH 'quack:...'" --> DB

    DB -- "SQL 集計" --> Web[web\nHTML → 画像生成 & 配信]
    Web -- "HTTP (e-ink 画像)" --> Kindle[Kindle Paperwhite]
```

## ディレクトリ構成

```text
home-lab-eke-dashboard/
├── db/                         # DuckDB サーバ (quack) 関連
│   ├── init.sql                # 起動時初期化SQL（テーブル・VIEW定義など）
│   └── migrations/             # スキーマ変更用 SQL
├── collectors/                 # データ収集・受信プロセス群
│   ├── piyolog/                # ピヨログ API 収集バッチ
│   └── sensor-ingest/          # ESP32-S3 からの温湿度データ HTTP 受け口
├── web/                        # Kindle Paperwhite 用配信 Web サーバ
│   ├── templates/              # e-ink 向け HTML/CSS テンプレート
│   └── queries/                # ダッシュボード表示用の集計 SQL
├── data/                       # 永続データ置き場 (.gitignore 対象)
├── infra/                      # Proxmox LXC 向けメモ・補助設定など
├── docker-compose.yml          # 全サービス一括起動用
├── .env.example                # 環境変数テンプレート
└── README.md
```

## デプロイ

手元 (Mac) で `linux/amd64` イメージをビルドし、`docker save | gzip | ssh 'gunzip | docker load'`
の SSH パイプで転送して、LXC 上ではビルドせずに `docker compose up` だけ行う。

```sh
./deploy.sh
```

- デプロイ先: `root@lxc-data-service.tailfa0d5.ts.net` の `/srv/eke-dashboard`（`DEPLOY_HOST` / `DEPLOY_DIR` で上書き可）
- SSH 鍵: `~/.ssh/github`（`SSH_KEY` で上書き可）
- タグ: `git rev-parse --short HEAD`（未コミット変更があれば `-dirty` 付き）
- 転送するもの: イメージ 3 つ、`docker-compose.yml`、`compose.prod.yml`、`.env`（`SYNC_ENV=0` で `.env` は転送しない）
- `data/` は同期しない。既存データを移す場合のみ、コンテナ停止中に一度だけ手動でコピーする:
  `rsync -a -e "ssh -i ~/.ssh/github" ./data/ root@lxc-data-service.tailfa0d5.ts.net:/srv/eke-dashboard/data/`

## デプロイ方針

- **稼働環境**: Proxmox LXC + Docker Compose
  - LXC 設定の Features で `nesting=1`（Unprivileged LXC の場合は `keyctl=1` も）を有効にして運用する。
- **Compose サービス構成（予定）**:
  - `db`: DuckDB (`quack` サーバ) — `./data` を永続化マウント
  - `sensor-ingest`: ESP32-S3 からの HTTP 受け口
  - `piyolog-collector`: ピヨログ API 定期収集
  - `kindle-web`: HTML → 画像生成 & Kindle 向け配信サーバ

## 開発ロードマップ

- [ ] **Phase 1: データ基盤 (`db`)**
  - DuckDB サーバ（`quack`）の起動構成とスキーマ定義（ピヨログ・温湿度テーブル）
- [ ] **Phase 2: データ収集・受信 (`collectors`)**
  - ピヨログ API コレクターの実装・定期実行
  - ESP32-S3 からの温湿度データ受信エンドポイント（受け口）の実装
- [ ] **Phase 3: ダッシュボード配信 (`web`)**
  - e-ink（Kindle Paperwhite 解像度・グレースケール）向け HTML テンプレート作成
  - HTML → 画像生成パイプラインと配信エンドポイントの実装
- [ ] **Phase 4: 運用・自動起動 (`infra` / `docker-compose.yml`)**
  - Proxmox LXC 上での Docker Compose 運用・ログ・バックアップ整備

## Kindle 側デプロイ

脱獄済み Kindle Paperwhite を USB 接続（USB ドライブモード）して、手元の Mac から:

```sh
./kindle/deploy.sh
```

- 開始: Kindle のライブラリに出る「Eke Dashboard」をタップ
- 停止: 電源ボタンを押す（または scriptlet を再タップ）
- ログ: `/mnt/us/eke-dashboard/dashboard.log`（USB マウント時は `/Volumes/Kindle/eke-dashboard/dashboard.log`）

注意:

- サーバ IP `192.168.0.244` は DHCP なので、ルータで DHCP 固定割り当てを推奨。変わったら `DASHBOARD_URL="http://<新IP>:8080/dashboard.png" ./kindle/deploy.sh` で再デプロイ
- 端末が固まったら電源ボタンを約 40 秒長押しで再起動
