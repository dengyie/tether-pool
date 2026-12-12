#!/usr/bin/env bash
# service_keeper.sh — 通用 Python 服务守护循环 (respawn on crash; 用于 start.sh 本地开发).
# 用法: service_keeper.sh <name> <logfile> <cmd...>
# 生产 systemd / supervisord 单元直接 exec 目标进程 (通过 secrets_env.py 加载 scoped 凭据),
# 不在此壳外再套一层守护。
NAME="$1"; shift
LOG="$1"; shift
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
PYTHON_BIN="${IP_POOL_PYTHON:-python3}"
SECRETS_FILE="${IP_POOL_SECRETS_FILE:-/etc/ip-pool-secrets.env}"

CHILD=""
SLEEP_PID=""
FAILS=0

log() { echo "[service-keeper:$NAME] $* at $(date '+%F %T')" >> "$LOG"; }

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

if [ "$NAME" = "api" ]; then
    "$PYTHON_BIN" "$SCRIPT_DIR/secrets_env.py" --scope core --secrets-file "$SECRETS_FILE" --check-only >> "$LOG" 2>&1 || exit 1
    SPAWN_CMD=("$PYTHON_BIN" "$SCRIPT_DIR/secrets_env.py" --scope core --secrets-file "$SECRETS_FILE" -- "$@")
elif [ "$NAME" = "gateway" ]; then
    IP_POOL_EMBED_GATEWAY=1 "$PYTHON_BIN" "$SCRIPT_DIR/secrets_env.py" --scope core --secrets-file "$SECRETS_FILE" --check-only >> "$LOG" 2>&1 || exit 1
    SPAWN_CMD=("$PYTHON_BIN" "$SCRIPT_DIR/secrets_env.py" --scope core --secrets-file "$SECRETS_FILE" -- "$@")
else
    SPAWN_CMD=("$@")
fi

log "keeper started (pid $$, name=$NAME)"
START=$(date +%s)
while :; do
    "${SPAWN_CMD[@]}" >> "$LOG" 2>&1 &
    CHILD=$!
    log "spawned service pid=$CHILD"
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
    log "service exited (rc=$RC, uptime=$((now - START))s), respawning in ${DELAY}s (fails=$FAILS)"
    START=$now
    sleep "$DELAY" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
done
