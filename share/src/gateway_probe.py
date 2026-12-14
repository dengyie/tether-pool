"""Gateway controller (mihomo) export inspection & delay-probing worker."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import node_pool
import render_public
import share_constants as const


_GATEWAY_GROUP_TYPES = frozenset({
    'selector', 'urltest', 'fallback', 'loadbalance',
    'relay', 'direct', 'reject', 'rejectdrop',
    'compatible', 'pass', 'passrule', 'dns',
})

_GATEWAY_PROBE_URL = 'http://www.gstatic.com/generate_204'
_GATEWAY_PROBE_TIMEOUT_MS = 5000
_POOL_TICK = 30                 # seconds between worker passes
_POOL_BATCH = 40                # due nodes probed per pass (stalest first)
_POOL_WORKERS = 4               # low fan-out: a wide burst misfires
_POOL_MANAGED_TTL = 300         # gateway /proxies name list cache

_POOL_MANAGED: Dict[str, Any] = {'ts': 0.0, 'names': None}
_POOL_MANAGED_LOCK = threading.Lock()
_EXPORT_CACHE: Dict[str, Any] = {'key': None, 'nodes': []}
_EXPORT_LOCK = threading.Lock()


def _gateway_api() -> str:
    return os.environ.get('SHARE_GATEWAY_API', 'http://127.0.0.1:9090').rstrip('/')


def _gateway_secret() -> str:
    secret_file = os.environ.get(
        'SHARE_GATEWAY_SECRET', str(const.clash_dir() / '.controller-secret'))
    return Path(secret_file).read_text(encoding='utf-8').strip()


def normalize_gateway_proxies(data: dict) -> list:
    """Clash /proxies payload -> node rows for the status page. Group/
    infrastructure types are filtered; addresses are never included (the
    API does not expose server/uuid)."""
    proxies = data.get('proxies') or {}
    nodes: list = []
    for name, info in proxies.items():
        if not isinstance(info, dict):
            continue
        ptype = str(info.get('type') or '')
        if ptype.lower() in _GATEWAY_GROUP_TYPES:
            continue
        hist = info.get('history') or []
        delay = None
        if hist and isinstance(hist[-1], dict) and isinstance(hist[-1].get('delay'), int):
            delay = int(hist[-1]['delay'])
        nodes.append({
            'name': str(name),
            'type': ptype,
            'udp': bool(info.get('udp')),
            'alive': bool(info.get('alive', delay is not None)),
            'delay': delay,
            'checkedAt': (hist[-1] or {}).get('time') if hist and isinstance(hist[-1], dict) else None,
        })
    nodes.sort(key=lambda n: (
        n['delay'] is None,
        n['delay'] if n['delay'] is not None else 1 << 30,
        n['name'].lower()))
    return nodes


def export_nodes(source: Path) -> list:
    """[{name,type,udp}] of the client export (what subscribers receive),
    minus loop-guard / fake rows; cached on (mtime_ns, size)."""
    try:
        st = source.stat()
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    with _EXPORT_LOCK:
        if _EXPORT_CACHE['key'] == key:
            return list(_EXPORT_CACHE['nodes'])
    try:
        doc = const.yaml_load(source.read_text(encoding='utf-8')) or {}
        picked = render_public.select_nodes_full(doc.get('proxies') or [], [])
    except Exception as e:
        sys.stderr.write(f'mango-share export parse failed: {e!r}\n')
        return []
    nodes = [{
        'name': str(p['name']),
        'type': str(p.get('type') or ''),
        'udp': bool(p.get('udp')),
    } for p in picked]
    with _EXPORT_LOCK:
        _EXPORT_CACHE.update(key=key, nodes=nodes)
    return list(nodes)


def gateway_managed(now: Optional[float] = None, *,
                    cache: Optional[Dict[str, Any]] = None) -> Optional[set]:
    """Proxy names the gateway has loaded (probe-able); None = unreachable."""
    now = time.time() if now is None else now
    memo = cache if cache is not None else _POOL_MANAGED
    with _POOL_MANAGED_LOCK:
        if memo.get('names') is not None and now - float(memo.get('ts') or 0.0) < _POOL_MANAGED_TTL:
            return set(memo['names'])
    try:
        req = urllib.request.Request(
            _gateway_api() + '/proxies',
            headers={
                'Authorization': f'Bearer {_gateway_secret()}',
                'User-Agent': 'mango-share/1',
            })
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
    except Exception as e:
        if isinstance(e, urllib.error.HTTPError):
            e.close()
        # detail to the log only: exception text can carry the controller URL
        sys.stderr.write(f'mango-share gateway fetch failed: {e!r}\n')
        return None
    names = {n['name'] for n in normalize_gateway_proxies(data)}
    with _POOL_MANAGED_LOCK:
        memo.update(ts=now, names=names)
    return names


def probe_delay(name: str, secret: str) -> tuple:
    """One delay test via the controller -> (outcome, delay_ms).
    ok: 200 with a positive delay; fail: the controller says the node timed
    out / errored (504/503); error: anything that is OUR side (controller
    unreachable, auth, unknown name) - errors never count against a node."""
    q = urllib.parse.quote(name, safe='')
    url = (
        f'{_gateway_api()}/proxies/{q}/delay'
        f'?timeout={_GATEWAY_PROBE_TIMEOUT_MS}'
        f'&url={urllib.parse.quote(_GATEWAY_PROBE_URL, safe="")}'
    )
    req = urllib.request.Request(
        url,
        headers={
            'Authorization': 'Bearer ' + secret,
            'User-Agent': 'mango-share/1',
        })
    try:
        with urllib.request.urlopen(
                req, timeout=_GATEWAY_PROBE_TIMEOUT_MS / 1000 + 3) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
        delay = data.get('delay')
        if isinstance(delay, int) and delay > 0:
            return node_pool.OK, delay
        return node_pool.FAIL, None
    except urllib.error.HTTPError as e:
        e.close()
        return (node_pool.FAIL, None) if e.code in (503, 504) else (node_pool.ERROR, None)
    except Exception:
        return node_pool.ERROR, None


def probe_node(name: str) -> tuple:
    """A failure must be confirmed by a second attempt (single timeouts are
    common under load); errors are returned as-is."""
    try:
        secret = _gateway_secret()
    except OSError:
        return node_pool.ERROR, None
    outcome, delay = probe_delay(name, secret)
    if outcome == node_pool.FAIL:
        outcome, delay = probe_delay(name, secret)
    return outcome, delay


def filter_pool_candidates(
    source: Path,
    export_list: list,
    managed: Optional[set],
) -> List[str]:
    """Keep pool membership accurate without bloating on unmanaged internal ghosts.

    When the gateway is reachable (`managed is not None`), drop nodes that are
    both unloaded by mihomo AND clearly internal-only (owner-only prefixes or
    private-server/mesh relay chains when SUBSCRIBER_RELAY is enabled).
    """
    names = [str(n['name']) for n in export_list if isinstance(n, dict) and n.get('name')]
    if managed is None:
        return names
    prefixes = tuple(p for p in render_public.OWNER_ONLY_PREFIXES if p)
    skip_pool_feed = os.environ.get('SHARE_POOL_FEED', '') == '1'
    unreachable: set[str] = set()
    if render_public.SUBSCRIBER_RELAY:
        try:
            doc = const.yaml_load(source.read_text(encoding='utf-8')) or {}
            unreachable = render_public.subscriber_unreachable(
                doc.get('proxies') or [], relay=True)
        except Exception:
            pass
    kept: List[str] = []
    for name in names:
        if skip_pool_feed and render_public._rules._strip_prefix(name).startswith('[ip-pool] '):
            continue
        if name not in managed and (
            (prefixes and name.startswith(prefixes))
            or name in unreachable
        ):
            continue
        kept.append(name)
    return kept


def pool_tick(state: Any, now: Optional[float] = None, *,
              managed_cache: Optional[Dict[str, Any]] = None) -> list:
    """One worker pass: sync membership with the export, probe due nodes,
    re-render when the dead set moved. Returns the status changes."""
    pool = state.pool
    export_list = export_nodes(state.paths['source'])
    if not export_list:
        return []
    managed = gateway_managed(now, cache=managed_cache)
    names = filter_pool_candidates(state.paths['source'], export_list, managed)
    pool.sync(names, managed, now)
    if managed is None:
        pool.last_error = 'gateway unreachable'
        pool.save()
        return []
    changes = pool.run_round(probe_node, now=now, limit=_POOL_BATCH,
                             workers=_POOL_WORKERS)
    for name, old, new in changes:
        print(f'mango-share pool: {name} {old} -> {new}', flush=True)
    if any(node_pool.DEAD in (old, new) for _, old, new in changes):
        try:
            state.ensure_fresh()
        except Exception as e:
            sys.stderr.write(f'mango-share re-render after pool change failed: {e!r}\n')
    return changes


def start_pool_worker(state_provider: Callable[[], Any]) -> None:
    """Start the background daemon thread running pool_tick periodically."""
    def _loop() -> None:
        while True:
            try:
                pool_tick(state_provider())
            except Exception:
                traceback.print_exc()
            time.sleep(_POOL_TICK)

    threading.Thread(target=_loop, name='node-pool', daemon=True).start()
