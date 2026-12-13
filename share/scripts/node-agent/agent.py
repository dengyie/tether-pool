#!/usr/bin/env python3
"""mango-connect node agent: sing-box v2ray_api -> mango-share ingest.

Runs on each self-hosted proxy node. Polls sing-box's V2Ray StatsService
(experimental.v2ray_api, gRPC) with reset=true, so every response IS the
delta since the last poll, and POSTs per-user byte totals to the station:

    POST <AGENT_API_BASE>/ingest/traffic
    Authorization: Bearer <node token>   (tokens.py add <name> --nodes)
    {"node": "<node-name>", "updates": [{"user": "<username>", "up": N, "down": N}],
     "batch_id": "<uuid>"}

Counters look like `user>>>alice>>>traffic>>>uplink`. Only per-user counters
are reported; unknown users are skipped server-side (audited, not errors).

Reliability (phase-2): every collected delta is first spooled atomically to
AGENT_STATE_DIR/pending-<batch_id>.json, then POSTed. A lost/flaky POST keeps
the file so a later round retries at most once per AGENT_INTERVAL (exponential
backoff, capped at AGENT_INTERVAL*8). The server deduplicates by batch_id, so
a retry that partially succeeded cannot double-count. Batches larger than
AGENT_SHARD_SIZE are sent in shards (each shard gets its own sub-id), staying
under the server's per-report cap. When the pending backlog reaches
AGENT_PENDING_MAX the agent stops resetting sing-box counters for the round,
so zero traffic is lost while the station is down - it only drains.

Dependencies on the node: `pip install grpcio` (no protobuf needed — the
QueryStats request/response wire format is hand-packed below; it is tiny and
stable: request = {pattern:string=1, reset:bool=2}, response =
repeated Stat {name:string=1, value:int64=2}).

Env:
  AGENT_NODE_NAME    identifier reported with each batch (required)
  AGENT_NODE_TOKEN   node token from the station (required)
  AGENT_API_BASE     station base URL, e.g. https://share.example.com (required)
  AGENT_SING_API     sing-box v2ray_api listen (default 127.0.0.1:10085)
  AGENT_INTERVAL     poll seconds (default 60)
  AGENT_STATE_DIR    spool dir for undelivered batches (default /var/lib/mango-node-agent)
  AGENT_PENDING_MAX  stop collecting when this many batches are queued (default 200)
  AGENT_SHARD_SIZE   max updates per POST (default 500, below the server's 1000)

Run: `AGENT_... python3 agent.py` under the provided systemd unit, or a
tmux/screen session for a quick pilot.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# grpcio is only required for the live polling loop (main/query_stats); the
# wire-format helpers below are pure stdlib and unit-testable anywhere.

STATS_METHOD = '/v2ray.core.app.stats.command.StatsService/QueryStats'
_COUNTER_RE = re.compile(r'^user>>>(?P<user>.+)>>>traffic>>>(?P<dir>uplink|downlink)$')

DEFAULT_STATE_DIR = '/var/lib/mango-node-agent'
DEFAULT_INTERVAL = 60
DEFAULT_PENDING_MAX = 200
DEFAULT_SHARD_SIZE = 500
PENDING_PREFIX = 'pending-'
POST_TIMEOUT = 15

# process-local drain backoff: consecutive failures gate the next drain
# attempt; the main loop still sleeps a plain AGENT_INTERVAL.
_DRAIN_BACKOFF = {'failures': 0, 'next_at': 0.0}


# ---------------------------------------------------------- wire format

def _write_varint(value: int) -> bytes:
    out = bytearray()
    n = int(value)
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pack_query_stats(pattern: str = '', reset: bool = True) -> bytes:
    """QueryStats{pattern:string=1, reset:bool=2} -> protobuf bytes."""
    out = bytearray()
    if pattern:
        raw = pattern.encode('utf-8')
        out += bytes([0x0A]) + _write_varint(len(raw)) + raw
    if reset:
        out += bytes([0x10, 0x01])
    return bytes(out)


def _read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    result, shift = 0, 0
    while True:
        if pos >= len(buf):
            raise ValueError('truncated varint')
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift >= 70:
            raise ValueError('varint too long')


def _parse_stat(buf: bytes) -> Tuple[str, int]:
    name, value = '', 0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field, wire = tag >> 3, tag & 0x07
        if wire == 2:
            ln, pos = _read_varint(buf, pos)
            if pos + ln > len(buf):
                raise ValueError('truncated length-delimited field')
            chunk = buf[pos:pos + ln]
            pos += ln
            if field == 1:
                name = chunk.decode('utf-8', 'replace')
        elif wire == 0:
            v, pos = _read_varint(buf, pos)
            if field == 2:
                value = v - (1 << 64) if v >= (1 << 63) else v
        elif wire == 1:
            if pos + 8 > len(buf):
                raise ValueError('truncated fixed64')
            pos += 8
        elif wire == 5:
            if pos + 4 > len(buf):
                raise ValueError('truncated fixed32')
            pos += 4
        else:
            raise ValueError(f'unsupported wire type {wire}')
    return name, value


def parse_query_stats_response(body: bytes) -> Dict[str, Tuple[int, int]]:
    """QueryStatsResponse{repeated Stat stats=1} -> {user: (up, down)}."""
    stats: Dict[str, Tuple[int, int]] = {}
    pos = 0
    while pos < len(body):
        tag, pos = _read_varint(body, pos)
        field, wire = tag >> 3, tag & 0x07
        if wire == 2:
            ln, pos = _read_varint(body, pos)
            if pos + ln > len(body):
                raise ValueError('truncated length-delimited field')
            chunk = body[pos:pos + ln]
            pos += ln
            if field == 1:
                name, value = _parse_stat(chunk)
                if value <= 0:
                    continue
                m = _COUNTER_RE.match(name)
                if not m:
                    continue  # inbound/outbound counters are not per-user
                user, direction = m.group('user'), m.group('dir')
                prev = stats.get(user, (0, 0))
                up, down = prev[0], prev[1]
                if direction == 'uplink':
                    up += value
                else:
                    down += value
                stats[user] = (up, down)
        elif wire == 0:
            _, pos = _read_varint(body, pos)
        elif wire == 1:
            if pos + 8 > len(body):
                raise ValueError('truncated fixed64')
            pos += 8
        elif wire == 5:
            if pos + 4 > len(body):
                raise ValueError('truncated fixed32')
            pos += 4
        else:
            raise ValueError(f'unsupported wire type {wire}')
    return stats


# ---------------------------------------------------------- agent loop

def query_stats(channel: Any) -> Dict[str, Tuple[int, int]]:
    import grpc  # noqa: deferred: only the live loop needs it
    stub = channel.unary_unary(
        STATS_METHOD,
        request_serializer=lambda b: b,
        response_deserializer=lambda b: b,
    )
    body = stub(pack_query_stats(reset=True), timeout=10)
    if not isinstance(body, (bytes, bytearray)):
        body = bytes(body)
    return parse_query_stats_response(bytes(body))


def post_ingest(base: str, token: str, node: str,
                updates: List[Dict[str, Any]], batch_id: Optional[str] = None,
                meta: Optional[Dict[str, Any]] = None) -> Tuple[int, str]:
    """POST one batch. Returns (accepted, error); error == '' means HTTP 200
    and a server response with ok=true. Older stations ignore the extra
    batch_id field, so this stays wire-compatible with them.

    `meta` is an optional detail sink used by the loop's summary: it is
    filled with the HTTP status and the number of server-side skipped rows.
    """
    import urllib.error
    import urllib.request
    payload: Dict[str, Any] = {'node': node, 'updates': updates}
    if batch_id:
        payload['batch_id'] = batch_id
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        base.rstrip('/') + '/ingest/traffic', data=body,
        headers={'Authorization': f'Bearer {token}',
                 'Content-Type': 'application/json',
                 'User-Agent': 'mango-connect-node-agent/2'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=POST_TIMEOUT) as resp:
            status = int(getattr(resp, 'status', 200) or 200)
            detail = resp.read(128 * 1024).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        status = int(e.code)
        try:
            detail = (e.read(256) if hasattr(e, 'read') else b'').decode('utf-8', 'replace')
        finally:
            e.close()
        if meta is not None:
            meta['status'] = status
        return 0, f'HTTP {status}: {detail[:120]}'
    except OSError as e:
        if meta is not None:
            meta['status'] = 0
        return 0, f'HTTP 0: {str(e)[:160]}'
    if meta is not None:
        meta['status'] = status
    if status != 200:
        return 0, f'HTTP {status}: {detail[:120]}'
    try:
        data = json.loads(detail)
    except ValueError:
        return 0, 'HTTP 200: invalid response body'
    if not isinstance(data, dict) or not data.get('ok'):
        return 0, f'HTTP 200: response not ok: {detail[:120]}'
    skipped = data.get('skipped')
    if meta is not None and isinstance(skipped, list):
        meta['skipped'] = int(meta.get('skipped') or 0) + len(skipped)
    try:
        return int(data.get('accepted') or 0), ''
    except (TypeError, ValueError):
        return 0, ''


def resolve_state_dir(state_dir: Optional[Any] = None) -> Path:
    return Path(state_dir) if state_dir is not None else Path(
        os.environ.get('AGENT_STATE_DIR') or DEFAULT_STATE_DIR)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def pending_files(state_dir: Optional[Any] = None) -> List[Path]:
    """Undelivered batches, in deterministic filename order (uuid ids sort
    lexically, not chronologically — order only needs to be stable)."""
    try:
        return sorted((p for p in resolve_state_dir(state_dir).glob(
            PENDING_PREFIX + '*.json') if p.is_file()), key=lambda p: p.name)
    except OSError:
        return []


def write_pending(state_dir: Any, node: str, updates: List[Dict[str, Any]],
                  batch_id: str, created: Optional[float] = None) -> Path:
    """Atomically spool one collected delta before any reset is reported.
    Raises OSError on failure so the caller can fall back to a direct POST."""
    directory = resolve_state_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    record = {'node': node, 'updates': updates, 'batch_id': batch_id,
              'created': int(created if created is not None else time.time())}
    payload = json.dumps(record, ensure_ascii=False).encode('utf-8')
    final = directory / f'{PENDING_PREFIX}{batch_id}.json'
    fd, tmp_name = tempfile.mkstemp(prefix='.pending-', suffix='.json.tmp',
                                    dir=str(directory))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return final


def load_pending(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('updates'), list):
        return None
    return data


def send_updates(base: str, token: str, node: str,
                 updates: List[Dict[str, Any]], batch_id: str,
                 shard_size: int, meta: Optional[Dict[str, Any]] = None) -> Tuple[int, str]:
    """POST a spooled batch in shards; the pending file is deleted by the
    caller only when every shard succeeded. Retrying a partly sent batch is
    safe: each shard keeps a stable id and the server deduplicates it."""
    if not updates:
        return 0, ''
    size = max(1, int(shard_size))
    shards = [updates[i:i + size] for i in range(0, len(updates), size)]
    total = 0
    for i, shard in enumerate(shards):
        shard_id = f'{batch_id}-{i}' if len(shards) > 1 else batch_id
        accepted, err = post_ingest(base, token, node, shard,
                                    batch_id=shard_id, meta=meta)
        if err:
            return total, err
        total += accepted
    return total, ''


def drain_pending(base: str, token: str, node: str,
                  state_dir: Optional[Any] = None,
                  shard_size: Optional[int] = None,
                  now: Optional[float] = None) -> Dict[str, Any]:
    """Try every pending file once, in filename order; keep failures."""
    size = shard_size if shard_size is not None else _env_int(
        'AGENT_SHARD_SIZE', DEFAULT_SHARD_SIZE)
    summary: Dict[str, Any] = {'files': 0, 'sent': 0, 'failed': 0,
                               'quarantined': 0, 'accepted': 0, 'skipped': 0,
                               'http': [], 'error': ''}
    for path in pending_files(state_dir):
        summary['files'] += 1
        data = load_pending(path)
        if data is None:
            # Quarantine, never wedge: a corrupt file would otherwise block
            # this drain forever at the same path, the backlog never clears
            # and collection is eventually gated off entirely.
            summary['failed'] += 1
            summary['quarantined'] += 1
            summary['error'] = f'corrupt pending file {path.name}; quarantined'
            try:
                path.rename(path.with_name(
                    path.name.replace(PENDING_PREFIX, 'corrupt-', 1)))
            except OSError as e:
                summary['error'] += f' (quarantine failed: {e})'
            continue
        batch_id = str(data.get('batch_id') or
                       path.name[len(PENDING_PREFIX):-len('.json')])
        node_name = str(data.get('node') or node)
        meta: Dict[str, Any] = {}
        accepted, err = send_updates(base, token, node_name, data['updates'],
                                     batch_id, size, meta=meta)
        if meta.get('status') is not None:
            summary['http'].append(meta['status'])
        if meta.get('skipped'):
            summary['skipped'] += int(meta['skipped'])
        if err:
            summary['failed'] += 1
            summary['error'] = err
            if meta.get('status') in (400, 413):
                # Permanent client rejection (malformed/oversized): quarantine rather than wedging.
                summary['quarantined'] += 1
                try:
                    path.rename(path.with_name(
                        path.name.replace(PENDING_PREFIX, 'rejected-', 1)))
                except OSError:
                    pass
                continue
            break
        try:
            path.unlink()
        except OSError as e:
            summary['failed'] += 1
            summary['error'] = f'cannot remove {path.name}: {e}'
            break
        summary['sent'] += 1
        summary['accepted'] += accepted
    summary['ok'] = summary['failed'] == 0
    return summary


def _backoff_ready(now: float) -> bool:
    return now >= _DRAIN_BACKOFF['next_at']


def _record_backoff(ok: bool, now: float, interval: int) -> None:
    if ok:
        _DRAIN_BACKOFF.update(failures=0, next_at=0.0)
        return
    _DRAIN_BACKOFF['failures'] += 1
    step = min(_DRAIN_BACKOFF['failures'] - 1, 3)  # cap at interval*8
    _DRAIN_BACKOFF['next_at'] = now + max(1, interval) * (2 ** step)


def run_cycle(channel: Any, base: str, token: str, node: str,
              *, state_dir: Optional[Any] = None, interval: Optional[int] = None,
              pending_max: Optional[int] = None, shard_size: Optional[int] = None,
              now: Optional[float] = None) -> Dict[str, Any]:
    """One poll: drain first, then collect unless the backlog is full."""
    now = time.time() if now is None else float(now)
    state_dir = resolve_state_dir(state_dir)
    interval = interval if interval is not None else _env_int(
        'AGENT_INTERVAL', DEFAULT_INTERVAL)
    pending_max = pending_max if pending_max is not None else _env_int(
        'AGENT_PENDING_MAX', DEFAULT_PENDING_MAX)
    size = shard_size if shard_size is not None else _env_int(
        'AGENT_SHARD_SIZE', DEFAULT_SHARD_SIZE)
    result: Dict[str, Any] = {'drained': 0, 'accepted': 0, 'skipped': 0,
                              'failed': 0, 'posted': 0, 'http': [],
                              'backlog': 0, 'collected': 0,
                              'deferred': False, 'skipped_collect': False,
                              'error': ''}
    if not _backoff_ready(now):
        result['deferred'] = True
    else:
        drain = drain_pending(base, token, node, state_dir, size, now=now)
        result['drained'] = drain['sent']
        result['accepted'] += drain['accepted']
        result['skipped'] += int(drain.get('skipped') or 0)
        result['failed'] += drain['failed']
        result['http'].extend(drain['http'])
        if drain['error']:
            result['error'] = drain['error']
        transient_fail = drain['failed'] > drain.get('quarantined', 0)
        _record_backoff(not transient_fail, now, interval)

    backlog = len(pending_files(state_dir))
    result['backlog'] = backlog
    if backlog >= max(1, pending_max):
        result['skipped_collect'] = True  # no QueryStats / no reset: no data lost
        return result

    stats = query_stats(channel)
    updates = [{'user': u, 'up': up, 'down': down}
               for u, (up, down) in stats.items() if up or down]
    result['collected'] = len(updates)
    if not updates:
        return result

    batch_id = str(uuid.uuid4())
    meta: Dict[str, Any] = {}
    try:
        spool = write_pending(state_dir, node, updates, batch_id, created=now)
    except OSError as e:
        print(f'node-agent: spool failed ({e}); reporting directly', flush=True)
        accepted, err = send_updates(base, token, node, updates,
                                     batch_id, size, meta=meta)
        result['posted'] += accepted
        result['accepted'] += accepted
        if meta.get('status') is not None:
            result['http'].append(meta['status'])
        if meta.get('skipped'):
            result['skipped'] += int(meta['skipped'])
        if err:
            result['failed'] += 1
            result['error'] = err
        return result

    # Normal path: try the fresh batch immediately, but never hammer a
    # station that just failed the drain (that is what the backoff is for).
    if not _backoff_ready(now):
        return result
    accepted, err = send_updates(base, token, node, updates,
                                 batch_id, size, meta=meta)
    if meta.get('status') is not None:
        result['http'].append(meta['status'])
    if meta.get('skipped'):
        result['skipped'] += int(meta['skipped'])
    if err:
        result['failed'] += 1
        result['error'] = err
        _record_backoff(False, now, interval)
        return result
    try:
        spool.unlink()
    except OSError as e:  # already gone / no permission: the server dedupes
        result['error'] = f'cannot remove {spool.name}: {e}'
    result['posted'] += accepted
    result['accepted'] += accepted
    _record_backoff(True, now, interval)
    return result


def main() -> int:
    env = os.environ
    node = env.get('AGENT_NODE_NAME', '')
    token = env.get('AGENT_NODE_TOKEN', '')
    base = env.get('AGENT_API_BASE', '').rstrip('/')
    target = env.get('AGENT_SING_API', '127.0.0.1:10085')
    interval = _env_int('AGENT_INTERVAL', DEFAULT_INTERVAL)
    state_dir = resolve_state_dir()
    pending_max = _env_int('AGENT_PENDING_MAX', DEFAULT_PENDING_MAX)
    shard_size = _env_int('AGENT_SHARD_SIZE', DEFAULT_SHARD_SIZE)
    if not node or not token or not base:
        print('AGENT_NODE_NAME, AGENT_NODE_TOKEN and AGENT_API_BASE are required', file=sys.stderr)
        return 2
    try:
        import grpc
    except ImportError:
        print('missing dependency: pip install grpcio', file=sys.stderr)
        return 2
    channel = grpc.insecure_channel(target)
    print(f'node-agent: node={node} sing-api={target} station={base} '
          f'interval={interval}s spool={state_dir}', flush=True)
    while True:
        try:
            result = run_cycle(channel, base, token, node, state_dir=state_dir,
                               interval=interval, pending_max=pending_max,
                               shard_size=shard_size)
            if result['skipped_collect']:
                print(f'poll: backlog={result["backlog"]} >= {pending_max}; '
                      'skipping QueryStats (counters keep accumulating)', flush=True)
            print(f'poll: accepted={result["accepted"]} skipped={result["skipped"]} '
                  f'http={result["http"]} backlog={result["backlog"]} '
                  f'failed={result["failed"]} deferred={result["deferred"]} '
                  f'error={result["error"]!r}', flush=True)
        except Exception as e:  # keep the loop alive; station outages etc.
            print(f'poll: error {e}', flush=True)
        time.sleep(interval)


if __name__ == '__main__':
    sys.exit(main())
