#!/bin/sh
# Name: Eke Dashboard
# Author: home-lab-eke-dashboard
# DontUseFBInk

PIDFILE=/var/tmp/eke-dashboard.pid
TARGET=/mnt/us/eke-dashboard/dashboard.sh
LOG=/mnt/us/eke-dashboard/dashboard.log

# Toggle: if already running, stop it and exit.
if [ -f "$PIDFILE" ]; then
    pid=$(cat "$PIDFILE" 2>/dev/null)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill -TERM "$pid" 2>/dev/null
        exit 0
    fi
    rm -f "$PIDFILE"
fi

# Launch detached so the framework does not wait on us.
if command -v setsid >/dev/null 2>&1; then
    setsid sh "$TARGET" </dev/null >>"$LOG" 2>&1 &
else
    nohup sh "$TARGET" </dev/null >>"$LOG" 2>&1 &
fi
exit 0
