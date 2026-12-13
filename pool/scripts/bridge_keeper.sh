#!/usr/bin/env bash
# bridge_keeper.sh — standalone mihomo 桥核守护循环 (respawn on crash; 用于 start.sh 本地开发).
# 用法: bridge_keeper.sh <bin> <home> <config> <log>
BIN="$1"; HOME_DIR="$2"; CFG="$3"; LOG="$4"
CHILD=""
SLEEP_PID=""
FAILS=0

log() { echo "[bridge-keeper] $* at $(date '+%F %T')" >> "$LOG"; }

stop() {
    log "keeper stopping (signal), killing child ${CHILD:-none}"
    [ -n "$SLEEP_PID" ] && kill "$SLEEP_PID" 2>/dev/null || true
    if [ -n "$CHILD" ] && kill -0 "$CHILD" 2>/dev/null; then
        kill "$CHILD" 2>/dev/null || true
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
            kill -0 "$CHILD" 2>/dev/null || break
            sleep 0.5
        done
        if kill -0 "$CHILD" 2>/dev/null; then
            kill -9 "$CHILD" 2>/dev/null || true
        fi
        wait "$CHILD" 2>/dev/null || true
    fi
    exit 0
}
trap stop TERM INT

export GOGC="${GOGC:-50}"
if [ -n "${GOMEMLIMIT:-}" ]; then
    export GOMEMLIMIT
fi

log "keeper started (pid $$, bin=$BIN, GOGC=$GOGC, GOMEMLIMIT=${GOMEMLIMIT:-unset})"
START=$(date +%s)
while :; do
    "$BIN" -d "$HOME_DIR" -f "$CFG" >> "$LOG" 2>&1 &
    CHILD=$!
    log "spawned core pid=$CHILD"
    wait "$CHILD"
    RC=$?
    CHILD=""
    now=$(date +%s)
    if [ $((now - START)) -ge 10 ]; then
        FAILS=0
    else
        FAILS=$((FAILS + 1))
    fi
    if [ "$FAILS" -le 1 ]; then
        DELAY=2
    else
        DELAY=$(( 2 * (1 << (FAILS - 1)) ))
        [ "$DELAY" -gt 60 ] && DELAY=60
    fi
    log "core exited (rc=$RC, uptime=$((now - START))s), respawning in ${DELAY}s (fails=$FAILS)"
    START=$now
    sleep "$DELAY" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
done
