"""Owner-only remote subscription feed: fetch, validate, cache, and build proxy overlays.

Security & privacy boundary:
- Feed URLs live exclusively in runtime env (``SHARE_OWNER_FEED_URLS``) and are
  never written to disk caches, logs, rendered YAMLs, or git.
- Only ``admin`` recipients may receive feed proxies; proxies are prefixed with
  ``[owner] `` and fail closed in ``render_public`` for any non-admin render.
- Direct mode (no relay) adds DNS rules only for the *parent* domain so secret
  subdomains never leak into ``dns`` blocks either.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:  # imported as package (src.owner_feed)
    from . import share_constants as _sh
    from . import store_io
except ImportError:  # imported top-level with src/ on sys.path
    import share_constants as _sh
    import store_io

_MAX_FEED_BYTES = 256 * 1024
_MAX_PROXIES = 32
OWNER_PREFIX = '[owner] '
DEFAULT_EXPOSED_NAME = '[owner] UR-Residential'
VALID_TYPES = frozenset({
    'http', 'socks5', 'vless', 'vmess', 'trojan',
    'ss', 'hysteria2', 'tuic', 'anytls',
})
_HOST_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\Z')
_TWO_LABEL_SUFFIXES = frozenset({
    'co.uk', 'org.uk', 'ac.uk', 'com.cn', 'net.cn', 'org.cn', 'gov.cn', 'edu.cn',
    'com.hk', 'com.tw', 'com.au', 'co.jp', 'ne.jp', 'or.jp', 'com.sg', 'com.br',
})


@dataclass
class OwnerFeedConfig:
    """Resolved owner-feed configuration (all from env, all optional)."""

    urls: List[str] = field(default_factory=list)
    exposed_name: str = DEFAULT_EXPOSED_NAME
    state_dir: Path = Path('owner-feed')
    ttl: int = 1800
    stale_max: int = 86400
    timeout: float = 6.0
    direct: bool = False

    def fingerprint(self) -> Dict[str, Any]:
        """Render-cache fingerprint. Never includes URLs or upstream secrets."""
        return {'name': self.exposed_name, 'direct': self.direct}


def _env_number(env: Dict[str, str], key: str, default, cast, low, high):
    """Parse a numeric env var defensively without raising on /sub."""
    raw = env.get(key)
    if raw is None or str(raw).strip() == '':
        return default
    try:
        value = cast(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    if value < low:
        return low
    if value > high:
        return high
    return value


def _normalize_exposed_name(raw_name: str) -> str:
    name = str(raw_name or '').strip()
    if not name:
        return DEFAULT_EXPOSED_NAME
    if name.startswith(OWNER_PREFIX):
        return name
    if name.startswith('[owner]'):
        rest = name[len('[owner]'):].lstrip()
        return OWNER_PREFIX + (rest or 'UR-Residential')
    return OWNER_PREFIX + name


def load_config(env: Optional[Dict[str, str]] = None) -> OwnerFeedConfig:
    """Read owner-feed config from ``env`` (defaults to os.environ)."""
    if env is None:
        env = os.environ

    raw_urls = str(env.get('SHARE_OWNER_FEED_URLS') or '')
    urls = [
        u for u in (part.strip() for part in re.split(r'[\n,]+', raw_urls))
        if u and (u.startswith('http://') or u.startswith('https://'))
    ]
    ttl = _env_number(env, 'SHARE_OWNER_FEED_TTL', 1800, int, 60, 86400)
    stale_max = _env_number(
        env, 'SHARE_OWNER_FEED_STALE_MAX', 86400, int, ttl, 7 * 86400)
    timeout = _env_number(env, 'SHARE_OWNER_FEED_TIMEOUT', 6.0, float, 1.0, 30.0)
    raw_state = env.get('SHARE_OWNER_FEED_STATE_DIR')
    fstate = Path(raw_state) if raw_state else _sh.state_dir(env) / 'owner-feed'

    return OwnerFeedConfig(
        urls=urls,
        exposed_name=_normalize_exposed_name(env.get('SHARE_OWNER_FEED_NAME', '')),
        state_dir=fstate,
        ttl=ttl,
        stale_max=stale_max,
        timeout=timeout,
        direct=(env.get('SHARE_OWNER_FEED_DIRECT') == '1'),
    )


def feed_digest(proxies: List[Dict[str, Any]]) -> str:
    """Canonical sha256 over sanitized feed proxies."""
    canonical = json.dumps(proxies, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def urls_digest(urls: List[str]) -> str:
    """Canonical sha256 over configured feed URLs (never storing URLs themselves)."""
    canonical = '\n'.join(urls)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _is_global_server(server: Any) -> bool:
    if not isinstance(server, str) or server != server.strip() or not server:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in server):
        return False
    host = server.strip('[]')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        low = server.lower()
        if (len(server) > 253 or not _HOST_RE.match(server)
                or low == 'localhost'
                or low.endswith(('.localhost', '.local'))):
            return False
        return True
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_unspecified
        and not ip.is_multicast
        and not ip.is_reserved
    )


def _sanitize_proxy(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate and normalize one proxy dict, preserving TLS and auth fields."""
    if not isinstance(raw, dict):
        return None
    name = raw.get('name')
    if not isinstance(name, str) or not name.strip():
        return None
    ptype = str(raw.get('type') or '').strip().lower()
    if ptype not in VALID_TYPES:
        return None
    raw_port = raw.get('port')
    if isinstance(raw_port, bool):
        return None
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return None
    if not 1 <= port <= 65535:
        return None
    server = raw.get('server')
    if not _is_global_server(server):
        return None

    proxy = dict(raw)
    proxy.pop('dialer-proxy', None)
    proxy['name'] = name.strip()
    proxy['type'] = ptype
    proxy['server'] = server
    proxy['port'] = port
    return proxy


def parse_feed_yaml(raw: bytes | str) -> List[Dict[str, Any]]:
    """Parse a Clash YAML subscription into deduplicated sanitized proxy dicts."""
    raw_bytes = raw.encode('utf-8') if isinstance(raw, str) else raw
    if len(raw_bytes) > _MAX_FEED_BYTES:
        raise ValueError('owner feed payload exceeds size cap')
    doc = _sh.yaml_load(raw_bytes)
    if not isinstance(doc, dict):
        raise ValueError('owner feed is not a mapping')
    raw_proxies = doc.get('proxies')
    if not isinstance(raw_proxies, list):
        raise ValueError('owner feed has no proxies list')

    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in raw_proxies:
        proxy = _sanitize_proxy(item)
        if proxy is None:
            continue
        key = (proxy['server'].lower(), proxy['port'], proxy['type'])
        if key in seen:
            continue
        seen.add(key)
        out.append(proxy)
        if len(out) >= _MAX_PROXIES:
            break
    return out


def _read_cache(
    state_path: Path,
    expected_urls_sha256: Optional[str] = None,
) -> Optional[Tuple[List[Dict[str, Any]], float]]:
    """Return (proxies, fetched_at_epoch) from a valid cache file, else None."""
    try:
        with open(state_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if expected_urls_sha256 is not None and data.get('urls_sha256') != expected_urls_sha256:
            return None
        fetched_at = data.get('fetched_at')
        raw_proxies = data.get('proxies')
        if not isinstance(raw_proxies, list) or not fetched_at:
            return None
        proxies = [p for p in (_sanitize_proxy(x) for x in raw_proxies) if p is not None]
        if not proxies:
            return None
        dt = datetime.fromisoformat(str(fetched_at).replace('Z', '+00:00'))
        return proxies, dt.timestamp()
    except Exception:
        return None


def _write_cache(
    state_path: Path,
    proxies: List[Dict[str, Any]],
    now_epoch: float,
    urls_sha256: str = '',
) -> None:
    """Atomically write owner-feed cache (0600, never storing URLs)."""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(state_path.parent, 0o700)
    except OSError:
        pass
    payload = {
        'fetched_at': datetime.fromtimestamp(
            now_epoch, timezone.utc).isoformat().replace('+00:00', 'Z'),
        'urls_sha256': urls_sha256,
        'proxies': proxies,
        'digest': feed_digest(proxies),
    }
    store_io.atomic_write_text(
        state_path,
        json.dumps(payload, indent=2, ensure_ascii=False),
        mode=0o600,
        preserve_owner=True,
        fsync=False,
        prefix='.owner-feed-',
    )


def fetch_feed(
    cfg: OwnerFeedConfig,
    now: Optional[float] = None,
    urlopen=None,
) -> Tuple[List[Dict[str, Any]], str, str]:
    """Fetch remote owner feed with TTL cache and bounded stale fallback."""
    if not cfg.urls:
        return [], 'unavailable', 'feature_disabled'

    current = time.time() if now is None else float(now)
    state_path = cfg.state_dir / 'owner-feed.json'
    u_sha = urls_digest(cfg.urls)

    cache = _read_cache(state_path, expected_urls_sha256=u_sha)
    if cache is not None and current - cache[1] < cfg.ttl:
        return cache[0], 'fresh', 'cache_hit'

    headers = {
        'User-Agent': 'mango-connect/owner-feed',
        'Accept': 'application/yaml, text/yaml, text/plain, */*',
    }
    merged: List[Dict[str, Any]] = []
    seen: set = set()
    last_reason = 'empty_feed'

    for url in cfg.urls:
        response = None
        try:
            if urlopen is None:
                import urllib.request

                request = urllib.request.Request(url, headers=headers)
                response = urllib.request.urlopen(request, timeout=cfg.timeout)
            else:
                response = urlopen(url, headers=headers, timeout=cfg.timeout)

            try:
                raw = response.read(_MAX_FEED_BYTES + 1)
            except TypeError:
                raw = response.read()
            if len(raw) > _MAX_FEED_BYTES:
                raise ValueError('owner feed payload exceeds size cap')
            for proxy in parse_feed_yaml(raw):
                key = (proxy['server'].lower(), proxy['port'], proxy['type'])
                if key in seen:
                    continue
                seen.add(key)
                merged.append(proxy)
                if len(merged) >= _MAX_PROXIES:
                    break
        except Exception as exc:  # noqa: BLE001 - never propagate or leak URL in reason
            last_reason = f'error:{type(exc).__name__}'
        finally:
            close_fn = getattr(response, 'close', None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
        if len(merged) >= _MAX_PROXIES:
            break

    if merged:
        try:
            _write_cache(state_path, merged, current, urls_sha256=u_sha)
        except OSError:
            pass
        return merged, 'fresh', 'fetched'

    if cache is not None and current - cache[1] <= cfg.stale_max:
        return cache[0], 'stale', f'stale:{last_reason}'
    return [], 'unavailable', last_reason


def build_overlay(
    proxies: List[Dict[str, Any]],
    cfg: OwnerFeedConfig,
    *,
    relay_group: Optional[str] = None,
    existing_names: Optional[set] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str]]:
    """Build Clash proxy/group overlay exposing a single stable ``PROXY`` entry."""
    if not proxies:
        return [], None, None

    existing = set(existing_names or ())
    target_name = _normalize_exposed_name(cfg.exposed_name)

    if len(proxies) == 1:
        if target_name in existing:
            return [], None, target_name
        p = dict(proxies[0])
        p['name'] = target_name
        if relay_group and not cfg.direct:
            p['dialer-proxy'] = relay_group
        else:
            p.pop('dialer-proxy', None)
        return [p], None, target_name

    if target_name in existing:
        return [], None, target_name

    used = existing | {target_name}
    out_proxies: List[Dict[str, Any]] = []
    for idx, src_p in enumerate(proxies, 1):
        p = dict(src_p)
        raw_name = str(src_p.get('name') or f'node-{idx}').strip()
        base = raw_name if raw_name.startswith(OWNER_PREFIX) else f'{OWNER_PREFIX}{raw_name}'
        cand = base
        if cand in used:
            cand = f'{base}-{idx}'
        while cand in used:
            cand = f'{cand}_'
        used.add(cand)
        p['name'] = cand
        if relay_group and not cfg.direct:
            p['dialer-proxy'] = relay_group
        else:
            p.pop('dialer-proxy', None)
        out_proxies.append(p)

    group = {
        'name': target_name,
        'type': 'fallback',
        'hidden': True,
        'url': 'https://www.gstatic.com/generate_204',
        'interval': 300,
        'proxies': [p['name'] for p in out_proxies],
    }
    return out_proxies, group, target_name


def parent_domain(server: str) -> Optional[str]:
    """Return registrable-style 2-label parent domain (e.g. ``a.example.com`` -> ``example.com``)."""
    host = str(server or '').strip().strip('[]').lower()
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    labels = [x for x in host.split('.') if x]
    if len(labels) < 2:
        return None
    if len(labels) >= 3 and '.'.join(labels[-2:]) in _TWO_LABEL_SUFFIXES:
        return '.'.join(labels[-3:])
    return '.'.join(labels[-2:])
