#!/usr/bin/env bash
# 手元 (Mac) で linux/amd64 イメージをビルドし、SSH パイプ経由で
# デプロイ先へ docker load → docker compose up する。
#
# 環境変数で上書き可能:
#   DEPLOY_HOST  (default: root@lxc-data-service.tailfa0d5.ts.net)
#   SSH_KEY      (default: ~/.ssh/github)
#   DEPLOY_DIR   (default: /srv/eke-dashboard)
#   PLATFORM     (default: linux/amd64)
#   TAG          (default: git short SHA + dirty なら -dirty)
#   SYNC_ENV=0   でリモートの .env を上書きしない

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DEPLOY_HOST="${DEPLOY_HOST:-root@lxc-data-service.tailfa0d5.ts.net}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/github}"
DEPLOY_DIR="${DEPLOY_DIR:-/srv/eke-dashboard}"
PLATFORM="${PLATFORM:-linux/amd64}"
SYNC_ENV="${SYNC_ENV:-1}"

if [[ -z "${TAG:-}" ]]; then
  TAG="$(git -C "$ROOT" rev-parse --short HEAD)"
  if [[ -n "$(git -C "$ROOT" status --porcelain)" ]]; then
    TAG="${TAG}-dirty"
  fi
fi

REPO_PREFIX="eke-dashboard"
DB_IMAGE="${REPO_PREFIX}/db:${TAG}"
PIYOLOG_IMAGE="${REPO_PREFIX}/piyolog:${TAG}"
WEB_IMAGE="${REPO_PREFIX}/web:${TAG}"

SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=15)
ssh_remote() { ssh "${SSH_OPTS[@]}" "$DEPLOY_HOST" "$@"; }

if [[ ! -f "$ROOT/.env" ]]; then
  echo "error: $ROOT/.env が見つかりません（.env.example から作成してください）" >&2
  exit 1
fi

echo "==> build (${PLATFORM}) tag=${TAG}"
docker buildx build --platform "$PLATFORM" --load \
  -t "$DB_IMAGE" "$ROOT/db"
docker buildx build --platform "$PLATFORM" --load \
  -t "$PIYOLOG_IMAGE" "$ROOT/collectors/piyolog"
docker buildx build --platform "$PLATFORM" --load \
  -t "$WEB_IMAGE" "$ROOT/web"

echo "==> prepare ${DEPLOY_HOST}:${DEPLOY_DIR}"
ssh_remote "mkdir -p '$DEPLOY_DIR/data/piyolog-raw'"

echo "==> sync compose files / .env"
scp -i "$SSH_KEY" -q \
  "$ROOT/docker-compose.yml" \
  "$ROOT/compose.prod.yml" \
  "$DEPLOY_HOST:$DEPLOY_DIR/"
if [[ "$SYNC_ENV" == "1" ]]; then
  scp -i "$SSH_KEY" -q "$ROOT/.env" "$DEPLOY_HOST:$DEPLOY_DIR/.env"
  ssh_remote "chmod 600 '$DEPLOY_DIR/.env'"
else
  ssh_remote "test -f '$DEPLOY_DIR/.env' || { echo 'error: remote .env missing' >&2; exit 1; }"
fi

echo "==> transfer images via SSH pipe (docker save | gzip | ssh 'gunzip | docker load')"
docker save "$DB_IMAGE" "$PIYOLOG_IMAGE" "$WEB_IMAGE" | gzip | \
  ssh_remote 'gunzip | docker load'

echo "==> docker compose up"
ssh_remote "cd '$DEPLOY_DIR' && DEPLOY_TAG='$TAG' docker compose \
  -f docker-compose.yml -f compose.prod.yml up -d --no-build --remove-orphans"

echo "==> cleanup old images (keep ${TAG})"
ssh_remote "for img in \$(docker images --format '{{.Repository}}:{{.Tag}}' | grep '^${REPO_PREFIX}/' | grep -v ':${TAG}\$'); do docker rmi \"\$img\" >/dev/null 2>&1 || true; done"

echo "==> status"
ssh_remote "cd '$DEPLOY_DIR' && DEPLOY_TAG='$TAG' docker compose \
  -f docker-compose.yml -f compose.prod.yml ps"

echo "done: tag=${TAG}"
