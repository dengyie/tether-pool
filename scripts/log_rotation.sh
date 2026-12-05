#!/usr/bin/env bash
# log_rotation.sh — ip-pool 日志大小阈值轮转 (2026-11-24 接入)
#
# 背景: start.sh 用 nohup 直写 logs/*.log, 无轮转; teleapi-bridge.log 曾累积 629MB
# (~23MB/天, mihomo 对 139 个 listener 的超时 warning 刷屏)。macOS 无 logrotate,
# 自带 newsyslog 需 root 且全局配置, 故自写用户级轮转。
#
# 机制:
# - 大小阈值轮转: 超过 SIZE_MB 才动, 未超直接退出 (cron 高频跑零开销)
# - copytruncate 语义: cp 留档后原地截断 (mv 会破坏 mihomo/gateway 已持有的
#   写入句柄, 导致日志写进已被改名但进程仍持有的旧 inode → 截断后文件不再增长)
# - 时间戳后缀 + 保留 KEEP 份滚动删除; 空日志/非本池日志不碰
# - mkdir 原子锁单实例, 与 cron/手动并发互斥 (macOS 无 flock)
# - 失败非零退出并打 [LOG_ROTATE_FAIL], 可 grep 告警
set -u
DIR="$(cd "$(dirname "$0")/.." && pwd)"
LOG_DIR="$DIR/logs"
SIZE_MB=50          # 超过 50MB 才轮转
KEEP=5              # 每个日志保留 5 份历史 (带时间戳)
PATTERNS=("*-bridge.log" "gateway.log" "gateway-debug.log" "ip_pool.log" "relay-watchdog.log")
# macOS 无 flock: 用 mkdir 原子锁 (存在即持有, trap 清理; 残留超 10min 视为 stale 强制接管)
LOCK="/tmp/ip-pool-log-rotate.lock"
if [ -d "$LOCK" ]; then
    if stat -c %Y "$LOCK" >/dev/null 2>&1; then
        lock_mtime=$(stat -c %Y "$LOCK")
    else
        lock_mtime=$(stat -f%m "$LOCK")
    fi
    age=$(( $(date +%s) - lock_mtime ))
    if [ "$age" -lt 600 ]; then
        echo "[LOG_ROTATE_SKIP] another rotation running (lock age ${age}s)"
        exit 0
    fi
    rm -rf "$LOCK"
fi
mkdir "$LOCK" || { echo "[LOG_ROTATE_SKIP] lost lock race"; exit 0; }
trap 'rm -rf "$LOCK"' EXIT

rotated=0
for pat in "${PATTERNS[@]}"; do
    for f in "$LOG_DIR"/$pat; do
        [ -f "$f" ] || continue
        if stat -c %s "$f" >/dev/null 2>&1; then
            fsize=$(stat -c %s "$f")
        else
            fsize=$(stat -f%z "$f")
        fi
        size_mb=$(( fsize / 1024 / 1024 ))
        [ "$size_mb" -lt "$SIZE_MB" ] && continue
        base="$(basename "$f")"
        stem="${base%.log}"
        ts="$(date +%Y%m%d-%H%M%S)"
        # 留档后原地截断 (copytruncate, 写入句柄安全)
        cp "$f" "$LOG_DIR/${stem}-${ts}.log" || { echo "[LOG_ROTATE_FAIL] cp $base"; exit 1; }
        : > "$f" || { echo "[LOG_ROTATE_FAIL] truncate $base"; exit 1; }
        # 滚动删除最老历史, 保留 KEEP 份
        ls -t "$LOG_DIR/${stem}-"*.log 2>/dev/null | grep -v "^$f$" | tail -n +$((KEEP+1)) | while read -r old; do
            rm -f "$old"
        done
        echo "[$(date '+%F %T')] rotated $base (${size_mb}MB) -> ${stem}-${ts}.log"
        rotated=$((rotated+1))
    done
done
if [ "$rotated" -eq 0 ]; then
    echo "[$(date '+%F %T')] no log above ${SIZE_MB}MB, nothing to do"
fi
