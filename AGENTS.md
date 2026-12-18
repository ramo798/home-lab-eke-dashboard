# AGENTS.md

## デプロイ

デプロイ先は Proxmox LXC の `root@lxc-data-service.tailfa0d5.ts.net`（amd64 / 2 vCPU / 2GB RAM / Docker + Compose、buildx なし）。
非力なので **サーバ上ではビルドしない**。手元 (Mac, arm64) で `linux/amd64` イメージをビルドし、
SSH パイプで転送して `docker load` → `docker compose up` する。

```sh
./deploy.sh
```

### 仕組み

1. `docker buildx build --platform linux/amd64 --load` で `eke-dashboard/db:<TAG>`、`eke-dashboard/piyolog:<TAG>`、`eke-dashboard/web:<TAG>` をビルド
2. `/srv/eke-dashboard` に `docker-compose.yml` / `compose.prod.yml` / `.env` を配置（`mkdir -p data/piyolog-raw`）
3. `docker save <3 images> | gzip | ssh ... 'gunzip | docker load'` で転送
4. `DEPLOY_TAG=<TAG> docker compose -f docker-compose.yml -f compose.prod.yml up -d --no-build --remove-orphans`
5. 旧 `eke-dashboard/*` イメージを削除（16GB ディスク対策）

### 関連ファイル

- `deploy.sh`: 上記を一括実行するスクリプト
- `compose.prod.yml`: `image: eke-dashboard/<svc>:${DEPLOY_TAG:-latest}` と `pull_policy: never` を指定する本番用 override。サーバではビルドも pull もさせない
- `.env`: アプリ設定兼シークレット。`deploy.sh` がリモートへ同期する（`SYNC_ENV=0` で抑止）

### 上書き用の環境変数

| 変数 | デフォルト |
|---|---|
| `DEPLOY_HOST` | `root@lxc-data-service.tailfa0d5.ts.net` |
| `SSH_KEY` | `~/.ssh/github` |
| `DEPLOY_DIR` | `/srv/eke-dashboard` |
| `PLATFORM` | `linux/amd64` |
| `TAG` | `git rev-parse --short HEAD`（未コミット変更があれば `-dirty` 付き） |
| `SYNC_ENV` | `1`（`0` でリモート `.env` を保持） |

### 注意点

- `data/` は自動同期しない（上書き事故防止）。既存データを移すのはコンテナ停止中に一度だけ手動で:
  `rsync -a -e "ssh -i ~/.ssh/github" ./data/ root@lxc-data-service.tailfa0d5.ts.net:/srv/eke-dashboard/data/`
- `db` の公開ポートは `127.0.0.1:9494` のみ。手元から接続する場合は SSH トンネルを使う:
  `ssh -N -L 9494:127.0.0.1:9494 -i ~/.ssh/github root@lxc-data-service.tailfa0d5.ts.net`
- ポーリング間隔は `.env` の `PIYOLOG_POLL_INTERVAL_SECONDS`（現在 `90` = 90 秒）。変更後は `./deploy.sh` で反映
- 定期確認:
  - `ssh -i ~/.ssh/github root@lxc-data-service.tailfa0d5.ts.net 'cd /srv/eke-dashboard && DEPLOY_TAG=<TAG> docker compose -f docker-compose.yml -f compose.prod.yml ps'`
  - `ssh -i ~/.ssh/github root@lxc-data-service.tailfa0d5.ts.net 'docker logs --tail 50 -f eke-dashboard-piyolog-collector-1'`
  - `ssh -i ~/.ssh/github root@lxc-data-service.tailfa0d5.ts.net 'docker logs --tail 50 eke-dashboard-db-1'`
- `.env` やトークンを含む値をコミット・ログ出力しない。

## ローカルテスト・サンプル生成

`deploy.sh` が生成する `eke-dashboard/*:<TAG>` イメージは `linux/amd64` 向けのため、Apple Silicon Mac 上でテストやスクリプト実行に使い回さない。`Makefile` のターゲットを使い、ホストのネイティブアーキテクチャでビルドしつつ `--rm --init` とコンテナ内 `timeout` 付きで実行する（暴走・置き去りコンテナ防止）:

```sh
make test          # web + collectors/piyolog の pytest を実行
make test-web      # web の pytest のみ
make test-piyolog  # collectors/piyolog の pytest のみ
make sample-web    # web/samples/dashboard-sample.png を再生成
```

- `web/pytest.ini`・`collectors/piyolog/pytest.ini` で `pytest-timeout`（1 テスト 30 秒）を有効化済み。
- `web/scripts/generate_sample.py` はデフォルト 30 秒の実行タイムアウト（`--timeout` / `GENERATE_SAMPLE_TIMEOUT_SECONDS` で上書き可）を持つ。
- 直接 `docker run` する場合も必ず `--rm --init` と `timeout -k 5 <秒> ...` を付けること。

## Kindle 側デプロイ

脱獄済み Kindle Paperwhite 側のクライアント (`kindle/`) は、USB マウントした Kindle にコピーするだけでデプロイできる。

```sh
./kindle/deploy.sh
```

### 仕組み

1. `kindle/eke-dashboard/` を `/Volumes/Kindle/eke-dashboard/` へコピー（`DASHBOARD_URL` / `REFRESH_SECONDS` 環境変数で config.sh を上書き可）
2. ライブラリに出る scriptlet `kindle/documents/EkeDashboard.sh` を `/Volumes/Kindle/documents/` へコピー
3. LF 行末に正規化し、AppleDouble (`._*`) を除去

### 操作

- 開始: Kindle のライブラリで「Eke Dashboard」をタップ。サーバの `dashboard.png` を定期取得して全画面表示する
- 停止: 電源ボタンを押す（スクリーンセーバーへ戻る）。または scriptlet を再度タップ（トグル動作）
- ログ: デバイス上の `/mnt/us/eke-dashboard/dashboard.log`（USB マウント時は `/Volumes/Kindle/eke-dashboard/dashboard.log`）

### 注意点

- サーバの IP `192.168.0.244` は DHCP 割り当て。変わると届かなくなるので **ルータで DHCP 固定割り当て（reservation）を推奨**。変わった場合は `DASHBOARD_URL=... ./kindle/deploy.sh` で再デプロイ
- フリーズ等で操作不能になった場合は、電源ボタンを約 40 秒長押しで強制再起動
- `KINDLE_VOLUME` でマウント先を上書き可（デフォルト `/Volumes/Kindle`）、`EJECT=1` でデプロイ後に自動イジェクト
