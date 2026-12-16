#!/bin/sh
# eke-dashboard main loop for jailbroken Kindle (POSIX sh / busybox ash).

BASE=/mnt/us/eke-dashboard
LOG="$BASE/dashboard.log"
PIDFILE=/var/tmp/eke-dashboard.pid
IMG=/tmp/eke-dashboard.png
TMPIMG=/tmp/eke-dashboard.png.tmp
PRESSDIR=/tmp/eke-power
LIPC_MARKER=/tmp/eke-lipc-fired

# shellcheck source=config.sh
. "$BASE/config.sh"
REFRESH_SECONDS=${REFRESH_SECONDS:-60}
FULL_REFRESH_EVERY=${FULL_REFRESH_EVERY:-10}

# Truncate log at start.
: >"$LOG"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >>"$LOG"
}

log "=== eke-dashboard starting (pid $$) ==="
log "--- eips -i ---"
eips -i >>"$LOG" 2>&1
log "--- uname -a ---"
uname -a >>"$LOG" 2>&1
log "--- /etc/prettyversion.txt ---"
cat /etc/prettyversion.txt >>"$LOG" 2>&1
log "--- /proc/bus/input/devices ---"
cat /proc/bus/input/devices >>"$LOG" 2>&1
log "url=$DASHBOARD_URL refresh=${REFRESH_SECONDS}s full_every=$FULL_REFRESH_EVERY"

echo $$ >"$PIDFILE"

# --- Power-key detection via evdev -------------------------------------
# The power button is a linux input key device; lipc goingToScreenSaver
# never fires because preventScreenSaver=1 blocks it. Reading one
# 16-byte input_event (32-bit kernel 3.0.35) from the right eventN with
# dd is a reliable press detector. Detection is by marker-file size, not
# process state, so zombie reaping behaviour cannot fool it: dd truncates
# the output file at open and writes 16 bytes only when a key event
# arrives.

# Print "name|eventN eventM" per input device block.
parse_input_devices() {
    awk '
        BEGIN { RS=""; FS="\n" }
        {
            name=""; evs=""
            for (i=1; i<=NF; i++) {
                if ($i ~ /^N: Name=/) {
                    name=$i
                    sub(/^N: Name="/, "", name)
                    sub(/"$/, "", name)
                }
                if ($i ~ /^H: Handlers=/) {
                    n=split($i, parts, " ")
                    for (j=1; j<=n; j++) {
                        if (parts[j] ~ /^event[0-9]+$/) evs = evs parts[j] " "
                    }
                }
            }
            if (evs != "") print name "|" evs
        }
    ' /proc/bus/input/devices
}

# Emit "POWER eventN ..." / "FALLBACK eventN ..." lines per device.
classify_input_devices() {
    parse_input_devices | while IFS='|' read -r name evs; do
        lower=$(echo "$name" | tr '[:upper:]' '[:lower:]')
        case "$lower" in
            *pwr*|*power*|*onkey*|*pwrkey*)
                echo "POWER $evs" ;;
        esac
        case "$lower" in
            *touch*|*cyttsp*|*zforce*|*_mt*|*ts*|*accel*|*gyro*|*light*|*hall*) ;;
            *) echo "FALLBACK $evs" ;;
        esac
    done
}

power_events=$(classify_input_devices | sed -n 's/^POWER //p' | tr '\n' ' ')
fallback_events=$(classify_input_devices | sed -n 's/^FALLBACK //p' | tr '\n' ' ')

if [ -n "$power_events" ]; then
    EVENTS=$power_events
    log "power-key input devices (name match): $EVENTS"
else
    EVENTS=$fallback_events
    log "no power-named input device found; falling back to non-touch/non-sensor devices: $EVENTS"
fi

mkdir -p "$PRESSDIR"
rm -f "$PRESSDIR"/* "$LIPC_MARKER" 2>/dev/null

DD_WATCHERS=""
start_dd_watcher() {
    # $1 = eventN; start a dd watcher, append "pid=eventN" to DD_WATCHERS
    [ -e "/dev/input/$1" ] || return 1
    rm -f "$PRESSDIR/$1"
    dd if="/dev/input/$1" of="$PRESSDIR/$1" bs=16 count=1 2>/dev/null &
    pid=$!
    DD_WATCHERS="$DD_WATCHERS $pid=$1"
    return 0
}

for ev in $EVENTS; do
    if start_dd_watcher "$ev"; then
        :
    else
        log "warning: /dev/input/$ev missing, skipping"
    fi
done
log "input watchers:$DD_WATCHERS"

# Secondary exit path: lipc goingToScreenSaver, tracked directly. Its
# stdout only gets written when the event fires, so the marker file
# becoming non-empty means the event fired.
lipc-wait-event com.lab126.powerd goingToScreenSaver >"$LIPC_MARKER" 2>/dev/null &
LIPC_PID=$!
log "lipc watcher pid=$LIPC_PID"

START_TS=$(date +%s)
RESTARTED=""

# Remove a "pid=ev" entry from DD_WATCHERS.
remove_watcher() {
    newlist=""
    for entry in $DD_WATCHERS; do
        [ "$entry" = "$1" ] || newlist="$newlist $entry"
    done
    DD_WATCHERS=$newlist
}

check_watchers() {
    now=$(date +%s)
    elapsed=$((now - START_TS))
    for entry in $DD_WATCHERS; do
        ev=${entry##*=}
        if [ -s "$PRESSDIR/$ev" ]; then
            # Grace: within the first 2s after start a stray event (e.g.
            # from the launch tap) can fire a watcher; restart it once.
            if [ "$elapsed" -lt 2 ]; then
                case "$RESTARTED" in
                    *" $ev "*) ;;
                    *)
                        RESTARTED="$RESTARTED $ev "
                        kill "${entry%%=*}" 2>/dev/null
                        remove_watcher "$entry"
                        start_dd_watcher "$ev"
                        log "watcher on $ev fired during startup grace; restarted once"
                        continue
                        ;;
                esac
            fi
            log "power key pressed ($ev)"
            exit 0
        fi
    done
    if [ -s "$LIPC_MARKER" ]; then
        log "goingToScreenSaver event received"
        exit 0
    fi
}

cleanup_done=0
cleanup() {
    [ "$cleanup_done" = 1 ] && return
    cleanup_done=1
    log "cleaning up"
    # Kill input/lipc watchers first.
    for entry in $DD_WATCHERS; do
        kill "${entry%%=*}" 2>/dev/null
    done
    [ -n "$LIPC_PID" ] && kill "$LIPC_PID" 2>/dev/null
    # Restore the framework UI.
    killall -CONT awesome 2>/dev/null
    lipc-set-prop com.lab126.pillow disableEnablePillow enable 2>/dev/null
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 2>/dev/null
    rm -f "$PIDFILE"
    rm -f "$PRESSDIR"/* "$LIPC_MARKER" 2>/dev/null
    eips -c 2>/dev/null
    lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home 2>/dev/null
    log "exited"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP

# Setup: keep the screen on, make sure wifi is up, stop framework redraws.
lipc-set-prop com.lab126.powerd preventScreenSaver 1 2>/dev/null
lipc-set-prop com.lab126.cmd wirelessEnable 1 2>/dev/null
lipc-set-prop com.lab126.pillow disableEnablePillow disable 2>/dev/null
killall -STOP awesome 2>/dev/null

draw_count=0
have_image=0

while :; do
    err=""
    if command -v curl >/dev/null 2>&1; then
        err=$(curl -fsS --connect-timeout 10 -m 30 -o "$TMPIMG" "$DASHBOARD_URL" 2>&1)
    elif command -v wget >/dev/null 2>&1; then
        err=$(wget -q -T 30 -O "$TMPIMG" "$DASHBOARD_URL" 2>&1)
    else
        err="no curl or wget available"
    fi

    if [ -z "$err" ] && [ -s "$TMPIMG" ]; then
        mv "$TMPIMG" "$IMG"
        draw_count=$((draw_count + 1))
        if [ "$have_image" = 0 ] || [ $((draw_count % FULL_REFRESH_EVERY)) = 1 ]; then
            eips -g "$IMG" -f 2>>"$LOG"
        else
            eips -g "$IMG" 2>>"$LOG"
        fi
        have_image=1
        log "drawn (count=$draw_count)"
    else
        rm -f "$TMPIMG"
        log "fetch failed: $err"
        if [ "$have_image" = 0 ]; then
            eips -c 2>/dev/null
            eips 2 2 "fetch failed:" 2>/dev/null
            eips 2 4 "$DASHBOARD_URL" 2>/dev/null
        fi
        # otherwise keep the last image on screen
    fi

    check_watchers

    # 1-second-granularity sleep so a power press is noticed within ~1s
    # and SIGTERM is never blocked for long.
    i=0
    while [ "$i" -lt "$REFRESH_SECONDS" ]; do
        sleep 1
        i=$((i + 1))
        check_watchers
    done
done
