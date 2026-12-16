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
