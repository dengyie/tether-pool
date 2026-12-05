#!/usr/bin/env bash
# backup_db.sh — ip_pool.db 每日 VACUUM INTO 快照 + 轮转 (launchd 调用)。
# 2026-11-28 review P0: 旧版无任何定时备份自动化, 恢复点停在手工快照日,
# DB 577MB 单点损坏 = 全池绑定/账本丢失。VACUUM INTO 在线安全快照 (WAL 兼容,
# 不锁生产连接), 保留 KEEP 份。
# 产物: data/snapshots/daily/ip_pool-YYYYMMDD-HHMMSS.db (0600), 保留 KEEP 份。
set -u
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )/.." >/dev/null 2>&1 && pwd )"
DB="$DIR/data/ip_pool.db"
SNAP_DIR="$DIR/data/snapshots/daily"
KEEP=${IP_POOL_BACKUP_KEEP:-7}
LOG="$DIR/logs/backup_db.log"

mkdir -p "$SNAP_DIR"
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$SNAP_DIR/ip_pool-$STAMP.db"

log() { echo "[$STAMP] $*" >> "$LOG"; }

if [ ! -f "$DB" ]; then
    log "[-] DB missing: $DB"
    exit 1
fi

# VACUUM INTO 要求目标文件不存在; 在线快照, busy 时由 sqlite busy_timeout 等待
if sqlite3 "$DB" "VACUUM INTO '$OUT';" 2>>"$LOG"; then
    chmod 600 "$OUT"
    SIZE=$(du -h "$OUT" | cut -f1)
    # 快检备份可用性 (损坏的备份等于没备份)
    CHK=$(sqlite3 "$OUT" "PRAGMA quick_check;" 2>/dev/null | head -1)
    if [ "$CHK" = "ok" ]; then
        log "[+] backup ok: $OUT ($SIZE, quick_check=ok)"
    else
        log "[!] backup written but quick_check=$CHK — inspect $OUT"
    fi
else
    log "[-] VACUUM INTO failed (rc=$?) — DB busy or disk full"
    rm -f "$OUT"
    exit 1
fi

# 轮转: 只删 daily/ 下本命名空间的旧快照, 保留最近 KEEP 份
ls -t "$SNAP_DIR"/ip_pool-*.db 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    rm -f "$old" "$old-wal" "$old-shm"
    log "[+] rotated out: $old"
done

# WAL 收敛 (2026-11-28 review P2): daily 备份后 TRUNCATE checkpoint, 把 -wal
# 压回主库 —— 长期 40MB+ 的 wal 违背磁盘预算 (97% 事故同型), TRUNCATE 模式
# 在无并发写者时立即归零; busy 时静默放弃 (下轮再试)。
sqlite3 "$DB" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
