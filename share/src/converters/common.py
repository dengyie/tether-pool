"""Shared constants, safe accessors, relay-cycle pruning, and rule parsing."""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

Skipped = List[Tuple[str, str]]

DEFAULT_TEST_URL = 'https://www.gstatic.com/generate_204'
PRIVATE_CIDRS = ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8']
GEOIP_RULESET_URL = 'https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-{}.srs'
GEOSITE_RULESET_URL = 'https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-{}.srs'

_GROUP_TYPES = {
    'select': 'select', 'selector': 'select',
    'url-test': 'url-test', 'urltest': 'url-test',
    'fallback': 'fallback',
    'load-balance': 'load-balance', 'loadbalance': 'load-balance',
}

_RULE_TAIL_OPTIONS = {'no-resolve', 'no-redirect', 'src'}


class Unsupported(Exception):
    """A node feature the target format cannot express."""


def _s(v: Any) -> str:
    return '' if v is None else str(v)


def _dict(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _port(p: Dict[str, Any]) -> int:
    try:
        port = int(p.get('port') or 0)
    except (TypeError, ValueError):
        return 0
    return port if 0 < port < 65536 else 0


def _sni(p: Dict[str, Any]) -> str:
    return _s(p.get('servername') or p.get('sni'))


def _alpn(p: Dict[str, Any]) -> List[str]:
    a = p.get('alpn')
    if not a:
        return []
    if isinstance(a, str):
        return [x.strip() for x in a.split(',') if x.strip()]
    return [str(x) for x in a]


def _is_ipv6(host: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address)
    except ValueError:
        return False


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _hostport(server: str, port: int) -> str:
    return f'[{server}]:{port}' if _is_ipv6(server) else f'{server}:{port}'


def _mbps(v: Any) -> int:
    m = re.match(r'\s*(\d+)', _s(v))
    return int(m.group(1)) if m else 0


def _hop_ports(p: Dict[str, Any]) -> List[str]:
    """Clash `ports: 20000-30000,443` -> ['20000-30000', '443']."""
    raw = _s(p.get('ports') or p.get('mport'))
    return [x.strip() for x in raw.split(',') if x.strip()]


def _ws_opts(p: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
    ws = _dict(p.get('ws-opts'))
    headers = {str(k): str(v) for k, v in _dict(ws.get('headers')).items()}
    path = _s(ws.get('path') or p.get('ws-path')) or '/'
    return path, headers


def _ws_host(p: Dict[str, Any]) -> str:
    _path, headers = _ws_opts(p)
    for k, v in headers.items():
        if k.lower() == 'host':
            return v
    return ''


def _httpupgrade_opts(p: Dict[str, Any]) -> Tuple[str, str]:
    """Extract (path, host) preferring http-upgrade-opts over ws-opts."""
    hu = _dict(p.get('http-upgrade-opts'))
    if not hu:
        path, _headers = _ws_opts(p)
        return path, _ws_host(p)
    path = _s(hu.get('path')) or '/'
    host = _s(hu.get('host'))
    if not host:
        for k, v in _dict(hu.get('headers')).items():
            if str(k).lower() == 'host':
                host = _s(v)
                break
    return path, host or _ws_host(p)


def _h2_hosts(h: Dict[str, Any]) -> List[str]:
    raw = h.get('host')
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x is not None and str(x) != '']
    return [str(raw)]


def _network(p: Dict[str, Any]) -> str:
    return _s(p.get('network') or 'tcp').lower()


def _tls_on(p: Dict[str, Any]) -> bool:
    return bool(p.get('tls') or p.get('reality-opts'))


def _relay(p: Dict[str, Any]) -> str:
    return _s(p.get('dialer-proxy'))


def _parse_rule(rule: str) -> Tuple[str, str, str, List[str]]:
    """Clash rule -> (rtype, target, value, options). Empty rtype =
    unparseable. Trailing option segments are peeled off before the target
    is read, so `GEOIP,LAN,DIRECT,no-resolve` yields target DIRECT."""
    parts = [x.strip() for x in str(rule).split(',')]
    if len(parts) < 2:
        return '', '', '', []
    rtype = parts[0].upper()
    options: List[str] = []
    while len(parts) >= 3 and parts[-1].lower() in _RULE_TAIL_OPTIONS:
        options.append(parts.pop().lower())
    if 'src' in options:
        return '', '', '', []
    target = parts[-1]
    value = parts[1] if len(parts) > 2 else ''
    return rtype, target, value, options


def _resolve_groups(clash: Dict[str, Any], leaves: Set[str],
                    builtins: Set[str],
                    name_ok: Optional[Callable[[str], bool]] = None
                    ) -> List[Tuple[str, str, List[str], Dict[str, Any]]]:
    """Clash proxy-groups -> [(name, kind, members, raw)] resolved to a fixed point."""
    raw: List[Tuple[str, str, List[str], Dict[str, Any]]] = []
    for g in clash.get('proxy-groups') or []:
        if not isinstance(g, dict):
            continue
        name = _s(g.get('name'))
        kind = _GROUP_TYPES.get(_s(g.get('type')).lower())
        if (not name or not kind or name in leaves or name in builtins
                or (name_ok is not None and not name_ok(name))):
            continue
        raw.append((name, kind, [str(m) for m in g.get('proxies') or []], g))
    alive = {r[0] for r in raw}
    while True:
        out = []
        for name, kind, members, g in raw:
            if name not in alive:
                continue
            ms = [m for m in dict.fromkeys(members)
                  if m != name and (m in leaves or m in alive or m in builtins)]
            out.append((name, kind, ms, g))
        dead = {r[0] for r in out if not r[2]}
        if not dead:
            return out
        alive -= dead


def prune_relay_cycles(nodes_map: Dict[str, Any], relays: Dict[str, str],
                       skipped: Skipped, *, reason_suffix: str = '') -> None:
    """Drop self-loops and multi-hop cycles in `dialer-proxy` relay chains."""
    cyclic: Set[str] = set()
    for start in list(nodes_map):
        if start not in relays or start in cyclic:
            continue
        seen: Set[str] = set()
        cur = start
        while cur in relays and cur in nodes_map:
            if cur in seen:
                cyclic.update(seen)
                break
            seen.add(cur)
            cur = relays[cur]
    for n in sorted(cyclic):
        if n in nodes_map:
            skipped.append((n, f'relay cycle involving {relays.get(n)}{reason_suffix}'))
            del nodes_map[n]


def _interval(g: Dict[str, Any]) -> int:
    try:
        return max(30, int(g.get('interval') or 300))
    except (TypeError, ValueError):
        return 300


def _tolerance(g: Dict[str, Any]) -> Optional[int]:
    raw = g.get('tolerance')
    if not raw:
        return None
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return None


def _private_lines(target: str, fmt: str) -> List[str]:
    """GEOIP,LAN has no Surge/QX equivalent: expand to the private ranges."""
    if fmt == 'qx':
        return [f'ip-cidr, {c}, {target}' for c in PRIVATE_CIDRS]
    return [f'IP-CIDR,{c},{target},no-resolve' for c in PRIVATE_CIDRS]
