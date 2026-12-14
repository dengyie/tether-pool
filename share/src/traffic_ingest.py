"""Traffic ingest, batch idempotency dedupe, and daily usage rollups.

Separated from users.py so account lifecycle CRUD and quota checks stay
independent from node-agent / relay-meter telemetry ingestion.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from state_backup import rotate_log_if_large
import store_io

USER_MODE = 0o640
SECRET_MODE = 0o600
MAX_BYTE_COUNT = 10 ** 13          # 10 TB per single (user, direction) line
TRAFFIC_BATCH_TTL = 48 * 3600     # dedupe ids expire after two days
TRAFFIC_BATCH_BUDGET = 4 * 1024 * 1024  # bounded by serialized size (~130k ids)
DAILY_USAGE_KEEP_DAYS = 120       # >= usage_stats._MAX_WINDOW_DAYS (90d)


def _batch_key(batch_id: str) -> str:
    return hashlib.sha256(str(batch_id).encode('utf-8')).hexdigest()[:32]


def batches_file(path: Path) -> Path:
    raw = os.environ.get('SHARE_TRAFFIC_BATCH_FILE')
    return Path(raw) if raw else path.parent / 'traffic-batches.json'


def _load_batches(path: Path) -> Dict[str, int]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    raw = data.get('batches') if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, int] = {}
    for key, value in raw.items():
        try:
            out[str(key)] = int(value)
        except (TypeError, ValueError):
            continue
    return out


def _save_batches(
    path: Path,
    batches: Dict[str, int],
    now: int,
    *,
    ttl: Optional[int] = None,
    budget: Optional[int] = None,
) -> None:
    """Persist the dedupe set atomically within budget."""
    ttl_s = TRAFFIC_BATCH_TTL if ttl is None else ttl
    max_bytes = TRAFFIC_BATCH_BUDGET if budget is None else budget
    cutoff = now - ttl_s
    kept = {k: v for k, v in batches.items() if v >= cutoff}
    payload = json.dumps({'batches': kept}, separators=(',', ':')).encode('utf-8')
    if len(payload) > max_bytes:
        newest_first = sorted(kept.items(), key=lambda kv: kv[1], reverse=True)
        keep_n = len(newest_first)
        while keep_n > 0:
            candidate = dict(newest_first[:keep_n])
            payload = json.dumps({'batches': candidate},
                                 separators=(',', ':')).encode('utf-8')
            if len(payload) <= max_bytes:
                break
            keep_n -= max(1, keep_n // 10)
        else:
            payload = b'{"batches":{}}'
    store_io.atomic_write_bytes(
        path, payload, mode=SECRET_MODE, preserve_owner=False,
        fsync=True, prefix=path.name + '-')


def _byte_count(entry: Dict[str, Any], key: str) -> Optional[int]:
    if key not in entry:
        return 0
    value = entry[key]
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > MAX_BYTE_COUNT:
        return None
    return value


def _record_daily_usage(
    store_path: Path,
    now: int,
    updates: List[Any],
    *,
    keep_days: Optional[int] = None,
    mode: int = USER_MODE,
    locked_fn: Optional[Callable[[Path], Any]] = None,
) -> None:
    """Fold one ingest batch into usage-daily.json ({day: {user: [up, down]}})."""
    keep = DAILY_USAGE_KEEP_DAYS if keep_days is None else keep_days
    lock = store_io.file_lock if locked_fn is None else locked_fn
    try:
        per_user: Dict[str, List[int]] = {}
        for u in updates:
            if not isinstance(u, dict):
                continue
            name = str(u.get('user', '')).strip().lower()
            if not name:
                continue
            try:
                up = max(0, int(u.get('up', 0) or 0))
                down = max(0, int(u.get('down', 0) or 0))
            except (TypeError, ValueError):
                continue
            if not up and not down:
                continue
            bucket = per_user.setdefault(name, [0, 0])
            bucket[0] += up
            bucket[1] += down
        if not per_user:
            return
        with lock(store_path):
            try:
                store = json.loads(store_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                store = {}
            if not isinstance(store, dict):
                store = {}
            day = time.strftime('%Y-%m-%d', time.localtime(now))
            day_bucket = store.setdefault(day, {})
            for name, (up, down) in per_user.items():
                cur = day_bucket.get(name)
                cur = [int(cur[0]), int(cur[1])] if isinstance(cur, list) and len(cur) == 2 else [0, 0]
                cur[0] += up
                cur[1] += down
                day_bucket[name] = cur
            cutoff = time.strftime('%Y-%m-%d', time.localtime(now - keep * 86400))
            for old in [d for d in store if str(d) < cutoff]:
                del store[old]
            payload = json.dumps(store, ensure_ascii=False, separators=(',', ':'))
            store_io.atomic_write_text(
                store_path, payload, mode=mode, preserve_owner=True,
                fsync=False, prefix='usage-daily-')
    except OSError:
        pass


def _append_ingest_log(log_path: Path, lines: List[str]) -> None:
    try:
        store_io.append_jsonl_locked(log_path, lines, rotate_fn=rotate_log_if_large)
    except OSError as e:
        sys.stderr.write(f'mango-share WARN ingest log append failed: {e!r}\n')


def add_usage(
    path: Path,
    updates: List[Any],
    node: str,
    now: Optional[int] = None,
    max_updates: int = 1000,
    batch_id: Optional[str] = None,
    *,
    keep_days: Optional[int] = None,
    batch_ttl: Optional[int] = None,
    batch_budget: Optional[int] = None,
    load_fn: Optional[Callable[[Path], List[Dict[str, Any]]]] = None,
    save_fn: Optional[Callable[[Path, List[Dict[str, Any]]], None]] = None,
    locked_fn: Optional[Callable[[Path], Any]] = None,
    monthly_reset_fn: Optional[Callable[[Dict[str, Any], Optional[int]], bool]] = None,
    snapshot_guard: Any = None,
    user_mode: int = USER_MODE,
) -> Dict[str, Any]:
    """Accumulate per-user byte deltas reported by node agents / relay-meter."""
    if not isinstance(updates, list):
        raise ValueError('updates must be a list')
    if (load_fn is None or save_fn is None or locked_fn is None
            or monthly_reset_fn is None or snapshot_guard is None):
        import users as _users
        load_fn = load_fn or _users.load
        save_fn = save_fn or _users.save
        locked_fn = locked_fn or _users.locked
        monthly_reset_fn = monthly_reset_fn or _users.monthly_reset
        if snapshot_guard is None:
            snapshot_guard = _users._SNAPSHOT_GUARD

    now = int(now or time.time())
    accepted, skipped = 0, []
    lines: List[str] = []
    valid_updates: List[Dict[str, Any]] = []
    duplicate = False
    outbox_batch_id: Optional[str] = None
    outbox_enabled = False
    if batch_id:
        batch_id = str(batch_id)
        if len(updates) > max_updates:
            raise ValueError(f'updates exceeds {max_updates} for a batch_id; shard it')
        if os.environ.get('SHARE_USAGE_OUTBOX') == '1':
            try:
                import usage_outbox
                outbox_enabled = usage_outbox.should_enqueue_node(path.parent, node)
            except Exception:
                outbox_enabled = False

    pending_records: List[Dict[str, Any]] = []
    with locked_fn(path):
        records = load_fn(path)
        bpath = batches_file(path) if batch_id else None
        batches = _load_batches(bpath) if bpath is not None else {}
        bkey = _batch_key(batch_id) if batch_id else None
        if batch_id and (bkey in batches or batch_id in batches):
            duplicate = True
        if not duplicate:
            by_name = {str(r.get('username', '')).lower(): r for r in records}
            changed = False
            for u in updates[:max_updates]:
                if not isinstance(u, dict):
                    continue
                name = str(u.get('user', '')).strip().lower()
                up = _byte_count(u, 'up')
                down = _byte_count(u, 'down')
                if up is None or down is None:
                    skipped.append({'user': name, 'reason': 'invalid'})
                    continue
                valid_updates.append({'user': name, 'up': up, 'down': down})
                pending_records.append({
                    'user': name, 'node': node, 'up': up, 'down': down, 'at': now,
                })
                rec = by_name.get(name)
                if rec is None:
                    skipped.append({'user': name, 'reason': 'unknown'})
                    continue
                monthly_reset_fn(rec, now)
                rec['used_bytes'] = int(rec.get('used_bytes', 0) or 0) + up + down
                accepted += 1
                changed = True
            if bpath is not None:
                batches[bkey] = now
                # Crash safety: persist batch id BEFORE user counters.
                _save_batches(bpath, batches, now, ttl=batch_ttl, budget=batch_budget)
            if changed:
                snapshot_guard.skip = True
                try:
                    save_fn(path, records)
                finally:
                    snapshot_guard.skip = False
    if duplicate:
        return {'accepted': 0, 'skipped': [], 'duplicate': True}
    if outbox_enabled and batch_id and valid_updates:
        try:
            import usage_outbox
            outbox_batch_id = usage_outbox.deterministic_batch_id(
                node, valid_updates, batch_id)
        except Exception:
            outbox_batch_id = None
    for record in pending_records:
        if outbox_batch_id:
            record['batch_id'] = outbox_batch_id
        lines.append(json.dumps(record, ensure_ascii=False))
    _append_ingest_log(path.parent / 'traffic-ingest.log', lines)
    if valid_updates:
        _record_daily_usage(
            path.parent / 'usage-daily.json',
            now,
            valid_updates,
            keep_days=keep_days,
            mode=user_mode,
            locked_fn=locked_fn,
        )
        # The local quota write and JSONL append above are authoritative.  The
        # optional outbox is deliberately best-effort and cannot turn a 200
        # ingest into a failure when pool is unavailable.
        if outbox_enabled and batch_id:
            try:
                import usage_outbox
                usage_outbox.enqueue_after_ingest(
                    path.parent, node, valid_updates, batch_id, now=now)
            except Exception as exc:  # noqa: BLE001 - telemetry must not block ingest
                sys.stderr.write(f'mango-share WARN usage outbox hook failed: {exc!r}\n')
    return {'accepted': accepted, 'skipped': skipped}
