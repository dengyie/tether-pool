#!/usr/bin/env python3
"""Self-maintained node pool: available / suspect / dead.

Every node of the gateway's client export is tracked with a small state
machine, probed through the gateway controller (same relay chains the
gateway uses, so a verdict here == "works through our clash"):

    alive    probed every 10 min; 3 consecutive failures  -> suspect
    suspect  probed every 30 min; 2 consecutive successes -> alive
                                  10 consecutive failures -> dead
    dead     probed once a day;   1 success               -> suspect
    unmanaged  in the export but not loaded by the gateway (e.g. IPv6-only
               nodes the IPv4-only gateway host cannot dial): never probed,
               never dropped.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

import store_io

ALIVE, SUSPECT, DEAD, UNMANAGED = 'alive', 'suspect', 'dead', 'unmanaged'
STATUSES = (ALIVE, SUSPECT, DEAD, UNMANAGED)

OK, FAIL, ERROR = 'ok', 'fail', 'error'

INTERVAL = {ALIVE: 600, SUSPECT: 1800, DEAD: 86400}
ERROR_RETRY = 120
ALIVE_FAILS_TO_SUSPECT = 3
SUSPECT_FAILS_TO_DEAD = 10
SUSPECT_OKS_TO_ALIVE = 2
CANARIES = 3
EVENTS_KEEP = 200
_HEALTH_EVENT_QUEUE_SIZE = 200
_HEALTH_EVENT_MAX_BATCH = 100
_HEALTH_EVENT_TIMEOUT = 2.0

_HEALTH_QUEUE_LOCK = threading.Lock()
_HEALTH_QUEUE: Optional[queue.Queue] = None
_HEALTH_WORKER_STARTED = False

ProbeFn = Callable[[str], Tuple[str, Optional[int]]]


def _health_events_config(env: Optional[Mapping[str, str]] = None) -> Optional[Tuple[str, str]]:
    """Return (api_base, token) when opt-in Share health event pushing is configured."""
    source = os.environ if env is None else env
    if (source.get('SHARE_HEALTH_EVENTS_PUSH') or '0').strip() != '1':
        return None
    api_base = (source.get('SHARE_BACKBONE_API_BASE') or '').strip().rstrip('/')
    if not api_base:
        return None
    token = (
        source.get('SHARE_POOL_TOKEN')
        or source.get('SHARE_BACKBONE_TOKEN')
        or ''
    ).strip()
    return api_base, token


def _sanitize_health_event(raw: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    name = str(raw.get('name') or '').strip()[:128]
    status = str(raw.get('status') or '').strip()[:32]
    if not name or not status:
        return None
    ev: Dict[str, Any] = {
        'name': name,
        'source': 'share',
        'status': status,
    }
    at = raw.get('at')
    if at is not None and str(at).strip():
        ev['at'] = str(at).strip()[:64]
    latency = raw.get('latency_ms')
    if isinstance(latency, (int, float)) and not isinstance(latency, bool) and latency >= 0:
        ev['latency_ms'] = round(float(latency), 1)
    reason = raw.get('reason')
    if reason is not None and str(reason).strip():
        ev['reason'] = str(reason).strip()[:256]
    return ev


def _push_health_events(
    events: Iterable[Mapping[str, Any]],
    *,
    api_base: str,
    token: str = '',
    timeout: float = _HEALTH_EVENT_TIMEOUT,
    urlopen=urllib.request.urlopen,
) -> bool:
    """Best-effort POST /v1/health-events batch; never raises."""
    clean = [item for raw in events if isinstance(raw, Mapping) for item in [_sanitize_health_event(raw)] if item]
    if not clean or not api_base:
        return True
    url = f"{api_base.rstrip('/')}/v1/health-events"
    headers: Dict[str, str] = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    ok_all = True
    for i in range(0, len(clean), _HEALTH_EVENT_MAX_BATCH):
        batch = clean[i:i + _HEALTH_EVENT_MAX_BATCH]
        body = json.dumps({'events': batch}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        req = urllib.request.Request(url, data=body, headers=headers, method='POST')
        try:
            with urlopen(req, timeout=float(timeout)) as resp:
                resp.read(4096)
        except Exception:
            ok_all = False
    return ok_all


def _health_worker_loop() -> None:
    while True:
        q = _HEALTH_QUEUE
        if q is None:
            return
        first = q.get()
        batch: List[Dict[str, Any]] = [first]
        count = 1
        while len(batch) < _HEALTH_EVENT_MAX_BATCH:
            try:
                batch.append(q.get_nowait())
                count += 1
            except queue.Empty:
                break
        try:
            cfg = _health_events_config()
            if cfg is not None:
                _push_health_events(batch, api_base=cfg[0], token=cfg[1])
        except Exception:
            pass
        finally:
            for _ in range(count):
                q.task_done()


def _ensure_health_worker() -> Optional[queue.Queue]:
    global _HEALTH_QUEUE, _HEALTH_WORKER_STARTED
    if _health_events_config() is None:
        return None
    with _HEALTH_QUEUE_LOCK:
        if _health_events_config() is None:
            return None
        if _HEALTH_QUEUE is None:
            _HEALTH_QUEUE = queue.Queue(maxsize=_HEALTH_EVENT_QUEUE_SIZE)
        if not _HEALTH_WORKER_STARTED:
            threading.Thread(
                target=_health_worker_loop,
                name='share-health-events',
                daemon=True,
            ).start()
            _HEALTH_WORKER_STARTED = True
        return _HEALTH_QUEUE


def enqueue_health_events(events: Iterable[Mapping[str, Any]]) -> int:
    """Enqueue Share node health transitions without blocking or raising."""
    q = _ensure_health_worker()
    if q is None:
        return 0
    enqueued = 0
    for raw in events:
        if not isinstance(raw, Mapping):
            continue
        ev = _sanitize_health_event(raw)
        if ev is None:
            continue
        try:
            q.put_nowait(ev)
            enqueued += 1
        except queue.Full:
            break
    return enqueued


def new_record(now: float) -> dict:
    return {'status': SUSPECT, 'probed': False, 'fails': 0, 'oks': 0,
            'delay': None, 'last_ok': None, 'last_probe': None,
            'since': now, 'next_due': now}


def apply_outcome(rec: dict, outcome: str, delay: Optional[int],
                  now: float) -> Optional[Tuple[str, str]]:
    """Advance one record; returns (old, new) on a status change."""
    old = rec['status']
    if outcome == ERROR:
        rec['next_due'] = now + ERROR_RETRY
        return None
    first = not rec.get('probed')
    rec['probed'] = True
    rec['last_probe'] = now
    new = old
    if outcome == OK:
        rec['fails'] = 0
        rec['oks'] = int(rec.get('oks') or 0) + 1
        rec['delay'] = delay
        rec['last_ok'] = now
        if first:
            new = ALIVE
        elif old == DEAD:
            new = SUSPECT
        elif old == SUSPECT and rec['oks'] >= SUSPECT_OKS_TO_ALIVE:
            new = ALIVE
    else:
        rec['oks'] = 0
        rec['fails'] = int(rec.get('fails') or 0) + 1
        if first:
            new = SUSPECT
        elif old == ALIVE and rec['fails'] >= ALIVE_FAILS_TO_SUSPECT:
            new = SUSPECT
        elif old == SUSPECT and rec['fails'] >= SUSPECT_FAILS_TO_DEAD:
            new = DEAD
    if new != old:
        rec['status'] = new
        rec['since'] = now
        if not (first and new == SUSPECT):
            rec['fails'] = 0
        if new != ALIVE and outcome == OK:
            rec['oks'] = 1
    rec['next_due'] = now + INTERVAL[rec['status']]
    return (old, new) if new != old else None


def _atomic_write(path: Path, text: str) -> None:
    store_io.atomic_write_text(
        path, text, mode=0o640, preserve_owner=True, fsync=True, prefix='.pool-')


class NodePool:
    """Thread-safe pool persisted to `path`; the dead list is mirrored to
    `dead_path` ({"nodes": [...]}) only when it changes."""

    def __init__(self, path: Path, dead_path: Path) -> None:
        self.path = Path(path)
        self.dead_path = Path(dead_path)
        self.lock = threading.Lock()
        self.nodes: Dict[str, dict] = {}
        self.events: List[dict] = []
        self.last_round: Optional[float] = None
        self.last_error = ''
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        nodes = data.get('nodes')
        if isinstance(nodes, dict):
            self.nodes = {str(k): v for k, v in nodes.items()
                          if isinstance(v, dict) and v.get('status') in STATUSES}
        ev = data.get('events')
        if isinstance(ev, list):
            self.events = ev[-EVENTS_KEEP:]
        if isinstance(data.get('last_round'), (int, float)):
            self.last_round = float(data['last_round'])

    def _save_locked(self) -> None:
        _atomic_write(self.path, json.dumps(
            {'version': 1, 'last_round': self.last_round,
             'nodes': self.nodes, 'events': self.events[-EVENTS_KEEP:]},
            ensure_ascii=False, indent=1) + '\n')
        dead = sorted(n for n, r in self.nodes.items() if r['status'] == DEAD)
        try:
            current = json.loads(self.dead_path.read_text(encoding='utf-8')).get('nodes')
        except (OSError, ValueError, AttributeError):
            current = None
        if current != dead:
            _atomic_write(self.dead_path,
                          json.dumps({'nodes': dead}, ensure_ascii=False, indent=1) + '\n')

    def save(self) -> None:
        with self.lock:
            self._save_locked()

    def sync(self, names: Iterable[str], managed: Optional[set],
             now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        names = list(dict.fromkeys(names))
        with self.lock:
            for gone in set(self.nodes) - set(names):
                del self.nodes[gone]
            for n in names:
                rec = self.nodes.get(n)
                if rec is None:
                    rec = self.nodes[n] = new_record(now)
                if managed is None:
                    continue
                if n not in managed:
                    if rec['status'] != UNMANAGED:
                        self.nodes[n] = dict(new_record(now), status=UNMANAGED)
                elif rec['status'] == UNMANAGED:
                    self.nodes[n] = new_record(now)

    def due(self, now: float, limit: int) -> List[str]:
        with self.lock:
            rows = [(r['next_due'], n) for n, r in self.nodes.items()
                    if r['status'] != UNMANAGED and r['next_due'] <= now]
        rows.sort()
        return [n for _, n in rows[:limit]]

    def _canaries(self, exclude: set) -> List[str]:
        with self.lock:
            rows = [(r.get('delay') or 1 << 30, n) for n, r in self.nodes.items()
                    if r['status'] == ALIVE and n not in exclude]
        rows.sort()
        return [n for _, n in rows[:CANARIES]]

    def run_round(self, probe: ProbeFn, *, now: Optional[float] = None,
                  limit: int = 40, workers: int = 4) -> List[Tuple[str, str, str]]:
        """Probe every due node (up to `limit`), apply the breaker, persist."""
        now = time.time() if now is None else now
        names = self.due(now, limit)
        if not names:
            return []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = dict(zip(names, pool.map(probe, names)))
        outcomes = [o for o, _ in results.values()]
        breaker_tripped = False
        if FAIL in outcomes and OK not in outcomes:
            canaries = self._canaries(set(names))
            if canaries:
                with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                    checks = list(pool.map(probe, canaries))
                if not any(o == OK for o, _ in checks):
                    results = {n: ((ERROR, None) if o == FAIL else (o, d))
                               for n, (o, d) in results.items()}
                    breaker_tripped = True
            else:
                with self.lock:
                    alive_in_batch = sum(
                        1 for n in names
                        if self.nodes.get(n, {}).get('status') == ALIVE
                        and results.get(n, (None, None))[0] == FAIL)
                if alive_in_batch >= CANARIES:
                    results = {n: ((ERROR, None) if o == FAIL else (o, d))
                               for n, (o, d) in results.items()}
                    breaker_tripped = True
        changes: List[Tuple[str, str, str]] = []
        pending_events: List[Dict[str, Any]] = []
        at_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
        with self.lock:
            if breaker_tripped:
                self.last_error = 'probe breaker: canaries unreachable'
            for n, (outcome, delay) in results.items():
                rec = self.nodes.get(n)
                if rec is None:
                    continue
                ch = apply_outcome(rec, outcome, delay, now)
                if ch:
                    changes.append((n, ch[0], ch[1]))
                    self.events.append({'ts': now, 'name': n,
                                        'from': ch[0], 'to': ch[1]})
                    ev: Dict[str, Any] = {
                        'name': str(n),
                        'source': 'share',
                        'status': str(ch[1]),
                        'at': at_iso,
                        'reason': f'{ch[0]}->{ch[1]}',
                    }
                    if delay is not None and isinstance(delay, (int, float)) and delay >= 0:
                        ev['latency_ms'] = round(float(delay), 1)
                    pending_events.append(ev)
            self.events = self.events[-EVENTS_KEEP:]
            if any(o != ERROR for o, _ in results.values()):
                self.last_round = now
                self.last_error = ''
            self._save_locked()
        if pending_events:
            try:
                enqueue_health_events(pending_events)
            except Exception:
                pass
        return changes

    def snapshot(self) -> Dict[str, dict]:
        with self.lock:
            return {n: dict(r) for n, r in self.nodes.items()}

    def dead_names(self) -> List[str]:
        with self.lock:
            return sorted(n for n, r in self.nodes.items() if r['status'] == DEAD)

    def counts(self) -> Dict[str, int]:
        out = {s: 0 for s in STATUSES}
        with self.lock:
            for r in self.nodes.values():
                out[r['status']] += 1
        return out
