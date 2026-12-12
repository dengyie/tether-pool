"""Clash -> Quantumult X converter."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .common import (
    DEFAULT_TEST_URL,
    Skipped,
    Unsupported,
    _dict,
    _interval,
    _is_ipv6,
    _network,
    _parse_rule,
    _port,
    _private_lines,
    _relay,
    _resolve_groups,
    _s,
    _sni,
    _tolerance,
    _ws_host,
    _ws_opts,
)

_QX_RULE_TYPES = {
    'DOMAIN-SUFFIX': 'host-suffix', 'DOMAIN': 'host',
    'DOMAIN-KEYWORD': 'host-keyword', 'IP-CIDR': 'ip-cidr',
    'IP-CIDR6': 'ip6-cidr', 'GEOIP': 'geoip',
}
_QX_BUILTIN = {'PROXY': 'proxy', 'DIRECT': 'direct', 'REJECT': 'reject'}
_QX_VMESS_METHODS = {
    'auto': 'chacha20-ietf-poly1305', 'chacha20-poly1305': 'chacha20-ietf-poly1305',
    'chacha20-ietf-poly1305': 'chacha20-ietf-poly1305',
    'aes-128-gcm': 'aes-128-gcm', 'none': 'none', 'zero': 'none',
}
_BAD_QX_CHARS = (',', '=', '#', ';', '\n', '\r')


def _qx_safe(v: Any) -> str:
    v = _s(v)
    if any(ch in v for ch in (',', '"', '#', ';', '\n', '\r')):
        raise Unsupported('value contains a delimiter (unrepresentable in Quantumult X)')
    return v


def _qx_obfs(p: Dict[str, Any], tls: bool) -> List[str]:
    network = _network(p)
    sni = _sni(p)
    if network == 'ws':
        path, _h = _ws_opts(p)
        host = _ws_host(p) or sni
        out = [f'obfs={"wss" if tls else "ws"}', f'obfs-uri={_qx_safe(path)}']
        if host:
            out.append(f'obfs-host={_qx_safe(host)}')
        return out
    if network != 'tcp':
        raise Unsupported(f'{network} transport has no Quantumult X equivalent')
    if tls:
        return ['obfs=over-tls'] + ([f'obfs-host={_qx_safe(sni)}'] if sni else [])
    return []


def _qx_server(p: Dict[str, Any]) -> str:
    name = _s(p.get('name'))
    ptype = _s(p.get('type')).lower()
    server = _qx_safe(p.get('server'))
    port = _port(p)
    if not name or not server or not port:
        raise Unsupported('missing server/port')
    if any(ch in name for ch in _BAD_QX_CHARS):
        raise Unsupported('name contains ,/=/#/newline (unrepresentable in Quantumult X)')
    if _relay(p):
        raise Unsupported('relay chains have no Quantumult X equivalent')
    if _is_ipv6(server):
        raise Unsupported('IPv6 literal server')
    if p.get('reality-opts'):
        raise Unsupported('reality has no Quantumult X equivalent')
    verify = [] if not p.get('skip-cert-verify') else ['tls-verification=false']
    udp = 'udp-relay=true' if p.get('udp') else 'udp-relay=false'
    if ptype in ('ss', 'shadowsocks'):
        parts = [f'shadowsocks={server}:{port}', f'method={_qx_safe(p.get("cipher"))}',
                 f'password={_qx_safe(p.get("password"))}']
        plugin = _s(p.get('plugin'))
        if plugin == 'obfs':
            po = _dict(p.get('plugin-opts'))
            parts.append(f'obfs={_qx_safe(po.get("mode") or "http")}')
            if po.get('host'):
                parts.append(f'obfs-host={_qx_safe(po["host"])}')
        elif plugin:
            raise Unsupported(f'ss plugin {plugin} has no Quantumult X equivalent')
    elif ptype == 'vmess':
        method = _QX_VMESS_METHODS.get(_s(p.get('cipher') or 'auto').lower())
        if not method:
            raise Unsupported(f'vmess cipher {p.get("cipher")}')
        tls = bool(p.get('tls'))
        parts = [f'vmess={server}:{port}', f'method={method}',
                 f'password={_qx_safe(p.get("uuid"))}'] + _qx_obfs(p, tls)
        if tls:
            parts += verify
        aead = not int(p.get('alterId') or p.get('alter-id') or 0)
        parts.append(f'aead={"true" if aead else "false"}')
    elif ptype == 'trojan':
        parts = [f'trojan={server}:{port}', f'password={_qx_safe(p.get("password"))}']
        if _network(p) == 'ws':
            parts += _qx_obfs(p, True)
        elif _network(p) == 'tcp':
            parts.append('over-tls=true')
            if _sni(p):
                parts.append(f'tls-host={_qx_safe(_sni(p))}')
        else:
            raise Unsupported(f'{_network(p)} transport has no Quantumult X equivalent')
        parts += verify
    elif ptype in ('http', 'socks5'):
        parts = [f'{"http" if ptype == "http" else "socks5"}={server}:{port}']
        if p.get('username'):
            parts += [f'username={_qx_safe(p["username"])}',
                      f'password={_qx_safe(p.get("password"))}']
        if p.get('tls'):
            parts.append('over-tls=true')
            if _sni(p):
                parts.append(f'tls-host={_qx_safe(_sni(p))}')
            parts += verify
    else:
        raise Unsupported(f'{ptype} has no Quantumult X server_local line')
    return ', '.join(parts + ['fast-open=false', udp, f'tag={name}'])


def to_qx(clash: Dict[str, Any]) -> Tuple[str, Skipped]:
    """Quantumult X: [server_local] + [policy] + [filter_local]."""
    skipped: Skipped = []
    servers: Dict[str, str] = {}
    for p in clash.get('proxies') or []:
        if not isinstance(p, dict):
            continue
        name = _s(p.get('name')) or '?'
        try:
            servers[name] = _qx_server(p)
        except (Unsupported, TypeError, ValueError, AttributeError) as e:
            skipped.append((name, str(e) or 'malformed'))

    groups = _resolve_groups(
        clash, set(servers), set(_QX_BUILTIN),
        name_ok=lambda n: not any(ch in n for ch in _BAD_QX_CHARS))
    names = {g[0] for g in groups}
    policy_lines: List[str] = []
    kinds = {'select': 'static', 'url-test': 'url-latency-benchmark',
             'fallback': 'available', 'load-balance': 'round-robin'}
    for name, kind, members, g in groups:
        ms = [_QX_BUILTIN.get(m, m) for m in members if m in servers or m in names or m in _QX_BUILTIN]
        line = f'{kinds[kind]}={name}, ' + ', '.join(ms)
        if kind == 'url-test':
            tol = _tolerance(g) or 0
            line += f', check-interval={_interval(g)}, tolerance={tol}'
        elif kind in ('fallback', 'load-balance'):
            line += f', check-interval={_interval(g)}'
        policy_lines.append(line)

    def qx_target(t: str) -> Optional[str]:
        if t in _QX_BUILTIN:
            return _QX_BUILTIN[t]
        if t in names or t in servers:
            return t
        return None

    rule_lines: List[str] = []
    final = 'proxy'
    for rule in clash.get('rules') or []:
        rtype, target, value, _opts = _parse_rule(rule)
        if not rtype:
            continue
        t = qx_target(target) or 'proxy'
        if rtype == 'MATCH':
            final = t
            continue
        if rtype == 'GEOIP' and value.lower() == 'lan':
            rule_lines += _private_lines(t, 'qx')
            continue
        qtype = _QX_RULE_TYPES.get(rtype)
        if qtype and value and not any(ch in value for ch in (',', '\n', '\r')):
            rule_lines.append(f'{qtype}, {value}, {t}')
    rule_lines.append(f'final, {final}')
    return ('# Quantumult X export generated by mango-connect\n'
            f'[general]\nserver_check_url={DEFAULT_TEST_URL}\n\n'
            '[server_local]\n' + '\n'.join(servers.values()) + '\n\n'
            '[policy]\n' + '\n'.join(policy_lines) + '\n\n'
            '[filter_local]\n' + '\n'.join(rule_lines) + '\n'), skipped
