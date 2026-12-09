#!/usr/bin/env python3
"""backup_db.py — ip_pool.db 每日 VACUUM INTO 快照 + 轮转（systemd timer 调用）。

与 Mac 本地实例 ``scripts/backup_db.sh`` **同语义**的 Python 实现。差异只有
一处：Mac 版用 ``sqlite3`` CLI，华为云站上**没有 sqlite3 CLI**（已确认），
故改用 Python stdlib ``sqlite3`` 模块，行为等价。

语义（与 Mac 版逐条对齐，不自造新变体）：
- ``VACUUM INTO`` 在线安全快照（WAL 兼容，不锁生产连接）
- 产物 ``data/snapshots/daily/ip_pool-YYYYMMDD-HHMMSS.db`` 权限 0600
- ``PRAGMA quick_check`` 快检 —— 损坏的备份等于没备份; 非 ok (含查询本身
  抛异常) 记 ``[BACKUP_FAIL]`` 日志并 **return 1** (systemd timer 据失败
  退出码告警), 不轮转不 checkpoint (保住既有恢复点)
- 轮转保留最近 KEEP 份（默认 7，Mac 实例同值），只删本命名空间的旧快照
- 备份后 ``PRAGMA wal_checkpoint(TRUNCATE)`` 收敛 WAL（busy 时静默放弃）

2026-12-01 深度清理时补齐：此前站上只有一条手写 cron 轮转 ``backups/2*``
目录（保留 3 份、跳过 01 月），**没有任何自动 DB 快照** —— 恢复点停在手工
快照日。补 timer 后每日 04:10 自动出快照。

用法：
    python3 backup_db.py [--keep N] [--root /opt/ip-pool]

快照目录固定为 ``<root>/data/snapshots/daily``（与 Mac 版一致，不提供 --dir）。
"""

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

DEFAULT_KEEP = 7


def log(msg: str, log_path: Path) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = "[%s] %s" % (stamp, msg)
    print(line)
    try:
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _truncate_wal(db_path: Path) -> None:
    """Best-effort WAL truncate checkpoint; silently ignore busy/SQLite errors."""
    conn = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    except sqlite3.Error:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=int, default=int(os.environ.get("IP_POOL_BACKUP_KEEP", DEFAULT_KEEP)))
    ap.add_argument("--root", default="/opt/ip-pool")
    args = ap.parse_args(argv)

    root = Path(args.root)
    db = root / "data" / "ip_pool.db"
    snap_dir = root / "data" / "snapshots" / "daily"
    log_path = root / "logs" / "backup_db.log"

    snap_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = snap_dir / ("ip_pool-%s.db" % stamp)

    if not db.is_file():
        log("[-] DB missing: %s" % db, log_path)
        return 1

    # VACUUM INTO 要求目标文件不存在；在线快照，busy 时由 busy_timeout 等待
    try:
        conn = sqlite3.connect(str(db), timeout=60)
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("VACUUM INTO ?", (str(out),))
        conn.close()
    except sqlite3.Error as exc:
        log("[-] VACUUM INTO failed: %s — DB busy or disk full" % exc, log_path)
        try:
            out.unlink()
        except OSError:
            pass
        return 1

    os.chmod(out, 0o600)
    size_mb = out.stat().st_size / 1024 / 1024

    # 快检备份可用性
    try:
        chk = sqlite3.connect(str(out)).execute("PRAGMA quick_check;").fetchone()[0]
    except sqlite3.Error as exc:
        chk = "error: %s" % exc

    if chk == "ok":
        log("[+] backup ok: %s (%.0f MB, quick_check=ok)" % (out, size_mb), log_path)
    else:
        # 坏快照=没备份: 带 [BACKUP_FAIL] 标记 (运维 grep 告警) 并以非零退出,
        # 让 systemd timer 的失败可告警。坏件保留现场供排查, 不轮转旧恢复点。
        log("[BACKUP_FAIL] backup written but quick_check=%s — inspect %s" % (chk, out), log_path)
        return 1

    # 轮转：只删 daily/ 下本命名空间的旧快照，保留最近 KEEP 份
    snaps = sorted(snap_dir.glob("ip_pool-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in snaps[args.keep:]:
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(old) + suffix).unlink()
            except OSError:
                pass
        log("[+] rotated out: %s" % old, log_path)

    # WAL 收敛：daily 备份后 TRUNCATE checkpoint，把 -wal 压回主库；
    # busy 时静默放弃（下轮再试）
    _truncate_wal(db)
    tdb = root / "data" / "ip_pool.telemetry.db"
    if tdb.is_file():
        _truncate_wal(tdb)

    return 0


if __name__ == "__main__":
    sys.exit(main())
