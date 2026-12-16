# 作業ログ: Kindle Paperwhite にダッシュボードを出すまで (2026-12-16)

記事化用のメモ。ハマりどころ中心。

## 環境

- Kindle Paperwhite 3（ログより: kernel `3.0.35-lab126` armv7l / FW `5.16.2.1.1`）
- 画面: `eips -i` で `xres 1072 / yres 1448`、8bpp grayscale、`rotate: 3`、約 300dpi
- 脱獄: WinterBreak2 + KindleModding (KPM)。KOReader は KPM で導入済み。KUAL は無し
- サーバ: Proxmox LXC 上の `kindle-web` コンテナが `http://192.168.0.244:8080/dashboard.png` を配信

## 構成

- サーバ側で HTML → headless Chrome でスクショ → グレースケール PNG（60 秒キャッシュ）
- Kindle 側はシェルスクリプトだけ。`curl` で PNG を取って `eips -g` で描画
- 起動は KindleModding の **scriptlet**（`documents/*.sh` に `# Name:` ヘッダを付けるとライブラリに本として並び、タップで実行される）
- Kindle 側のデプロイは USB マウントした `/Volumes/Kindle` へコピーするだけ（`./kindle/deploy.sh`）

## ハマりポイント

### 1. KUAL が無い → scriptlet で起動

最近の脱獄（WinterBreak + KPM）では `extensions/` が無く KUAL 前提の記事が使えない。
`documents/KOReader.sh` を参考に scriptlet 形式にした。framework に待たされないよう `setsid` で切り離して即 exit する。

### 2. 純正 UI が画面を上書きする

`eips` で描いても framework（時計・ステータスバー）が上から描き直してくる。
KOReader の `koreader.sh` と同じく以下で黙らせた:

- `lipc-set-prop com.lab126.pillow disableEnablePillow disable`
- `killall -STOP awesome`（ウィンドウマネージャを SIGSTOP）
- `lipc-set-prop com.lab126.powerd preventScreenSaver 1`

### 3. 電源ボタンで終了できず、強制再起動するハメに

当初は `lipc-wait-event com.lab126.powerd goingToScreenSaver` を待って終了する設計だった。
実機では電源ボタンを押しても **何も起きない**。ログにも cleanup が一度も出ていない。

- 推測: `preventScreenSaver 1` がボタン起因のスクリーンセーバー遷移ごと止めているため、イベント自体が飛ばない
- さらに awesome を SIGSTOP しているので UI は無反応。scriptlet を再タップして止めることもできない
- 結局 **電源ボタン長押し（〜40 秒）で強制再起動** して復旧。`/mnt/us` のデータは無事、スクリプトは自動起動しないので普通の Kindle に戻る

対策: powerd を経由せず、電源キーの input デバイス（`/dev/input/eventN`）を直接 `dd` で読み、イベントが来たら終了するよう変更。
`/proc/bus/input/devices` の内容もログに出し、デバイス名を後から確認できるようにした。

### 4. macOS の `._*` ファイル

USB マウントした Kindle に Finder や `cp` でコピーすると AppleDouble の `._*` がばら撒かれる。
`COPYFILE_DISABLE=1` でコピーし、`dot_clean -m` で掃除する。

### 5. サーバ IP は DHCP

Kindle は Tailscale のホスト名を解決できないので、LAN IP（`192.168.0.244`）直書き。
DHCP で変わると表示が止まるので、ルータで固定割り当て推奨。

## ログの小ネタ

- `eips -g` のたびに `swipe feature is not supported in this platfom G1` が出るが無害
- 部分更新（PARTIAL）を続けると残像が出るので、10 回に 1 回 `-f` で FULL 更新している
