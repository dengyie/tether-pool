"""Clash -> Surge CONF converter."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .common import (
    DEFAULT_TEST_URL,
    Skipped,
    Unsupported,
    _alpn,
    _dict,
    _interval,
    _mbps,
    _network,
    _parse_rule,
    _port,
    _private_lines,
    _relay,
    _resolve_groups,
    _s,
    _sni,
    _ws_opts,
    prune_relay_cycles,
)

_SURGE_RULE_TYPES = {
    'DOMAIN-SUFFIX': 'DOMAIN-SUFFIX', 'DOMAIN': 'DOMAIN',
    'DOMAIN-KEYWORD': 'DOMAIN-KEYWORD', 'IP-CIDR': 'IP-CIDR',
    'IP-CIDR6': 'IP-CIDR6', 'GEOIP': 'GEOIP', 'DST-PORT': 'DEST-PORT',
    'SRC-IP-CIDR': 'SRC-IP', 'PROCESS-NAME': 'PROCESS-NAME',
}
_BAD_SURGE_CHARS = (',', '=', '#', ';', '"', '\n', '\r')
_SURGE_VMESS_CIPHERS = {
    '': 'aes-128-gcm',
    'auto': 'aes-128-gcm',
    'aes-128-gcm': 'aes-128-gcm',
    'chacha20-poly1305': 'chacha20-ietf-poly1305',
    'chacha20-ietf-poly1305': 'chacha20-ietf-poly1305',
}


def _surge_safe(v: Any, *, extra_bad: Tuple[str, ...] = ()) -> str:
    v = _s(v)
    bad = (',', '"', '#', ';', '\n', '\r') + extra_bad
    if any(ch in v for ch in bad):
        raise Unsupported('value contains a delimiter (unrepresentable in Surge)')
    return v


def _surge_tls_opts(p: Dict[str, Any], server: str) -> List[str]:
    out = []
    sni = _sni(p)
    if sni:
        out.append(f'sni={_surge_safe(sni)}')
    if p.get('skip-cert-verify'):
        out.append('skip-cert-verify=true')
    return out


def _surge_ws_opts(p: Dict[str, Any]) -> List[str]:
    network = _network(p)
    if network == 'tcp':
        return []
    if network != 'ws':
        raise Unsupported(f'{network} transport has no Surge equivalent')
    path, headers = _ws_opts(p)
    out = ['ws=true', f'ws-path={_surge_safe(path)}']
    if headers:
        out.append('ws-headers=' + '|'.join(
            f'{_surge_safe(k, extra_bad=("|", ":"))}:{_surge_safe(v, extra_bad=("|",))}'
            for k, v in headers.items()))
    return out


def _surge_proxy(p: Dict[str, Any]) -> str:
    name = _s(p.get('name'))
    ptype = _s(p.get('type')).lower()
    server = _surge_safe(p.get('server'))
    port = _port(p)
    if not name or not server or not port:
        raise Unsupported('missing server/port')
    if any(ch in name for ch in _BAD_SURGE_CHARS):
        raise Unsupported('name contains ,/=/#/; (unrepresentable in Surge)')
    if p.get('reality-opts'):
        raise Unsupported('reality has no Surge equivalent')
    opts: List[str]
    if ptype in ('ss', 'shadowsocks'):
        stype = 'ss'
        opts = [f'encrypt-method={_surge_safe(p.get("cipher"))}',
                f'password={_surge_safe(p.get("password"))}']
        plugin = _s(p.get('plugin'))
        if plugin == 'obfs':
            po = _dict(p.get('plugin-opts'))
            opts.append(f'obfs={_surge_safe(po.get("mode") or "http")}')
            if po.get('host'):
                opts.append(f'obfs-host={_surge_safe(po["host"])}')
        elif plugin:
            raise Unsupported(f'ss plugin {plugin} has no Surge equivalent')
        if p.get('udp'):
            opts.append('udp-relay=true')
    elif ptype == 'vmess':
        stype = 'vmess'
        raw_cipher = _s(p.get('cipher')).lower()
        enc = _SURGE_VMESS_CIPHERS.get(raw_cipher)
        if enc is None:
            raise Unsupported(f'vmess cipher {raw_cipher} unsupported in Surge')
        opts = [f'username={_surge_safe(p.get("uuid"))}'] + _surge_ws_opts(p)
        if p.get('tls'):
            opts += ['tls=true'] + _surge_tls_opts(p, server)
        if not int(p.get('alterId') or p.get('alter-id') or 0):
            opts.append('vmess-aead=true')
        opts.append(f'encrypt-method={enc}')
    elif ptype == 'trojan':
        stype = 'trojan'
        opts = [f'password={_surge_safe(p.get("password"))}'] + _surge_ws_opts(p) + _surge_tls_opts(p, server)
    elif ptype in ('http', 'socks5'):
        stype = ('https' if p.get('tls') else 'http') if ptype == 'http' else (
            'socks5-tls' if p.get('tls') else 'socks5')
        opts = []
        if p.get('username'):
            opts += [f'username={_surge_safe(p["username"])}',
                     f'password={_surge_safe(p.get("password"))}']
        if p.get('tls'):
            opts += _surge_tls_opts(p, server)
    elif ptype == 'tuic':
        if not p.get('uuid'):
            raise Unsupported('tuic v4 token auth')
        stype = 'tuic-v5'
        opts = [f'password={_surge_safe(p.get("password"))}',
                f'uuid={_surge_safe(p.get("uuid"))}',
                'alpn=' + _surge_safe((_alpn(p) or ['h3'])[0])] + _surge_tls_opts(p, server)
    elif ptype in ('hysteria2', 'hy2'):
        if p.get('obfs'):
            raise Unsupported('hysteria2 obfs has no Surge equivalent')
        stype = 'hysteria2'
        opts = [f'password={_surge_safe(p.get("password") or p.get("auth"))}'] + _surge_tls_opts(p, server)
        if _mbps(p.get('down')):
            opts.append(f'download-bandwidth={_mbps(p["down"])}')
    else:
        raise Unsupported(f'{ptype} has no Surge equivalent')
    relay = _relay(p)
    if relay and relay.upper() != 'DIRECT':
        opts.append(f'underlying-proxy={_surge_safe(relay)}')
    return ', '.join([f'{name} = {stype}', server, str(port)] + opts)


def to_surge(clash: Dict[str, Any], managed_url: Optional[str] = None) -> Tuple[str, Skipped]:
    """Surge CONF: every representable node, the proxy groups, the rules."""
    skipped: Skipped = []
    lines: Dict[str, str] = {}
    relays: Dict[str, str] = {}
    for p in clash.get('proxies') or []:
        if not isinstance(p, dict):
            continue
        name = _s(p.get('name')) or '?'
        try:
            lines[name] = _surge_proxy(p)
        except (Unsupported, TypeError, ValueError, AttributeError) as e:
            skipped.append((name, str(e) or 'malformed'))
            continue
        r = _relay(p)
        if r and r.upper() != 'DIRECT':
            relays[name] = r
    prune_relay_cycles(lines, relays, skipped, reason_suffix=' in Surge')

    builtins = {'DIRECT', 'REJECT'}
    group_ok = lambda n: not any(ch in n for ch in _BAD_SURGE_CHARS)
    while True:
        groups = _resolve_groups(clash, set(lines), builtins, name_ok=group_ok)
        valid_targets = set(lines) | {g[0] for g in groups}
        broken = [n for n, r in relays.items() if n in lines and r not in valid_targets]
        if not broken:
            break
        for n in broken:
            skipped.append((n, f'relay {relays[n]} unavailable in Surge'))
            del lines[n]
    group_lines: List[str] = []
    group_names = {g[0] for g in groups}
    for name, kind, members, g in groups:
        members = [m for m in members if m in lines or m in group_names or m in builtins]
        if kind == 'select':
            group_lines.append(f'{name} = select, ' + ', '.join(members))
        else:
            try:
                test_url = _surge_safe(g.get('url') or DEFAULT_TEST_URL)
            except Unsupported:
                test_url = DEFAULT_TEST_URL
            group_lines.append(f'{name} = {kind}, ' + ', '.join(members) +
                               f', url={test_url}, interval={_interval(g)}')
    if 'PROXY' not in group_names:
        group_lines.insert(0, 'PROXY = select, ' + ', '.join(list(lines) + ['DIRECT']))
        group_names.add('PROXY')
    targets = set(lines) | group_names | builtins

    rule_lines: List[str] = []
    final = 'PROXY'
    for rule in clash.get('rules') or []:
        rtype, target, value, options = _parse_rule(rule)
        if not rtype:
            continue
        if rtype == 'MATCH':
            if target in targets:
                final = target
            continue
        if target not in targets:
            target = 'PROXY'
        if rtype == 'GEOIP' and value.lower() == 'lan':
            rule_lines += _private_lines(target, 'surge')
            continue
        stype = _SURGE_RULE_TYPES.get(rtype)
        if stype and value and not any(ch in value for ch in (',', '\n', '\r')):
            line = f'{stype},{value},{target}'
            if 'no-resolve' in options and stype in ('IP-CIDR', 'IP-CIDR6', 'GEOIP'):
                line += ',no-resolve'
            rule_lines.append(line)
    rule_lines.append(f'FINAL,{final},dns-failed')

    head = f'#!MANAGED-CONFIG {managed_url} interval=86400 strict=false\n' if managed_url else ''
    return (head +
            '# Surge export generated by mango-connect\n'
            '[General]\nloglevel = notify\n'
            'skip-proxy = 127.0.0.1, 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, 100.64.0.0/10, localhost, *.local\n'
            'dns-server = system\n'
            f'proxy-test-url = {DEFAULT_TEST_URL}\n\n'
            '[Proxy]\n' + '\n'.join(lines.values()) + '\n\n'
            '[Proxy Group]\n' + '\n'.join(group_lines) + '\n\n'
            '[Rule]\n' + '\n'.join(rule_lines) + '\n'), skipped
