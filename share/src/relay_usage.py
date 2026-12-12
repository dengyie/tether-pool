"""tebi relay traffic meter: mihomo /connections -> mango-share /ingest/traffic.

All non-self-built (airport) nodes are chained through a single per-user
authenticated listener on the gateway (dialer-proxy overlay). Every client
connection therefore enters mihomo with metadata.inboundUser = the
subscriber's username, which this worker aggregates into byte deltas and
reports to the site's /ingest/traffic endpoint with idempotent batch_ids.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, Optional

import store_io

BASE_INTERVAL = 10.0
BURST_INTERVAL = 0.3
BURST_HOLD_SECONDS = 30.0
FLUSH_INTERVAL = 10.0
FLUSH_BYTES_THRESHOLD = 50 * 1024 * 1024
_LOG_ERROR_COOLDOWN = 300.0


def merge_updates(dst: Dict[str, dict], src: Dict[str, dict]) -> None:
    """Fold per-user {up, down} deltas from `src` into `dst` in place."""
    for user, v in src.items():
        slot = dst.setdefault(user, {'up': 0, 'down': 0})
        slot['up'] += int(v.get('up', 0))
        slot['down'] += int(v.get('down', 0))


def _state_sig(state: Dict[str, tuple]) -> Dict[str, tuple]:
    return {cid: (int(v[0]), int(v[1])) for cid, v in state.items()}


def next_interval(saw_relay_ts: float, now: float) -> float:
    """Burst while relay connections were seen within the hold window."""
    if saw_relay_ts and now - saw_relay_ts < BURST_HOLD_SECONDS:
        return BURST_INTERVAL
    return BASE_INTERVAL


def read_secret(path: Path) -> str:
    return path.read_text(encoding='utf-8').strip()


def controller_connections(api_base: str, secret: str, timeout: int = 20) -> list:
    req = urllib.request.Request(
        api_base.rstrip('/') + '/connections',
        headers={'Authorization': 'Bearer ' + secret},
        method='GET')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    conns = data.get('connections')
    return conns if isinstance(conns, list) else []


def apply_deltas(prev: Dict[str, tuple], conns: list, inbound_name: str,
                 stale_after: int) -> tuple:
    """Compute per-user byte deltas from the connection snapshot.

    Returns ({user: {'up','down'}}, new_state). `prev` maps connection id ->
    (upload, download, last_seen_ts).
    """
    now = int(time.time())
    out: Dict[str, dict] = {}
    state: Dict[str, tuple] = {}
    for c in conns:
        if not isinstance(c, dict):
            continue
        meta = c.get('metadata') or {}
        if str(meta.get('inboundName') or '') != inbound_name:
            continue
        user = str(meta.get('inboundUser') or '').strip().lower()
        if not user:
            continue
        try:
            cid = str(c['id'])
            up = max(0, int(c.get('upload') or 0))
            down = max(0, int(c.get('download') or 0))
        except (KeyError, TypeError, ValueError):
            continue
        old = prev.get(cid)
        du = dd = 0
        if old is not None:
            du = max(0, up - int(old[0]))
            dd = max(0, down - int(old[1]))
        state[cid] = (up, down, now)
        if du or dd:
            slot = out.setdefault(user, {'up': 0, 'down': 0})
            slot['up'] += du
            slot['down'] += dd
    for cid, (u, d, seen) in prev.items():
        if cid not in state and now - int(seen) <= stale_after:
            state[cid] = (u, d, int(seen))
    return out, state


def post_ingest(url: str, node: str, token: str, updates: dict,
                timeout: int = 20, batch_id: Optional[str] = None) -> dict:
    if not updates:
        return {'ok': True, 'accepted': 0}
    payload = {
        'node': node,
        'updates': [{'user': u, 'up': v['up'], 'down': v['down']}
                    for u, v in sorted(updates.items())],
    }
    if batch_id:
        payload['batch_id'] = batch_id
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url, data=body, method='POST',
        headers={'Authorization': 'Bearer ' + token,
                 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def load_state(path: Path) -> Dict[str, tuple]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, tuple] = {}
    for cid, v in data.items():
        if isinstance(v, list) and len(v) == 3:
            try:
                out[str(cid)] = (int(v[0]), int(v[1]), int(v[2]))
            except (TypeError, ValueError):
                pass
    return out


def save_state(path: Path, state: Dict[str, tuple]) -> None:
    store_io.atomic_write_text(
        path,
        json.dumps(state, ensure_ascii=False),
        mode=0o640,
        preserve_owner=True,
        fsync=True,
        prefix='.relay-state-',
    )


def run_tick(cfg: dict, prev_state: Dict[str, tuple]) -> tuple[bool, Dict[str, tuple]]:
    """Execute one sampling tick against an in-memory watermark table.

    Returns (saw_relay, new_state). The caller holds `new_state` in memory so a
    disk-full / EDQUOT error on save_state() cannot rewind the watermark and
    cause unbounded duplicate POST amplification.
    """
    api = cfg['api']
    secret = read_secret(Path(cfg['secret_file']))
    token = read_secret(Path(cfg['token_file']))
    conns = controller_connections(api, secret, timeout=cfg['timeout'])
    updates, state = apply_deltas(
        prev_state, conns, cfg['inbound_name'], stale_after=cfg['stale_after'])
    if updates:
        batch_id = str(uuid.uuid4())
        result = post_ingest(cfg['ingest_url'], cfg['node'], token,
                             updates, timeout=cfg['timeout'], batch_id=batch_id)
        sys.stderr.write('relay-meter %s report users=%d result=%s\n' % (
            time.strftime('%F %T'), len(updates), json.dumps(result)))
    saw_relay = any(
        str((c.get('metadata') or {}).get('inboundName') or '') == cfg['inbound_name']
        and str((c.get('metadata') or {}).get('inboundUser') or '').strip()
        for c in conns if isinstance(c, dict))
    return saw_relay, state


def run_once(cfg: dict) -> bool:
    """One sampling tick (stateless CLI / test entrypoint)."""
    path = Path(cfg['state_file'])
    prev = load_state(path)
    saw_relay, state = run_tick(cfg, prev)
    save_state(path, state)
    return saw_relay


def config_from_env() -> dict:
    return {
        'api': os.environ.get('RELAY_API', 'http://127.0.0.1:9090'),
        'secret_file': os.environ['RELAY_CONTROLLER_SECRET'],
        'token_file': os.environ['RELAY_NODE_TOKEN_FILE'],
        'ingest_url': os.environ.get(
            'RELAY_INGEST_URL', 'http://127.0.0.1:2054/ingest/traffic'),
        'node': os.environ.get('RELAY_NODE_NAME', 'tebi-relay'),
        'inbound_name': os.environ.get('RELAY_INBOUND_NAME', 'MANGO-RELAY'),
        'state_file': os.environ['RELAY_STATE_FILE'],
        'timeout': int(os.environ.get('RELAY_TIMEOUT', '20')),
        'stale_after': int(os.environ.get('RELAY_STALE_AFTER', '60')),
        'flush_interval': max(1.0, float(os.environ.get('RELAY_FLUSH_INTERVAL', str(FLUSH_INTERVAL)))),
    }


def _rate_log(last_err: tuple, prefix: str, exc: BaseException, now: float) -> tuple:
    msg = repr(exc)
    if msg != last_err[0] or now - last_err[1] >= _LOG_ERROR_COOLDOWN:
        sys.stderr.write('%s: %s\n' % (prefix, msg))
        return (msg, now)
    return last_err


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--once', action='store_true', help='one sampling tick')
    ap.add_argument('--interval', type=float, default=BASE_INTERVAL,
                    metavar='SEC',
                    help='idle polling interval (default 10s; bursts go '
                         'faster automatically while relay conns are live)')
    args = ap.parse_args()
    cfg = config_from_env()
    if args.once:
        run_once(cfg)
        return 0
    stop_requested = False

    def _on_sig(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_sig)
        except (ValueError, OSError):
            pass

    sys.stderr.write('relay-meter loop idle=%ss burst=%ss(hold %.0fs) flush=%ss -> %s '
                     'inbound=%s\n' % (
                         args.interval, BURST_INTERVAL, BURST_HOLD_SECONDS,
                         cfg['flush_interval'], cfg['ingest_url'], cfg['inbound_name']))
    state_path = Path(cfg['state_file'])
    state = load_state(state_path)
    state_sig = _state_sig(state)
    accum: Dict[str, dict] = {}
    pending = None  # (batch_id, updates)
    saw_relay_ts = 0.0
    last_flush = time.monotonic()
    last_retry = 0.0
    last_state_save = last_flush
    dirty_state = False
    last_err = ('', 0.0)
    last_save_err = ('', 0.0)
    while True:
        started = time.monotonic()
        flushed_now = False
        saw = False

        # 1. Always sample gateway connections in-memory so short-lived flows are never missed.
        try:
            secret = read_secret(Path(cfg['secret_file']))
            conns = controller_connections(cfg['api'], secret, timeout=cfg['timeout'])
            tick_updates, next_state = apply_deltas(
                state, conns, cfg['inbound_name'], stale_after=cfg['stale_after'])
            saw = any(
                str((c.get('metadata') or {}).get('inboundName') or '') == cfg['inbound_name']
                and str((c.get('metadata') or {}).get('inboundUser') or '').strip()
                for c in conns if isinstance(c, dict))
            if tick_updates:
                merge_updates(accum, tick_updates)
            next_sig = _state_sig(next_state)
            if next_sig != state_sig:
                dirty_state = True
                state_sig = next_sig
            state = next_state
            if saw:
                saw_relay_ts = started
        except Exception as exc:  # noqa: BLE001 - never let a poll failure kill the loop
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            last_err = _rate_log(last_err, 'relay-meter poll error', exc, started)

        # 2. Retry pending batch if any, OR flush accumulated batch on schedule / byte cap / idle / exit.
        now = time.monotonic()
        if pending is not None and (stop_requested or now - last_retry >= 2.0):
            batch_id, updates = pending
            try:
                token = read_secret(Path(cfg['token_file']))
                result = post_ingest(cfg['ingest_url'], cfg['node'], token,
                                     updates, timeout=cfg['timeout'], batch_id=batch_id)
                sys.stderr.write('relay-meter %s retry-ok users=%d result=%s\n' % (
                    time.strftime('%F %T'), len(updates), json.dumps(result)))
                pending = None
                flushed_now = True
                last_flush = now
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                last_retry = now
                last_err = _rate_log(last_err, 'relay-meter ingest retry error', exc, now)

        if pending is None and accum:
            total_bytes = sum(int(v.get('up', 0)) + int(v.get('down', 0)) for v in accum.values())
            should_flush = (
                stop_requested
                or not saw
                or (now - last_flush >= cfg['flush_interval'])
                or (total_bytes >= FLUSH_BYTES_THRESHOLD)
            )
            if should_flush:
                batch_id = str(uuid.uuid4())
                updates = accum
                accum = {}
                pending = (batch_id, updates)
                try:
                    token = read_secret(Path(cfg['token_file']))
                    result = post_ingest(cfg['ingest_url'], cfg['node'], token,
                                         updates, timeout=cfg['timeout'], batch_id=batch_id)
                    sys.stderr.write('relay-meter %s report users=%d result=%s\n' % (
                        time.strftime('%F %T'), len(updates), json.dumps(result)))
                    pending = None
                    flushed_now = True
                    last_flush = now
                except Exception as exc:  # noqa: BLE001
                    if isinstance(exc, urllib.error.HTTPError):
                        exc.close()
                    last_retry = now
                    last_err = _rate_log(last_err, 'relay-meter ingest error', exc, now)

        # 3. Persist watermarks only when bytes/connections changed and at flush cadence.
        if dirty_state and (stop_requested or flushed_now or now - last_state_save >= cfg['flush_interval']):
            try:
                save_state(state_path, state)
                dirty_state = False
                last_state_save = now
                last_save_err = ('', 0.0)
            except OSError as exc:
                last_save_err = _rate_log(last_save_err, 'relay-meter state save error', exc, now)

        if stop_requested:
            return 0

        now = time.monotonic()
        wait = next_interval(saw_relay_ts, now)
        if wait == BASE_INTERVAL:
            wait = args.interval
        time.sleep(max(0.05, wait - (now - started)))


if __name__ == '__main__':
    sys.exit(main())
