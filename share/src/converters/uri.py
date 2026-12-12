"""Clash -> v2rayN-style share URI list converter."""

from __future__ import annotations

import base64
import json
from typing import Any, Dict, List, Tuple
from urllib.parse import quote, urlencode

from .common import (
    Skipped,
    Unsupported,
    _alpn,
    _dict,
    _h2_hosts,
    _hop_ports,
    _hostport,
    _httpupgrade_opts,
    _network,
    _port,
    _relay,
    _s,
    _sni,
    _ws_host,
    _ws_opts,
)


def _q(v: Any) -> str:
    return quote(_s(v), safe='')


def _qs(params: Dict[str, Any]) -> str:
    clean = {k: _s(v) for k, v in params.items() if v not in (None, '', False)}
    return urlencode(clean, quote_via=quote, safe='')


def _transport_params(p: Dict[str, Any]) -> Dict[str, Any]:
    network = _network(p)
    out: Dict[str, Any] = {'type': network}
    if network == 'ws':
        path, _h = _ws_opts(p)
        out.update(path=path, host=_ws_host(p))
    elif network == 'httpupgrade':
        path, host = _httpupgrade_opts(p)
        out.update(path=path, host=host)
    elif network == 'grpc':
        out['serviceName'] = _s(_dict(p.get('grpc-opts')).get('grpc-service-name'))
    elif network == 'h2':
        h = _dict(p.get('h2-opts'))
        out.update(path=_s(h.get('path')), host=','.join(_h2_hosts(h)))
    elif network != 'tcp':
        raise Unsupported(f'{network} transport')
    return out


def _uri_for(p: Dict[str, Any]) -> str:
    ptype = _s(p.get('type')).lower()
    server = _s(p.get('server'))
    port = _port(p)
    if not server or not port:
        raise Unsupported('missing server/port')
    if _relay(p):
        raise Unsupported('relay chains cannot be expressed as a share URI')
    hp = _hostport(server, port)
    frag = '#' + _q(p.get('name'))
    insecure = '1' if p.get('skip-cert-verify') else ''
    if ptype in ('vless', 'trojan'):
        reality = _dict(p.get('reality-opts'))
        if ptype == 'trojan':
            security = 'tls'
        else:
            security = 'reality' if reality.get('public-key') else ('tls' if p.get('tls') else 'none')
        params: Dict[str, Any] = {}
        if ptype == 'vless':
            params['encryption'] = 'none'
            params['flow'] = p.get('flow')
        params['security'] = security
        if security != 'none':
            params.update(sni=_sni(p), fp=p.get('client-fingerprint'),
                          alpn=','.join(_alpn(p)), allowInsecure=insecure)
        if security == 'reality':
            params.update(pbk=reality.get('public-key'), sid=reality.get('short-id'))
            params['fp'] = params.get('fp') or 'chrome'
        params.update(_transport_params(p))
        cred = _q(p.get('uuid') if ptype == 'vless' else p.get('password'))
        return f'{ptype}://{cred}@{hp}?{_qs(params)}{frag}'
    if ptype == 'vmess':
        tp = _transport_params(p)
        payload = {
            'v': '2', 'ps': _s(p.get('name')), 'add': server, 'port': str(port),
            'id': _s(p.get('uuid')), 'aid': str(p.get('alterId') or p.get('alter-id') or 0),
            'scy': _s(p.get('cipher') or 'auto'),
            'net': tp['type'], 'type': 'none',
            'host': tp.get('host', ''), 'path': tp.get('path') or tp.get('serviceName', ''),
            'tls': 'tls' if p.get('tls') else '', 'sni': _sni(p),
            'alpn': ','.join(_alpn(p)), 'fp': _s(p.get('client-fingerprint')),
        }
        return 'vmess://' + base64.b64encode(
            json.dumps(payload, ensure_ascii=False).encode()).decode()
    if ptype in ('ss', 'shadowsocks'):
        userinfo = base64.urlsafe_b64encode(
            f'{_s(p.get("cipher"))}:{_s(p.get("password"))}'.encode()).decode().rstrip('=')
        query = ''
        plugin = _s(p.get('plugin'))
        if plugin == 'obfs':
            po = _dict(p.get('plugin-opts'))
            spec = f'obfs-local;obfs={_s(po.get("mode") or "http")}'
            if po.get('host'):
                spec += f';obfs-host={_s(po["host"])}'
            query = '?' + _qs({'plugin': spec})
        elif plugin:
            raise Unsupported(f'ss plugin {plugin}')
        return f'ss://{userinfo}@{hp}{query}{frag}'
    if ptype in ('hysteria2', 'hy2'):
        params = {
            'sni': _sni(p), 'insecure': insecure,
            'obfs': p.get('obfs'), 'obfs-password': p.get('obfs-password'),
            'mport': ','.join(_hop_ports(p)),
        }
        return f'hysteria2://{_q(p.get("password") or p.get("auth"))}@{hp}/?{_qs(params)}{frag}'
    if ptype == 'tuic':
        if not p.get('uuid'):
            raise Unsupported('tuic v4 token auth')
        params = {
            'sni': _sni(p), 'alpn': ','.join(_alpn(p) or ['h3']),
            'congestion_control': p.get('congestion-controller') or p.get('congestion-control'),
            'udp_relay_mode': p.get('udp-relay-mode'), 'allow_insecure': insecure,
        }
        return f'tuic://{_q(p.get("uuid"))}:{_q(p.get("password"))}@{hp}?{_qs(params)}{frag}'
    if ptype == 'anytls':
        params = {'sni': _sni(p), 'insecure': insecure, 'fp': p.get('client-fingerprint')}
        return f'anytls://{_q(p.get("password"))}@{hp}/?{_qs(params)}{frag}'
    raise Unsupported(f'{ptype} has no share URI')


def to_uri_list(clash: Dict[str, Any]) -> Tuple[str, Skipped]:
    """v2rayN-style URI list (base64 of newline-joined share URIs)."""
    skipped: Skipped = []
    uris: List[str] = []
    for p in clash.get('proxies') or []:
        if not isinstance(p, dict):
            continue
        try:
            uris.append(_uri_for(p))
        except (Unsupported, TypeError, ValueError, AttributeError) as e:
            skipped.append((_s(p.get('name')) or '?', str(e) or 'malformed'))
    body = '\n'.join(uris) + ('\n' if uris else '')
    return base64.b64encode(body.encode()).decode(), skipped
