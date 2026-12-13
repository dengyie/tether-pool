"""Clash -> sing-box (1.12+) JSON converter."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .common import (
    DEFAULT_TEST_URL,
    GEOIP_RULESET_URL,
    GEOSITE_RULESET_URL,
    PRIVATE_CIDRS,
    Skipped,
    Unsupported,
    _alpn,
    _dict,
    _h2_hosts,
    _hop_ports,
    _httpupgrade_opts,
    _interval,
    _is_ip,
    _mbps,
    _network,
    _parse_rule,
    _port,
    _relay,
    _resolve_groups,
    _s,
    _sni,
    _tls_on,
    _tolerance,
    _ws_opts,
    prune_relay_cycles,
)

_DURATION_RE = re.compile(r'^(\d+)(ms|s|m|h)$', re.IGNORECASE)


def _duration_str(val: Any, default: str = '30s') -> str:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int):
        return f'{val}s' if val > 0 else default
    s = str(val).strip()
    m = _DURATION_RE.match(s)
    if m and int(m.group(1)) > 0:
        return f'{int(m.group(1))}{m.group(2).lower()}'
    n = _mbps(val)
    return f'{n}s' if n else default


def _tls_from_proxy(p: Dict[str, Any], sni_fallback: str = '') -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Map clash tls/transport fields -> (sing-box tls object, transport)."""
    tls: Dict[str, Any] = {}
    transport: Dict[str, Any] = {}
    sni = _sni(p) or sni_fallback
    if _tls_on(p):
        tls['enabled'] = True
        if sni:
            tls['server_name'] = sni
        if p.get('skip-cert-verify'):
            tls['insecure'] = True
        alpn = _alpn(p)
        if alpn:
            tls['alpn'] = alpn
        reality = _dict(p.get('reality-opts'))
        fp = _s(p.get('client-fingerprint'))
        if reality.get('public-key'):
            tls['reality'] = {'enabled': True, 'public_key': str(reality['public-key'])}
            if reality.get('short-id'):
                tls['reality']['short_id'] = str(reality['short-id'])
            fp = fp or 'chrome'
        if fp:
            tls['utls'] = {'enabled': True, 'fingerprint': fp}
    network = _network(p)
    if network == 'ws':
        path, headers = _ws_opts(p)
        transport = {'type': 'ws', 'path': path}
        if headers:
            transport['headers'] = headers
        ws = _dict(p.get('ws-opts'))
        if ws.get('max-early-data'):
            transport['max_early_data'] = int(ws['max-early-data'])
            transport['early_data_header_name'] = _s(
                ws.get('early-data-header-name') or 'Sec-WebSocket-Protocol')
    elif network == 'grpc':
        g = _dict(p.get('grpc-opts'))
        transport = {'type': 'grpc', 'service_name': _s(g.get('grpc-service-name'))}
    elif network == 'h2':
        h = _dict(p.get('h2-opts'))
        transport = {'type': 'http'}
        hosts = _h2_hosts(h)
        if hosts:
            transport['host'] = hosts
        if h.get('path'):
            transport['path'] = _s(h['path'])
    elif network == 'httpupgrade':
        path, host = _httpupgrade_opts(p)
        transport = {'type': 'httpupgrade', 'path': path}
        if host:
            transport['host'] = host
    elif network != 'tcp':
        raise Unsupported(f'{network} transport')
    return tls, transport


def _forced_tls(p: Dict[str, Any], server: str, default_alpn: Optional[List[str]] = None) -> Dict[str, Any]:
    """TLS block for protocols that are always TLS (hy2/tuic/anytls/trojan)."""
    tls: Dict[str, Any] = {'enabled': True}
    sni = _sni(p) or ('' if _is_ip(server) else server)
    if sni:
        tls['server_name'] = sni
    if p.get('skip-cert-verify'):
        tls['insecure'] = True
    alpn = _alpn(p) or (default_alpn or [])
    if alpn:
        tls['alpn'] = alpn
    fp = _s(p.get('client-fingerprint'))
    if fp:
        tls['utls'] = {'enabled': True, 'fingerprint': fp}
    return tls


def _singbox_outbound(p: Dict[str, Any]) -> Dict[str, Any]:
    name = _s(p.get('name'))
    server = _s(p.get('server'))
    port = _port(p)
    ptype = _s(p.get('type')).lower()
    if not name or not server or not port:
        raise Unsupported('missing server/port')
    base: Dict[str, Any] = {'tag': name, 'server': server, 'server_port': port}

    if ptype in ('vless', 'vmess'):
        if ptype == 'vless':
            base.update(type='vless', uuid=_s(p.get('uuid')))
            if p.get('flow'):
                base['flow'] = _s(p['flow'])
        else:
            base.update(type='vmess', uuid=_s(p.get('uuid')),
                        security=_s(p.get('cipher') or 'auto'),
                        alter_id=int(p.get('alterId') or p.get('alter-id') or 0))
        tls, transport = _tls_from_proxy(p, sni_fallback='' if _is_ip(server) else server)
        if tls:
            base['tls'] = tls
        if transport:
            base['transport'] = transport
    elif ptype == 'trojan':
        base.update(type='trojan', password=_s(p.get('password')))
        _tls, transport = _tls_from_proxy(p)
        base['tls'] = _forced_tls(p, server)
        if transport:
            base['transport'] = transport
    elif ptype in ('ss', 'shadowsocks'):
        base.update(type='shadowsocks', method=_s(p.get('cipher')),
                    password=_s(p.get('password')))
        plugin = _s(p.get('plugin'))
        if plugin:
            opts = _dict(p.get('plugin-opts'))
            if plugin == 'obfs':
                base['plugin'] = 'obfs-local'
                base['plugin_opts'] = f'obfs={_s(opts.get("mode") or "http")}' + (
                    f';obfs-host={_s(opts["host"])}' if opts.get('host') else '')
            elif plugin == 'v2ray-plugin' and _s(opts.get('mode') or 'websocket') == 'websocket':
                parts = ['mode=websocket']
                if opts.get('tls'):
                    parts.append('tls')
                if opts.get('host'):
                    parts.append(f'host={_s(opts["host"])}')
                if opts.get('path'):
                    parts.append(f'path={_s(opts["path"])}')
                base['plugin'] = 'v2ray-plugin'
                base['plugin_opts'] = ';'.join(parts)
            else:
                raise Unsupported(f'ss plugin {plugin}')
    elif ptype in ('hysteria2', 'hy2'):
        base.update(type='hysteria2', password=_s(p.get('password') or p.get('auth')))
        hops = _hop_ports(p)
        if hops:
            base.pop('server_port', None)
            base['server_ports'] = [h.replace('-', ':') if '-' in h else f'{h}:{h}' for h in hops]
            if p.get('hop-interval'):
                base['hop_interval'] = _duration_str(p['hop-interval'])
        if p.get('obfs'):
            base['obfs'] = {'type': _s(p['obfs']), 'password': _s(p.get('obfs-password'))}
        if _mbps(p.get('up')):
            base['up_mbps'] = _mbps(p['up'])
        if _mbps(p.get('down')):
            base['down_mbps'] = _mbps(p['down'])
        base['tls'] = _forced_tls(p, server, ['h3'])
    elif ptype == 'tuic':
        if not p.get('uuid'):
            raise Unsupported('tuic v4 token auth')
        base.update(type='tuic', uuid=_s(p.get('uuid')), password=_s(p.get('password')))
        cc = p.get('congestion-controller') or p.get('congestion-control')
        if cc:
            base['congestion_control'] = _s(cc)
        if p.get('udp-relay-mode'):
            base['udp_relay_mode'] = _s(p.get('udp-relay-mode'))
        base['tls'] = _forced_tls(p, server, ['h3'])
    elif ptype == 'anytls':
        base.update(type='anytls', password=_s(p.get('password')))
        base['tls'] = _forced_tls(p, server)
    elif ptype in ('http', 'socks5'):
        base['type'] = 'http' if ptype == 'http' else 'socks'
        if p.get('username'):
            base['username'] = _s(p['username'])
        if p.get('password'):
            base['password'] = _s(p['password'])
        if p.get('tls'):
            base['tls'] = _forced_tls(p, server)
    else:
        raise Unsupported(f'{ptype} has no sing-box outbound')
    return base


def _singbox_rule(rtype: str, value: str) -> Optional[Dict[str, Any]]:
    if not value:
        return None
    if rtype == 'DOMAIN-SUFFIX':
        return {'domain_suffix': [value]}
    if rtype == 'DOMAIN':
        return {'domain': [value]}
    if rtype == 'DOMAIN-KEYWORD':
        return {'domain_keyword': [value]}
    if rtype == 'DOMAIN-REGEX':
        return {'domain_regex': [value]}
    if rtype in ('IP-CIDR', 'IP-CIDR6'):
        return {'ip_cidr': [value]}
    if rtype == 'SRC-IP-CIDR':
        return {'source_ip_cidr': [value]}
    if rtype == 'PROCESS-NAME':
        return {'process_name': [value]}
    if rtype in ('DST-PORT', 'SRC-PORT'):
        key = 'port' if rtype == 'DST-PORT' else 'source_port'
        if re.fullmatch(r'\d+', value):
            return {key: [int(value)]}
        if re.fullmatch(r'\d+-\d+', value):
            return {key + '_range': [value.replace('-', ':')]}
        return None
    if rtype == 'GEOIP':
        if value.lower() == 'lan':
            return {'ip_cidr': list(PRIVATE_CIDRS)}
        return {'rule_set': [f'geoip-{value.lower()}']}
    if rtype == 'GEOSITE':
        return {'rule_set': [f'geosite-{value.lower()}']}
    return None


def to_singbox(clash: Dict[str, Any]) -> Tuple[Dict[str, Any], Skipped]:
    """Clash client config -> complete sing-box (1.12+) client config."""
    skipped: Skipped = []
    nodes: Dict[str, Dict[str, Any]] = {}
    relays: Dict[str, str] = {}
    for p in clash.get('proxies') or []:
        if not isinstance(p, dict):
            continue
        name = _s(p.get('name')) or '?'
        try:
            ob = _singbox_outbound(p)
        except (Unsupported, TypeError, ValueError, AttributeError) as e:
            skipped.append((name, str(e) or 'malformed'))
            continue
        nodes[ob['tag']] = ob
        if _relay(p):
            relays[ob['tag']] = _relay(p)

    builtins = {'DIRECT'}
    prune_relay_cycles(nodes, relays, skipped)
    while True:
        groups = _resolve_groups(clash, set(nodes), builtins)
        known = set(nodes) | {g[0] for g in groups} | builtins
        broken = [n for n, r in relays.items() if n in nodes and r not in known]
        if not broken:
            break
        for n in broken:
            skipped.append((n, f'relay {relays[n]} unavailable'))
            del nodes[n]
    for n, r in relays.items():
        if n in nodes and r != 'DIRECT':
            nodes[n]['detour'] = r

    group_outbounds: List[Dict[str, Any]] = []
    for name, kind, members, g in groups:
        if kind == 'select':
            group_outbounds.append({'type': 'selector', 'tag': name,
                                    'outbounds': members, 'default': members[0]})
        else:
            ob: Dict[str, Any] = {
                'type': 'urltest', 'tag': name, 'outbounds': members,
                'url': _s(g.get('url')) or DEFAULT_TEST_URL,
                'interval': f'{_interval(g)}s',
            }
            tol = _tolerance(g)
            if tol is not None and tol > 0:
                ob['tolerance'] = tol
            group_outbounds.append(ob)
    group_tags = {o['tag'] for o in group_outbounds}
    proxy = 'PROXY' if 'PROXY' in group_tags else (group_outbounds[0]['tag'] if group_outbounds else 'DIRECT')

    route_rules: List[Dict[str, Any]] = [
        {'action': 'sniff'},
        {'protocol': 'dns', 'action': 'hijack-dns'},
        {'ip_is_private': True, 'outbound': 'DIRECT'},
    ]
    rule_sets: Dict[str, Dict[str, Any]] = {}
    final = proxy
    for rule in clash.get('rules') or []:
        rtype, target, value, _opts = _parse_rule(rule)
        if not rtype:
            continue
        if target != 'REJECT' and target not in known:
            continue
        if rtype == 'MATCH':
            if target != 'REJECT':
                final = target
            continue
        matcher = _singbox_rule(rtype, value)
        if matcher is None:
            continue
        for tag in matcher.get('rule_set', []):
            kind, code = tag.split('-', 1)
            url = (GEOIP_RULESET_URL if kind == 'geoip' else GEOSITE_RULESET_URL).format(code)
            rs: Dict[str, Any] = {'tag': tag, 'type': 'remote', 'format': 'binary', 'url': url}
            if proxy != 'DIRECT':
                rs['download_detour'] = proxy
            rule_sets[tag] = rs
        if target == 'REJECT':
            matcher['action'] = 'reject'
        else:
            matcher['outbound'] = target
        route_rules.append(matcher)

    remote_dns: Dict[str, Any] = {'type': 'https', 'tag': 'remote', 'server': '1.1.1.1'}
    if proxy != 'DIRECT':
        remote_dns['detour'] = proxy
    route: Dict[str, Any] = {'rules': route_rules, 'final': final,
                             'auto_detect_interface': True,
                             'default_domain_resolver': 'local'}
    if rule_sets:
        route['rule_set'] = list(rule_sets.values())
    return {
        'log': {'level': 'warn'},
        'dns': {'servers': [remote_dns, {'type': 'local', 'tag': 'local'}],
                'final': 'remote', 'strategy': 'prefer_ipv4'},
        'inbounds': [
            {'type': 'tun', 'tag': 'tun-in',
             'address': ['172.19.0.1/30', 'fdfe:dcba:9876::1/126'],
             'auto_route': True, 'strict_route': True},
            {'type': 'mixed', 'tag': 'mixed-in', 'listen': '127.0.0.1', 'listen_port': 7890},
        ],
        'outbounds': group_outbounds + [{'type': 'direct', 'tag': 'DIRECT'}] + list(nodes.values()),
        'route': route,
        'experimental': {'cache_file': {'enabled': True}},
    }, skipped


def to_singbox_json(clash: Dict[str, Any]) -> Tuple[str, Skipped]:
    cfg, skipped = to_singbox(clash)
    return json.dumps(cfg, ensure_ascii=False, indent=2), skipped
