"""Per-user traffic breakdown for the dashboard / usage API.

Sources: (1) traffic-ingest.log and its rotated siblings (append-only JSON
lines written by add_usage: {"user","node","up","down","at"}), and (2)
usage-daily.json — the durable per-day sink add_usage folds every batch into,
which covers windows beyond the log family's ~32h retention (log days always
win; the store only backfills uncovered days).
"""
from __future__ import annotations

import datetime
import json
import re
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

import store_io

_CACHE_TTL = 2.0
_MAX_WINDOW_DAYS = 90
_TS_MIN, _TS_MAX = 0, 4102444800

_CACHE: Dict[str, Any] = {'key': None, 'frames': {}, 'at': 0.0}
_CACHE_LOCK = threading.Lock()
_DAILY_CACHE = store_io.MtimeCache()


def clamp_days(days: Any, default: int = 14) -> int:
    try:
        d = int(str(days).strip() or default)
    except (TypeError, ValueError):
        return default
    return max(1, min(d, _MAX_WINDOW_DAYS))


def _day(ts: int) -> str:
    return time.strftime('%Y-%m-%d', time.localtime(ts))


def _log_family(path: Path) -> List[Path]:
    """Live log + its rotated siblings, oldest first, live file last."""
    live = Path(path)
    fam = {live}
    try:
        pat = re.compile(re.escape(live.name) + r'\.\d{8}-\d{6}$')
        fam.update(p for p in live.parent.iterdir()
                   if p.is_file() and pat.match(p.name))
    except OSError:
        pass
    return sorted(fam, key=lambda p: (p == live, p.name))


def _parse_log(path: Path) -> List[dict]:
    try:
        raw = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _load_frames(paths: List[Path]) -> Dict[str, dict]:
    stat_key = []
    for p in paths:
        try:
            st = p.stat()
            stat_key.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            stat_key.append((str(p), -1, -1))
    key = tuple(stat_key)
    now = time.time()
    with _CACHE_LOCK:
        if (_CACHE.get('key') == key
                and now - _CACHE.get('at', 0.0) < _CACHE_TTL):
            return _CACHE['frames']
    frames: Dict[str, dict] = {}
    for p in paths:
        for rec in _parse_log(p):
            user = str(rec.get('user') or '').strip().lower()
            if not user:
                continue
            try:
                up = max(0, int(rec.get('up') or 0))
                down = max(0, int(rec.get('down') or 0))
                at = int(float(rec.get('at') or 0))
            except (TypeError, ValueError, OverflowError):
                continue
            if (up <= 0 and down <= 0) or not (_TS_MIN <= at <= _TS_MAX):
                continue
            node = str(rec.get('node') or 'unknown')
            day = _day(at)
            fr = frames.setdefault(user, {'daily': defaultdict(lambda: [0, 0]),
                                          'by_node': defaultdict(lambda: [0, 0])})
            if up:
                fr['daily'][day][0] += up
                fr['by_node'][f'{day}|{node}'][0] += up
            if down:
                fr['daily'][day][1] += down
                fr['by_node'][f'{day}|{node}'][1] += down
    with _CACHE_LOCK:
        _CACHE['key'] = key
        _CACHE['frames'] = frames
        _CACHE['at'] = now
    return frames


def _parse_daily_store(daily_path: Path) -> Dict[str, Dict[str, List[int]]]:
    try:
        raw = json.loads(daily_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, List[int]]] = {}
    for day, users in raw.items():
        if not isinstance(users, dict):
            continue
        bucket: Dict[str, List[int]] = {}
        for name, pair in users.items():
            if (isinstance(pair, list) and len(pair) == 2
                    and all(isinstance(x, int) and x >= 0 for x in pair)):
                bucket[str(name).strip().lower()] = [pair[0], pair[1]]
        if bucket:
            out[str(day)] = bucket
    return out


def _load_daily_store(path: Path) -> Dict[str, Dict[str, List[int]]]:
    daily_path = path.parent / 'usage-daily.json'
    return _DAILY_CACHE.get_or_load(daily_path, _parse_daily_store, default=dict)


def usage_detail(path: Path, username: str, days: int = 14,
                 now: int | None = None) -> Dict[str, Any]:
    """Daily + per-node breakdown for one user over the last `days` days."""
    now = int(now or time.time())
    days = clamp_days(days)
    base_day = datetime.date.fromtimestamp(now)
    day_keys = [(base_day - datetime.timedelta(days=i)).isoformat()
                for i in range(days - 1, -1, -1)]
    window = set(day_keys)
    fr = _load_frames(_log_family(path)).get(username.strip().lower())
    daily_store = _load_daily_store(path)
    log_days = set(fr['daily']) if fr else set()
    earliest_log_day = min(log_days) if log_days else None
    daily_out = []
    total_up = total_down = 0
    user_key = username.strip().lower()
    for k in day_keys:
        if fr and k in fr['daily']:
            up, down = fr['daily'][k]
        else:
            pair = daily_store.get(k, {}).get(user_key)
            covered = (not log_days
                       or (earliest_log_day is not None and k < earliest_log_day))
            if pair and covered:
                up, down = pair
            else:
                up, down = 0, 0
        daily_out.append({'date': k, 'up': up, 'down': down})
        total_up += up
        total_down += down
    agg: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    if fr:
        for key, (up, down) in fr['by_node'].items():
            day, node = key.split('|', 1)
            if day not in window:
                continue
            agg[node][0] += up
            agg[node][1] += down
    by_node = sorted(
        ({'node': n, 'up': v[0], 'down': v[1]} for n, v in agg.items()),
        key=lambda r: -(r['up'] + r['down']))
    return {'daily': daily_out,
            'by_node': by_node[:20],
            'total': {'up': total_up, 'down': total_down},
            'days': days}
