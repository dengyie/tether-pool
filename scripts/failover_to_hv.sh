#!/bin/bash
# TetherPool 控制面 Failover: tebi(主) -> huawei-vps(暖备), 消费方零改动.
#
# 设计依据 (2026-11-27 实证):
#  - tebi 消费方(new-api / opencode2api) 只连 127.0.0.1:9100/9101, 经 easytier port-forward
#    可透明改指向 hv(10.144.144.9), 无需改任何消费方配置.
#  - hv 服务离线时 port-forward 是黑洞(6s 超时而非快速拒绝) -> 必须先拉起 hv 服务并过健康门禁,
#    再开 9100/9101 转发; 否则消费方请求挂死.
#  - tebi 本地 9100/9101 被主服务占用时 port-forward bind 冲突 -> 必须先停 tebi 三服务.
#  - hv 无 sqlite3 CLI, 完整性校验一律 python3.
#  - 这是有状态变更脚本, 必须人工执行; 前置断言不过即中止, 不自动降级运行.
#
# 用法:
#   /opt/ip-pool/scripts/failover_to_hv.sh apply   # tebi -> hv
#   /opt/ip-pool/scripts/failover_to_hv.sh rollback # hv -> tebi
#   /opt/ip-pool/scripts/failover_to_hv.sh status   # 只读现状
set -eu
HVMESH=10.144.144.9
SSHHOST=127.0.0.1
SSHPORT=2229
PFSSH="tcp 127.0.0.1:2229 10.144.144.9:22"
PF9100="tcp 127.0.0.1:9100 10.144.144.9:9100"
PF9101="tcp 127.0.0.1:9101 10.144.144.9:9101"
LOG=/var/log/ip-pool-failover.log
log(){ echo "[$(date -Is)] $*" | tee -a "$LOG"; }
ssh_hv(){ ssh -o BatchMode=yes -o ConnectTimeout=10 -p "$SSHPORT" root@"$SSHHOST" "$@"; }
pf_has(){ easytier-cli port-forward list 2>/dev/null | grep -q "$1"; }
pf_add(){ easytier-cli port-forward add $1 2>&1 | tee -a "$LOG"; sleep 2; }
pf_del(){ easytier-cli port-forward remove $1 2>&1 | tee -a "$LOG"; }

ensure_ssh_tunnel(){
  if ! pf_has "127.0.0.1:2229"; then pf_add "$PFSSH"; fi
  ssh_hv true || { log "FAIL: hv ssh tunnel unreachable"; exit 1; }
}

status(){
  echo "=== tebi local ==="
  supervisorctl status ip-pool-api ip-pool-gateway 2>/dev/null || true
  echo "=== port-forward ==="
  easytier-cli port-forward list 2>/dev/null | grep -E "9100|9101|2229" || echo "(none)"
  echo "=== hv ==="
  ssh_hv 'systemctl is-active ip-pool-api ip-pool-gateway ip-pool-huawei-bridge 2>/dev/null; python3 -c "
import sqlite3
db=sqlite3.connect(\"file:/opt/ip-pool/data/ip_pool.db?mode=ro\",uri=True)
print(\"standby_dist\", db.execute(\"SELECT status,COUNT(*) FROM nodes GROUP BY status\").fetchall())"' 2>/dev/null || echo "(hv unreachable)"
}

apply(){
  log "=== APPLY tebi -> hv START ==="
  # 前置断言 1: tebi 主服务必须在跑 (否则可能已经切过, 重复执行危险)
  supervisorctl status ip-pool-api ip-pool-gateway 2>/dev/null | grep -q RUNNING || { log "FAIL: tebi main services not RUNNING, abort"; exit 1; }
  # 前置断言 2: 目标转发尚未存在
  if pf_has "127.0.0.1:9101"; then log "FAIL: 9101 port-forward already exists, already failed over?"; exit 1; fi
  ensure_ssh_tunnel
  # 1) 将最新快照落为 hv 正式 DB (sqlite3 WAL 三件套一并换掉)
  log "restoring latest snapshot on hv ..."
  ssh_hv 'set -e
    [ -f /opt/ip-pool/data/ip_pool.standby.db ] || { echo "no standby db"; exit 1; }
    python3 -c "import sqlite3; assert sqlite3.connect(\"/opt/ip-pool/data/ip_pool.standby.db\").execute(\"PRAGMA integrity_check\").fetchone()[0]==\"ok\""
    systemctl stop ip-pool-api ip-pool-gateway ip-pool-huawei-bridge 2>/dev/null || true
    mv -f /opt/ip-pool/data/ip_pool.db /opt/ip-pool/data/ip_pool.db.pre-failover 2>/dev/null || true
    rm -f /opt/ip-pool/data/ip_pool.db-wal /opt/ip-pool/data/ip_pool.db-shm
    cp /opt/ip-pool/data/ip_pool.standby.db /opt/ip-pool/data/ip_pool.db
    echo "snapshot restored"' || { log "FAIL: snapshot restore"; exit 1; }
  # 2) 拉起 hv 三服务 + 健康门禁 (实测黑洞教训: 不健康绝不切流)
  log "starting hv services ..."
  ssh_hv 'systemctl start ip-pool-api ip-pool-gateway ip-pool-huawei-bridge' || { log "FAIL: start hv services"; exit 1; }
  OK=0
  for i in 1 2 3 4 5 6; do
    if ssh_hv 'curl -sf -m 8 http://127.0.0.1:9100/health | grep -q "ip-pool"' && \
       ssh_hv 'systemctl is-active ip-pool-api ip-pool-gateway ip-pool-huawei-bridge | grep -qv inactive'; then
      OK=1; break
    fi
    sleep 5
  done
  [ "$OK" -eq 1 ] || { log "FAIL: hv health gate did not pass, NOT switching traffic"; exit 1; }
  log "hv health gate PASSED"
  # 3) 停 tebi 主服务释放 loopback 端口 (消费方短时 503, 切流期 <30s)
  supervisorctl stop ip-pool-api ip-pool-gateway || { log "FAIL: stop tebi services"; exit 1; }
  # 4) 开 9100/9101 port-forward 指向 hv
  pf_add "$PF9100"; pf_add "$PF9101"
  pf_has "127.0.0.1:9100" && pf_has "127.0.0.1:9101" || { log "FAIL: port-forward install"; exit 1; }
  # 5) 切流后门禁: 经 127.0.0.1 实测 /health
  OK=0
  for i in 1 2 3 4 5; do
    curl -sf -m 8 http://127.0.0.1:9100/health | grep -q "ip-pool" && { OK=1; break; }
    sleep 3
  done
  [ "$OK" -eq 1 ] || { log "FAIL: post-switch health, consider rollback"; exit 1; }
  log "=== APPLY DONE: consumers now hitting hv via port-forward, zero config change ==="
}

rollback(){
  log "=== ROLLBACK hv -> tebi START ==="
  # 前置: port-forward 必须存在
  pf_has "127.0.0.1:9101" || { log "FAIL: no 9101 port-forward, not in failover state"; exit 1; }
  ensure_ssh_tunnel
  # 1) 删转发, 释放 loopback
  pf_del "$PF9101"; pf_del "$PF9100"
  # 2) 拉起 tebi 主服务 + 门禁
  supervisorctl start ip-pool-api ip-pool-gateway || { log "FAIL: start tebi services"; exit 1; }
  OK=0
  for i in 1 2 3 4 5 6; do
    curl -sf -m 8 http://127.0.0.1:9100/health | grep -q "ip-pool" && { OK=1; break; }
    sleep 5
  done
  [ "$OK" -eq 1 ] || { log "FAIL: tebi health gate after rollback"; exit 1; }
  # 3) hv 回到暖备状态 (停服务+禁自动拉起)
  ssh_hv 'systemctl stop ip-pool-api ip-pool-gateway ip-pool-huawei-bridge 2>/dev/null || true' || true
  log "=== ROLLBACK DONE: consumers back to tebi local ==="
}

case "${1:-status}" in
  apply) apply ;;
  rollback) rollback ;;
  status) status ;;
  *) echo "Usage: $0 {apply|rollback|status}"; exit 2 ;;
esac
