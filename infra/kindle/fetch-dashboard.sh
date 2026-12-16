#!/bin/sh
# 脱獄済み Kindle Paperwhite 3 (PW3, 1072x1448) で cron から定期実行する例。
#
# 配置例:
#   /mnt/us/dashboard/fetch-dashboard.sh  (chmod +x)
#   /mnt/us/dashboard/dashboard.png       (取得した画像)
#   /mnt/us/dashboard/fetch.log           (cron のログ)
#
# 環境に合わせて DASHBOARD_URL を書き換える（または cron 側で export する）。
# ?refresh=1 を付けてサーバ側の 60 秒キャッシュを確実に更新する。
set -eu

DASHBOARD_URL="${DASHBOARD_URL:-http://lxc-data-service.tailfa0d5.ts.net:8080/dashboard.png}"
OUT="${DASHBOARD_OUT:-/mnt/us/dashboard/dashboard.png}"
TMP="${OUT}.tmp"

mkdir -p "$(dirname "$OUT")"

if curl -fsS --connect-timeout 5 --max-time 25 "${DASHBOARD_URL}?refresh=1" -o "$TMP"; then
  mv "$TMP" "$OUT"

  if command -v fbink >/dev/null 2>&1; then
    # Ghost-free GC16 waveform + ordered dithering (e-ink 向け)
    fbink -c -f -W GC16 -D ORDERED -i "$OUT"
  elif command -v eips >/dev/null 2>&1; then
    eips -g "$OUT"
  else
    echo "neither fbink nor eips found" >&2
    exit 1
  fi
else
  rm -f "$TMP"
  exit 1
fi
