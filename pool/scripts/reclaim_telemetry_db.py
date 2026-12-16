#!/usr/bin/env python3
"""Inspect and reclaim space in the cold telemetry SQLite database.

Default mode is read-only (`--dry-run`). Pass `--apply` to run `PRAGMA quick_check`,
switch `PRAGMA auto_vacuum = INCREMENTAL`, and execute `VACUUM` so future
`prune_event_tables()` runs can reclaim freed pages incrementally.

Live-process safety:
- Stop `ip-pool-core` (or ensure no active writers/readers hold locks on the
  telemetry DB) before running `--apply`.
- `--apply` requires exclusive access for `PRAGMA wal_checkpoint(TRUNCATE)` and
  `VACUUM`, and fails closed (exits non-zero) if the database is locked or if
  post-VACUUM `PRAGMA quick_check` does not return `ok`.
- Pass `--backup-to <path>` to create a consistent SQLite online backup before
  any `--apply` mutation runs.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_TELEMETRY_DB = "/opt/ip-pool/data/ip_pool.telemetry.db"


def _inspect_telemetry_db(conn: sqlite3.Connection, db_path: Path) -> Dict[str, Any]:
    quick_row = conn.execute("PRAGMA quick_check;").fetchone()
    quick_check = str(quick_row[0]) if quick_row else "unknown"
    auto_vacuum = int(conn.execute("PRAGMA auto_vacuum;").fetchone()[0])
    page_size = int(conn.execute("PRAGMA page_size;").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count;").fetchone()[0])
    freelist_count = int(conn.execute("PRAGMA freelist_count;").fetchone()[0])
    file_bytes = db_path.stat().st_size if db_path.exists() else 0
    wal_path = Path(str(db_path) + "-wal")
    wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
    freelist_bytes = freelist_count * page_size
    return {
        "quick_check": quick_check,
        "auto_vacuum": auto_vacuum,
        "page_size": page_size,
        "page_count": page_count,
        "freelist_count": freelist_count,
        "freelist_bytes": freelist_bytes,
        "freelist_mb": round(freelist_bytes / (1024 * 1024), 2),
        "file_bytes": file_bytes,
        "file_mb": round(file_bytes / (1024 * 1024), 2),
        "wal_bytes": wal_bytes,
    }


def _backup_sqlite_db(conn: sqlite3.Connection, backup_path: Path) -> Path:
    """Create a consistent SQLite backup atomically using SQLite's online backup API."""
    dst = Path(backup_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    if tmp.exists():
        tmp.unlink()
    bconn = sqlite3.connect(str(tmp), timeout=30.0)
    try:
        conn.backup(bconn)
        bconn.commit()
    except Exception:
        bconn.close()
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    bconn.close()
    os.replace(tmp, dst)
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    return dst


def _checkpoint_wal_strict(conn: sqlite3.Connection) -> None:
    """Run TRUNCATE WAL checkpoint and fail closed if locked or busy."""
    row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
    if row is not None and int(row[0] or 0) != 0:
        raise sqlite3.OperationalError(
            "database WAL checkpoint blocked by active connection (busy=%s); "
            "stop live processes before --apply" % (row[0],)
        )


def reclaim_telemetry_db(
    db_path: Path,
    *,
    apply: bool = False,
    backup_to: Optional[Path] = None,
) -> Dict[str, Any]:
    """Inspect telemetry DB and optionally convert to INCREMENTAL + VACUUM."""
    target = Path(db_path)
    if not target.is_file():
        raise FileNotFoundError(f"Telemetry DB not found: {target}")

    conn = sqlite3.connect(str(target), timeout=30.0)
    try:
        before = _inspect_telemetry_db(conn, target)
        if before["quick_check"] != "ok":
            raise RuntimeError(f"PRAGMA quick_check failed: {before['quick_check']}")

        backup_written: Optional[Path] = None
        if backup_to is not None:
            backup_written = _backup_sqlite_db(conn, Path(backup_to))

        after: Optional[Dict[str, Any]] = None
        if apply:
            _checkpoint_wal_strict(conn)
            conn.commit()
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute("VACUUM;")
            conn.commit()
            _checkpoint_wal_strict(conn)
            after = _inspect_telemetry_db(conn, target)
            if after["quick_check"] != "ok":
                raise RuntimeError(
                    f"Post-VACUUM PRAGMA quick_check failed: {after['quick_check']}"
                )

        reclaimed_bytes = (before["file_bytes"] - after["file_bytes"]) if after is not None else 0
        return {
            "db_path": str(target),
            "dry_run": not apply,
            "applied": bool(apply),
            "backup_path": str(backup_written) if backup_written is not None else None,
            "before": before,
            "after": after,
            "reclaimed_bytes": reclaimed_bytes,
        }
    finally:
        conn.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get("IP_POOL_TELEMETRY_DB") or DEFAULT_TELEMETRY_DB,
        help="Path to telemetry SQLite DB",
    )
    parser.add_argument(
        "--backup-to",
        default=None,
        help="Optional backup file path written via SQLite online backup before VACUUM",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect DB stats without modifying the database (default)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Set PRAGMA auto_vacuum = INCREMENTAL and run VACUUM (requires no active writers)",
    )
    args = parser.parse_args(argv)
    try:
        summary = reclaim_telemetry_db(
            Path(args.db),
            apply=bool(args.apply),
            backup_to=Path(args.backup_to) if args.backup_to else None,
        )
    except (FileNotFoundError, RuntimeError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"error": str(exc), "db_path": str(args.db)}, indent=2))
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
