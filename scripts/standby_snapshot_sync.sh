#!/bin/bash
# TetherPool 快照同步: tebi(主) -> huawei-vps(暖备), VACUUM INTO 在线一致快照, 经 easytier port-forward scp.
# 注意: tebi 是 no_tun 容器无法直达 mesh IP, 使用 127.0.0.1:2229 -> 10.144.144.9:22 中转.
# 目标: /opt/ip-pool/data/ip_pool.standby.db (暖备拉起前需 rename 为 ip_pool.db).
# 2026-11-27 加固: flock 互斥(防多轮堆叠) + scp 整体超时(防死链挂起); 快照备份 .bak-optim-20261127.
# 2026-12-06 加固: 校验前置 —— integrity_check 对远端 .tmp 执行(3 次重试, 间隔 2s),
#   通过才 mv; 旧版 mv 后才校验, 坏 tmp 已顶掉旧快照, 最后一份一致备份被破坏。
#   校验失败删 tmp 保留旧件, 打 [STANDBY_SYNC_FAIL] 标记, exit 1。
set -euo pipefail
SRC=/opt/ip-pool/data/ip_pool.db
TMP=/opt/ip-pool/data/standby-snapshots/ip_pool.snapshot.db
REMOTE_HOST=127.0.0.1
REMOTE_PORT=2229
REMOTE_PATH=/opt/ip-pool/data/ip_pool.standby.db
LOG=/var/log/ip-pool-standby-sync.log
LOCK=/opt/ip-pool/data/.standby-sync.lock
log(){ echo "[$(date -Is)] $*" >> "$LOG"; }

mkdir -p /opt/ip-pool/data/standby-snapshots
# 互斥锁: 每次同步 VACUUM INTO 525MB + scp 500MB, 并发会把磁盘与 mesh 带宽打满,
# 曾出现 3 轮同快照堆叠把 load 推到 7~9. 已有同步在跑时直接跳过本轮.
exec 9>"$LOCK"
if ! flock -n 9; then
  log "another sync in progress, skip"
  exit 0
fi

[ -f "$SRC" ] || { log "SRC missing: $SRC"; exit 1; }
# 2026-11-28: cron 环境 PATH 极简 (06:00 槽位实锤 "easytier-cli: command not found"),
# 命令一律绝对路径。
ETCLI=/usr/local/bin/easytier-cli
SQLITE=/usr/bin/sqlite3
[ -x "$ETCLI" ] || ETCLI=$(command -v easytier-cli || true)
[ -x "$SQLITE" ] || SQLITE=$(command -v sqlite3 || true)
# SSH 中转不可达时重建 port_forward (幂等: list 里已有则跳过)
if ! "$ETCLI" port-forward list 2>/dev/null | grep -q "127.0.0.1:2229"; then
  "$ETCLI" port-forward add tcp 127.0.0.1:2229 10.144.144.9:22 >> "$LOG" 2>&1 || true
fi
# VACUUM INTO: 在线读一致性快照, 不阻塞主库写入 (550MB 级, 约 5-15s)
rm -f "$TMP"
"$SQLITE" "$SRC" "VACUUM INTO '$TMP';" >> "$LOG" 2>&1 || { log "VACUUM INTO failed"; exit 1; }
# 传输: 先落到 hv 临时文件再原子 rename (避免半文件).
# timeout 900s: 500MB @ mesh ~1MB/s ≈ 8.5min, 留足冗余; 死链不再无限挂起.
# ServerAliveInterval 让链路物理中断时快速失败而非等 TCP 超时.
timeout 900 scp -q -o BatchMode=yes -o ConnectTimeout=15 \
  -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -P "$REMOTE_PORT" "$TMP" \
  "root@${REMOTE_HOST}:${REMOTE_PATH}.tmp" || { log "scp failed/timeout"; exit 1; }
# 校验用 python3 内置 sqlite3 模块 (huawei-vps 无 sqlite3 CLI, 原脚本据此必败 "remote rename/integrity failed" 并被反复重试).
# 2026-12-06 校验前置: 对远端 .tmp 先 integrity_check (3 次重试, 间隔 2s, 覆盖 mesh 瞬断假失败),
# 通过才 mv —— 坏 tmp 永远不会顶掉旧快照; 失败删 tmp 保留旧件。
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -p $REMOTE_PORT"
INTEGRITY_OK=0
for attempt in 1 2 3; do
  if ssh $SSH_OPTS root@"$REMOTE_HOST" \
    "python3 -c \"import sqlite3; assert sqlite3.connect('${REMOTE_PATH}.tmp').execute('PRAGMA integrity_check').fetchone()[0]=='ok'\""; then
    INTEGRITY_OK=1
    break
  fi
  [ "$attempt" -lt 3 ] && sleep 2
done
if [ "$INTEGRITY_OK" -ne 1 ]; then
  ssh $SSH_OPTS root@"$REMOTE_HOST" \
    "rm -f ${REMOTE_PATH}.tmp ${REMOTE_PATH}.tmp-wal ${REMOTE_PATH}.tmp-shm" || true
  log "[STANDBY_SYNC_FAIL] remote integrity check failed after 3 tries — tmp removed, old snapshot kept: ${REMOTE_PATH}"
  exit 1
fi
if ! ssh $SSH_OPTS root@"$REMOTE_HOST" "mv -f ${REMOTE_PATH}.tmp ${REMOTE_PATH}"; then
  log "[STANDBY_SYNC_FAIL] remote rename failed — old snapshot kept"
  exit 1
fi
SZ=$(stat -c %s "$TMP")
rm -f "$TMP"
log "OK bytes=$SZ -> hv:${REMOTE_PATH}"
