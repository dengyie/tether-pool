#!/usr/bin/env bash
# service_keeper.sh — 通用 Python 服务守护循环 (respawn on crash).
# 用法: service_keeper.sh <name> <logfile> <cmd...>
# 生命周期归 start.sh 管理: kill 本进程 (TERM/INT) 会连带杀掉当前服务子进程。
# 退避: 服务存活 <10s 视为快速失败, 重生间隔 2s→4s→…→60s 封顶 (启动错误不刷日志);
# 存活 ≥10s 自动重置回 2s。(与 bridge_keeper.sh 同语义, 2026-11-28 review P0:
# api/gateway 此前是裸 nohup, 崩溃即静默停服。)
NAME="$1"; shift
LOG="$1"; shift

# Supervisor has no systemd EnvironmentFile support. Load the same root-only
# secret contract before spawning the API/embedded gateway child.
SECRETS_FILE="${IP_POOL_SECRETS_FILE:-/etc/ip-pool-secrets.env}"
if [ -r "$SECRETS_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$SECRETS_FILE"
    set +a
fi
if [ "$NAME" = "api" ] && [ "${IP_POOL_EMBED_GATEWAY:-0}" = "1" ]; then
    case "${GATEWAY_PASSWORD:-}" in
        ""|*[![:space:]]*)
            echo "[service-keeper:$NAME] GATEWAY_PASSWORD must be set and non-blank" >&2
            exit 1
            ;;
        *) : ;;
    esac
fi

CHILD=""
FAILS=0

log() { echo "[service-keeper:$NAME] $* at $(date '+%F %T')" >> "$LOG"; }

stop() {
    log "keeper stopping (signal), killing child ${CHILD:-none}"
    [ -n "$CHILD" ] && kill "$CHILD" 2>/dev/null
    exit 0
}
trap stop TERM INT

log "keeper started (pid $$, name=$NAME)"
START=$(date +%s)
while :; do
    "$@" >> "$LOG" 2>&1 &
    CHILD=$!
    log "spawned service pid=$CHILD"
    wait "$CHILD"
    RC=$?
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
    sleep "$DELAY"
done
