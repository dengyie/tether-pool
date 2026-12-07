#!/bin/bash
# ip-pool 外部看门狗 (2026-12-05) —— 跑在暖备 AWS Oregon (10.144.144.14), 由 systemd timer 驱动。
#
# 为什么在备机: tebi 自身挂死/失联时, tebi 上的任何看门狗都一起失联。备机是唯一既
# 常在线、又持有切流工具的独立观察点。
#
# 判据 (全部通过才算 UP):
#   1) tebi :9100/health 返回 200 且 body 含 ip-pool   (控制面/DB 可用)
#   2) tebi :9101 网关 TCP 可连                        (代理面可用)
#   3) 本机 ip_pool.standby.db mtime < 20min           (同步链路活着, 切流数据不陈旧)
#
# 抑制: 本机 ip-pool-core (或旧 ip-pool-api) 处于 active = failover 进行中, 此时 tebi 下线是预期行为, 不告警
#       (否则每次演练/切流都会误报)。
# 节流: 连续 2 轮失败才判 DOWN (≈4min, 吸收 tebi 单次重启 30~60s 抖动), 边沿触发 +
#       30min 复述 + RECOVERED 通知; LASTNOTI 仅在 TG 交付 200 时刷新 (防抖动静默压制)。
# 凭据: /etc/ip-pool-watchdog.env (0600, 仅 DAILY_CHECKIN_TG_BOT_TOKEN / _CHAT_ID)。
set -uo pipefail

TEBI_MESH=${WATCHDOG_TEBI_MESH:-10.144.144.32}   # 演练可覆盖
TEBI_HEALTH="http://${TEBI_MESH}:9100/health"
TEBI_GW_PORT=9101
DB=/opt/ip-pool/data/ip_pool.standby.db
DB_STALE_SEC=1200
DISK_WARN_PCT=${WATCHDOG_DISK_WARN_PCT:-90}
DISK_MIN_FREE_MB=${WATCHDOG_DISK_MIN_FREE_MB:-5120}
DISK_WARN_COOLDOWN=${WATCHDOG_DISK_WARN_COOLDOWN:-21600}
STATE_DIR=/var/lib/ip-pool-watchdog
LOG=/var/log/ip-pool-watchdog.log
ENVF=/etc/ip-pool-watchdog.env
STREAK_FILE=$STATE_DIR/fail-streak
LASTSTATE=$STATE_DIR/last
LASTNOTI=$STATE_DIR/last-noti
LAST_DISK_NOTI=$STATE_DIR/last-disk-noti
mkdir -p "$STATE_DIR"
log(){ echo "[$(date '+%F %T')] $*" >> "$LOG"; }

# 0) failover 进行中 -> 静默 (并把状态重置为 UP, 恢复后不补发陈旧告警)
if systemctl is-active --quiet ip-pool-core 2>/dev/null || systemctl is-active --quiet ip-pool-api 2>/dev/null; then
  log "failover-active (local ip-pool-core running) — tebi checks skipped"
  echo UP > "$LASTSTATE"; echo 0 > "$STREAK_FILE"; exit 0
fi

FAIL=0; MSG=""

# 1) tebi 控制面 (两次尝试间隔 5s: 单次 TCP/HTTP 抖动不算)
OK=0
for i in 1 2; do
  if curl -sf -m 8 "$TEBI_HEALTH" 2>/dev/null | grep -q 'ip-pool'; then OK=1; break; fi
  [ "$i" -lt 2 ] && sleep 5
done
[ "$OK" -eq 1 ] || { FAIL=1; MSG="$MSG tebi-api-DOWN"; }

# 2) tebi 网关可用性: HTTP 层探测 (期望 407 proxy-auth-required; 只看"有进程在服务",
#    不携带任何业务凭据)。注意: 不能用 bash /dev/tcp —— 实测 mesh 下对任意 IP:port
#    (含不存在的 10.144.144.99 与关闭的 9102) 都误报 open, TCP 可连不代表端口活着;
#    HTTP 层则能区分 (9101=407/0.37s, 9102=000/8s 超时)。
GW_CODE=$(curl -s -m 8 -o /dev/null -w "%{http_code}" "http://${TEBI_MESH}:${TEBI_GW_PORT}/" 2>/dev/null)
GW_CODE=${GW_CODE: -3}; [ -n "$GW_CODE" ] || GW_CODE=000
case "$GW_CODE" in
  000|5*) FAIL=1; MSG="$MSG tebi-gateway-DOWN($GW_CODE)" ;;
esac

# 3) 备机快照新鲜度 (同步断链 = 真切流会用到陈旧数据, 属"隐性不可用")
if [ -f "$DB" ]; then
  AGE=$(( $(date +%s) - $(stat -c %Y "$DB" 2>/dev/null || echo 0) ))
  [ "$AGE" -gt "$DB_STALE_SEC" ] && { FAIL=1; MSG="$MSG standby-snap-stale(${AGE}s)"; }
else
  FAIL=1; MSG="$MSG standby-snap-missing"
fi

[ -z "$MSG" ] && MSG="all clear"

# 连续失败计数
STREAK=$(cat "$STREAK_FILE" 2>/dev/null || echo 0)
if [ "$FAIL" -eq 1 ]; then STREAK=$((STREAK + 1)); else STREAK=0; fi
echo "$STREAK" > "$STREAK_FILE"
if [ "$STREAK" -ge 2 ]; then STATE=DOWN; else STATE=UP; fi

send_tg(){
  local text="$1"
  [ -r "$ENVF" ] || { log "no readable $ENVF"; return 1; }
  set -a; . "$ENVF"; set +a
  if [ -z "${DAILY_CHECKIN_TG_BOT_TOKEN:-}" ] || [ -z "${DAILY_CHECKIN_TG_CHAT_ID:-}" ]; then
    log "TG creds missing in $ENVF"; return 1
  fi
  local base="https://api.telegram.org/bot${DAILY_CHECKIN_TG_BOT_TOKEN}/sendMessage"
  if [ "$(curl -s -m 15 -o /dev/null -w "%{http_code}" "$base" \
        -d "chat_id=${DAILY_CHECKIN_TG_CHAT_ID}" --data-urlencode "text=$text")" = "200" ]; then
    log "TG sent (direct): $text"; return 0
  fi
  if [ "$(curl -s -m 15 -x "http://${TEBI_MESH}:7897" -o /dev/null -w "%{http_code}" "$base" \
        -d "chat_id=${DAILY_CHECKIN_TG_CHAT_ID}" --data-urlencode "text=$text")" = "200" ]; then
    log "TG sent (tebi-7897): $text"; return 0
  fi
  log "TG FAILED both egress: $text"; return 1
}

PREV=$(cat "$LASTSTATE" 2>/dev/null || echo UP)
LASTN=$(cat "$LASTNOTI" 2>/dev/null || echo 0)
NOW=$(date +%s)
SHOULD=0; KIND=""
if [ "$STATE" = DOWN ] && [ "$PREV" != DOWN ]; then SHOULD=1; KIND="IP-POOL tebi DOWN"
elif [ "$STATE" = DOWN ] && [ "$PREV" = DOWN ] && [ $((NOW - LASTN)) -ge 1800 ]; then SHOULD=1; KIND="IP-POOL tebi still-DOWN"
elif [ "$STATE" = UP ] && [ "$PREV" = DOWN ]; then SHOULD=1; KIND="IP-POOL tebi RECOVERED"; fi

if [ "$SHOULD" -eq 1 ]; then
  TEXT="$KIND | $MSG | streak=$STREAK | aws-oregon $(date '+%F %T')"
  if send_tg "$TEXT"; then echo "$NOW" > "$LASTNOTI"; fi
fi
echo "$STATE" > "$LASTSTATE"
log "state=$STATE streak=$STREAK msg=$MSG"

# 4) 暖备宿主机磁盘容量预警 (独立于 tebi UP/DOWN 判定; 带 6h 退避防刷屏)
read -r DISK_PCT DISK_AVAIL_MB <<<"$(df -Pm / 2>/dev/null | awk 'NR==2 {gsub(/%/,"",$5); print $5, $4}')"
if [ -n "${DISK_PCT:-}" ] && [ -n "${DISK_AVAIL_MB:-}" ]; then
  if [ "$DISK_PCT" -ge "$DISK_WARN_PCT" ] || [ "$DISK_AVAIL_MB" -lt "$DISK_MIN_FREE_MB" ]; then
    log "WARN standby-disk-low: / ${DISK_PCT}% used, ${DISK_AVAIL_MB}MB free (thresholds: >=${DISK_WARN_PCT}% or <${DISK_MIN_FREE_MB}MB)"
    LAST_DISK_N=$(cat "$LAST_DISK_NOTI" 2>/dev/null || echo 0)
    if [ $((NOW - LAST_DISK_N)) -ge "$DISK_WARN_COOLDOWN" ]; then
      DISK_TEXT="IP-POOL standby-disk WARN | aws-oregon / ${DISK_PCT}% used (${DISK_AVAIL_MB}MB free) | $(date '+%F %T')"
      if send_tg "$DISK_TEXT"; then echo "$NOW" > "$LAST_DISK_NOTI"; fi
    fi
  fi
fi
