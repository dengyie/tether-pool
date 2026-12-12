#!/bin/bash
# TetherPool 快照同步: tebi(主) -> aws-oregon(暖备, 10.144.144.14), VACUUM INTO 在线一致快照, 经 easytier port-forward scp.
# 2026-12-05: 暖备由 huawei-vps 迁移至 AWS Oregon Lightsail; 同步内容扩展为 DB 快照 + 代码 + config (含 nodes.yaml 与桥配置).
# 注意: tebi 是 no_tun 容器无法直达 mesh IP, 使用 127.0.0.1:2229 -> 10.144.144.14:22 中转.
# 目标: /opt/ip-pool/data/ip_pool.standby.db (暖备拉起前需 rename 为 ip_pool.db, 见 failover_to_aws.sh).
# 2026-11-27 加固: flock 互斥(防多轮堆叠) + scp 整体超时(防死链挂起).
# 2026-12-06 HA: pf ensure dst 自校验; 2026-12-06 P2-2: 冻结指纹连击自愈 (见 heal_if_frozen).
set -eu
# 路径可用环境变量覆盖 (生产默认值不变; 供沙箱回归测试注入临时目录).
: "${SRC:=/opt/ip-pool/data/ip_pool.db}"
: "${TMP:=/opt/ip-pool/data/standby-snapshots/ip_pool.snapshot.db}"
: "${REMOTE_HOST:=127.0.0.1}"
: "${REMOTE_PORT:=2229}"
: "${REMOTE_MESH:=10.144.144.14}"
: "${REMOTE_PATH:=/opt/ip-pool/data/ip_pool.standby.db}"
: "${LOG:=/var/log/ip-pool-standby-sync.log}"
: "${LOCK:=/opt/ip-pool/data/.standby-sync.lock}"
: "${STREAK_FILE:=/opt/ip-pool/data/.standby-sync-streak}"
: "${RESTART_STAMP:=/opt/ip-pool/data/.standby-sync-lastrestart}"
: "${HEAL_THRESHOLD:=6}"     # 连续失败轮数阈值 (cron */5 => 6 轮 ≈ 30min)
: "${HEAL_COOLDOWN:=3600}"   # 两次自愈重启最小间隔 (s)
: "${HEAL_CMD:=supervisorctl restart easytier}"
log(){ echo "[$(date -Is)] $*" >> "$LOG"; }

mkdir -p "$(dirname "$TMP")"
# 互斥锁: 每次同步 VACUUM INTO ~350MB + scp, 并发会把磁盘与 mesh 带宽打满.
# 已有同步在跑时直接跳过本轮.
exec 9>"$LOCK"
if ! flock -n 9; then
  log "another sync in progress, skip"
  exit 0
fi

[ -f "$SRC" ] || { log "SRC missing: $SRC"; exit 1; }
# cron 环境 PATH 极简, 命令一律绝对路径 (2026-11-28 教训).
ETCLI=/usr/local/bin/easytier-cli
SQLITE=/usr/bin/sqlite3
[ -x "$ETCLI" ] || ETCLI=$(command -v easytier-cli || true)
[ -x "$SQLITE" ] || SQLITE=$(command -v sqlite3 || true)
[ -x "$ETCLI" ] || { log "easytier-cli unresolvable"; exit 1; }
[ -x "$SQLITE" ] || { log "sqlite3 unresolvable"; exit 1; }

# P2-2 冻结指纹自愈:
#   事故实证 (2026-12-06 119 连败): pf add/remove 全量 reload 失败后 socket 冻结在旧 dst,
#   脚本内 remove+add 反复失败, 唯一解法是重启 easytier。此处把「唯一解法」自动化:
#   连续 HEAL_THRESHOLD 轮连接级失败 且 oregon peer 健在 (排除备机侧故障) 且冷却已过
#   => detached 延迟重启 (SSH 走 mesh, 前台重启会自杀)。
heal_if_frozen(){
  local n="$1" peer now last
  [ "$n" -ge "$HEAL_THRESHOLD" ] || return 0
  # 指纹: oregon peer 必须在线; 不在线说明故障在备机/网络侧, 重启本机 easytier 无益.
  peer=$("$ETCLI" peer list 2>/dev/null | grep -cE '10\.144\.144\.14([/ ]|$)' || true)
  if [ "${peer:-0}" -lt 1 ]; then
    log "HEAL-SKIP streak=$n: oregon peer absent, 非本机 pf 冻结指纹"
    return 0
  fi
  now=$(date +%s)
  last=$(cat "$RESTART_STAMP" 2>/dev/null || echo 0)
  if [ $((now - last)) -lt "$HEAL_COOLDOWN" ]; then
    log "HEAL-SKIP streak=$n: cooldown $((HEAL_COOLDOWN - (now - last)))s left"
    return 0
  fi
  echo "$now" > "$RESTART_STAMP"
  echo 0 > "$STREAK_FILE"
  log "HEAL restart easytier (streak=$n, dst=$PF_DST, oregon peer ok) — detached"
  nohup sh -c "sleep 3; ${HEAL_CMD}" >> "$LOG" 2>&1 &
}
# 连接级失败统一出口: 计连击 + 冻结判定 + 退出.
fail_sync(){
  local n
  n=$(( $(cat "$STREAK_FILE" 2>/dev/null || echo 0) + 1 ))
  echo "$n" > "$STREAK_FILE"
  log "FAIL($1) streak=$n"
  heal_if_frozen "$n"
  exit 1
}

# SSH 中转不可达时重建 port_forward (幂等: list 里已有则跳过)
# 2026-12-06 HA 加固: 不只查 bind 存在, 还查 dst 正确 —— 防其它脚本抢口/漂移后静默同步到错宿主
pf_dst(){
  "$ETCLI" port-forward list 2>/dev/null \
    | awk -F"|" "/127\.0\.0\.1:2229/ {gsub(/ /,\"\",\$4); print \$4}" | head -1
}
PF_DST=$(pf_dst)
if [ "$PF_DST" != "${REMOTE_MESH}:22" ]; then
  [ -n "$PF_DST" ] && "$ETCLI" port-forward remove tcp 127.0.0.1:2229 >> "$LOG" 2>&1 || true
  "$ETCLI" port-forward add tcp 127.0.0.1:2229 "${REMOTE_MESH}:22" >> "$LOG" 2>&1 || true
  PF_DST=$(pf_dst)
fi
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -p $REMOTE_PORT"
# 前置探活: 备机不可达时快速失败, 不做无谓 VACUUM
ssh $SSH_OPTS root@"$REMOTE_HOST" true 2>>"$LOG" || fail_sync "standby-ssh-unreachable"
# VACUUM INTO: 在线读一致性快照, 不阻塞主库写入
rm -f "$TMP"
"$SQLITE" "$SRC" "VACUUM INTO '$TMP';" >> "$LOG" 2>&1 || { log "VACUUM INTO failed"; exit 1; }
# 传输: 先落到备机临时文件再原子 rename (避免半文件).
# 2026-12-05 提速 (30min->5min 目标): 裸 scp 212MB @ mesh ~0.6MB/s 单轮 ~5min,
# 追不上 5min 周期。SQLite 快照压缩率高 (实测 zstd -3: 345MB -> 45MB, 3s),
# 故边压边传, 线上字节降到 ~1/5。用 gzip -1 而非 zstd: 两端 guaranteed 可用
# (不引入新依赖), -1 压 212MB 约 4s。timeout 900s 保留 (死链不无限挂起)。
trap 'rm -f "$TMP" "${TMP}.gz"' EXIT
gzip -1 -c "$TMP" > "${TMP}.gz"
SZ=$(stat -c %s "$TMP")
GZ=$(stat -c %s "${TMP}.gz")   # 线上字节 (压缩后), 单次压缩复用
timeout 900 sh -c "ssh $SSH_OPTS root@$REMOTE_HOST 'cat > ${REMOTE_PATH}.tmp.gz' < '${TMP}.gz'" \
  || fail_sync "transfer-failed"
# 解压到 .tmp (备机侧); 先对 .tmp 做 integrity_check, 通过后才原子 mv 覆盖线上备库.
if ! ssh $SSH_OPTS root@"$REMOTE_HOST" \
    "gzip -dc ${REMOTE_PATH}.tmp.gz > ${REMOTE_PATH}.tmp && rm -f ${REMOTE_PATH}.tmp.gz"; then
  log "remote gunzip failed"; exit 1
fi
INTEGRITY_OK=0
for attempt in 1 2 3; do
  if ssh $SSH_OPTS root@"$REMOTE_HOST" \
    "python3 -c \"import sqlite3; assert sqlite3.connect('${REMOTE_PATH}.tmp').execute('PRAGMA integrity_check').fetchone()[0]=='ok'\""; then
    INTEGRITY_OK=1
    break
  fi
  [ "$attempt" -lt 3 ] && sleep 5
done
if [ "$INTEGRITY_OK" -ne 1 ]; then
  ssh $SSH_OPTS root@"$REMOTE_HOST" \
    "rm -f ${REMOTE_PATH}.tmp ${REMOTE_PATH}.tmp-wal ${REMOTE_PATH}.tmp-shm" || true
  log "[STANDBY_SYNC_FAIL] remote integrity check failed after 3 tries — tmp removed, old snapshot kept: ${REMOTE_PATH}"
  exit 1
fi
if ! ssh $SSH_OPTS root@"$REMOTE_HOST" "mv -f ${REMOTE_PATH}.tmp ${REMOTE_PATH}"; then
  log "[STANDBY_SYNC_FAIL] remote rename failed — old snapshot kept"; exit 1
fi
rm -f "$TMP" "${TMP}.gz"
# 代码 + 配置同步 (暖备代码与生产保持一致; 备机服务停用状态下 rsync 安全).
# config 含 nodes.yaml 与全部桥 yaml; 排除 backups 与 mihomo cache.db (运行时缓存, 同步无意义且易抖).
RSYNC_EXTRA=()
[ -f /opt/ip-pool/.DEPLOYED_SHA ] && RSYNC_EXTRA+=(/opt/ip-pool/.DEPLOYED_SHA)
if ! timeout 600 rsync -a --timeout=120 -e "ssh $SSH_OPTS" \
    --exclude "__pycache__" --exclude "config/backups" --exclude "cache.db" \
    --exclude "*.bak*" --exclude "*.pre-*" \
    /opt/ip-pool/api /opt/ip-pool/core /opt/ip-pool/gateway /opt/ip-pool/adapters \
    /opt/ip-pool/web /opt/ip-pool/config /opt/ip-pool/scripts /opt/ip-pool/deploy \
    /opt/ip-pool/requirements.txt /opt/ip-pool/start.sh "${RSYNC_EXTRA[@]}" \
    "root@${REMOTE_HOST}:/opt/ip-pool/" >> "$LOG" 2>&1; then
  log "code/config rsync failed (DB snapshot landed, code stale)"
  exit 1
fi
if ! timeout 300 rsync -a --timeout=120 -e "ssh $SSH_OPTS" \
    /opt/ip-pool/bin/mihomo "root@${REMOTE_HOST}:/opt/ip-pool/bin/" >> "$LOG" 2>&1; then
  log "mihomo rsync failed"
  exit 1
fi
echo 0 > "$STREAK_FILE"   # 成功即清零连击
log "OK bytes=$SZ wire=$GZ -> aws-oregon:${REMOTE_PATH} (+code/config synced)"
