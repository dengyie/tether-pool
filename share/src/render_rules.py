"""Pure selection, pruning, region aggregation, relay-tier, and credential rules."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import share_constants as _sh
from owner_feed import parent_domain as _owner_parent_domain

NODE_PREFIX = _sh.NODE_PREFIX
LOOP_GUARD_PREFIXES = _sh.LOOP_GUARD_PREFIXES

DEFAULT_EXCLUDE_FILTER = (
    r'(剩余流量|更新日期|官网|套餐|重置|到期|过期|公告|流量|时间|群|客服'
    r'|traffic|expire|reset|website|notice)'
)
FAKE_NODE_RE = re.compile(DEFAULT_EXCLUDE_FILTER, re.IGNORECASE)

PUBLIC_GROUPS: List[Dict[str, Any]] = [
    {'name': 'PROXY', 'type': 'select', 'proxies': ['AUTO', 'DIRECT']},
    {'name': 'AUTO', 'type': 'url-test', 'proxies': [],
     'url': 'https://www.gstatic.com/generate_204', 'interval': 300, 'tolerance': 50},
]
PUBLIC_RULES: List[str] = [
    'GEOIP,LAN,DIRECT,no-resolve',
    'GEOIP,CN,DIRECT',
    'MATCH,PROXY',
]


def owner_only_names(proxies: List[Any], prefixes: tuple = ()) -> List[str]:
    """Source proxy names reserved for the owner (prefix match)."""
    if not prefixes:
        return []
    return [str(p['name']) for p in proxies
            if isinstance(p, dict) and p.get('name')
            and str(p['name']).startswith(prefixes)]


def assert_no_owner_only(proxies: List[Any], include_owner_only: bool,
                         prefixes: tuple = ()) -> None:
    """Fail-closed leak gate: a non-owner output must not carry owner-only nodes."""
    if include_owner_only:
        return
    leaked = owner_only_names(proxies, prefixes)
    if leaked:
        raise ValueError(f'owner-only nodes survived the render ({len(leaked)}); '
                         'a kept node or rule still references them - refusing to publish')


def select_nodes_full(
    proxies: List[Dict[str, Any]],
    exclude: List[str],
) -> List[Dict[str, Any]]:
    """Full-scope picking: everything passes except hard filters."""
    exclude_set = set(exclude)
    picked: List[Dict[str, Any]] = []
    for p in proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get('name') or '')
        if not name:
            continue
        if any(name.startswith(pre) for pre in LOOP_GUARD_PREFIXES):
            continue
        if FAKE_NODE_RE.search(name):
            continue
        if name in exclude_set:
            continue
        picked.append(dict(p))
    return picked


REGION_FLAGS = [
    ('US', '美国'), ('JP', '日本'), ('HK', '香港'), ('TW', '台湾'),
    ('SG', '新加坡'), ('GB', '英国'), ('UK', '英国'), ('KR', '韩国'),
    ('AU', '澳大利亚'), ('CA', '加拿大'), ('DE', '德国'), ('IN', '印度'),
    ('NL', '荷兰'), ('CN', '中国'), ('CH', '瑞士'), ('VN', '越南'),
    ('FR', '法国'), ('RU', '俄罗斯'), ('TR', '土耳其'), ('MY', '马来西亚'),
    ('TH', '泰国'), ('ID', '印度尼西亚'), ('PH', '菲律宾'), ('BR', '巴西'),
    ('MO', '澳门'),
]
_REGION_FLAG_RE = re.compile('[\U0001F1E6-\U0001F1FF]{2}')
_FLAG_NAMES = {''.join(chr(0x1F1E6 + ord(ch) - 65) for ch in code): rname
               for code, rname in REGION_FLAGS}
_CODE_TO_REGION = {code: rname for code, rname in REGION_FLAGS}
_UPPER_ISO_RE = re.compile(
    r'(?<![A-Za-z0-9])(US|JP|HK|TW|SG|GB|UK|KR|AU|CA|DE|NL|CN|CH|VN|FR|RU|TR|MY|TH|BR|MO)(?![A-Za-z0-9])'
)
_LOWER_HINT_TO_REGION = {
    'jp': '日本', 'tokyo': '日本', 'osaka': '日本', 'japan': '日本', 'narita': '日本',
    'sg': '新加坡', 'singapore': '新加坡',
    'hk': '香港', 'hongkong': '香港', 'hong-kong': '香港',
    'tw': '台湾', 'taipei': '台湾', 'taiwan': '台湾',
    'kr': '韩国', 'seoul': '韩国', 'korea': '韩国',
    'usa': '美国', 'nyc': '美国', 'losangeles': '美国', 'los-angeles': '美国',
    'seattle': '美国', 'sanjose': '美国', 'san-jose': '美国', 'silicon': '美国',
    'dallas': '美国', 'chicago': '美国', 'miami': '美国', 'ashburn': '美国',
    'lasvegas': '美国', 'las-vegas': '美国',
    'uk': '英国', 'london': '英国',
    'frankfurt': '德国', 'germany': '德国',
    'nl': '荷兰', 'amsterdam': '荷兰', 'netherlands': '荷兰',
    'zurich': '瑞士', 'bern': '瑞士', 'switzerland': '瑞士',
    'vn': '越南', 'hanoi': '越南', 'vietnam': '越南', 'hochiminh': '越南',
    'paris': '法国', 'france': '法国',
    'toronto': '加拿大', 'vancouver': '加拿大', 'canada': '加拿大',
    'sydney': '澳大利亚', 'melbourne': '澳大利亚', 'australia': '澳大利亚',
    'india': '印度', 'mumbai': '印度',
    'moscow': '俄罗斯', 'russia': '俄罗斯',
    'istanbul': '土耳其', 'turkey': '土耳其',
    'kualalumpur': '马来西亚', 'malaysia': '马来西亚',
    'bangkok': '泰国', 'thailand': '泰国',
    'jakarta': '印度尼西亚', 'indonesia': '印度尼西亚',
    'manila': '菲律宾', 'philippines': '菲律宾',
    'saopaulo': '巴西', 'brazil': '巴西',
}
_CITY_HINT_RE = re.compile(
    r'(?<![a-z0-9])('
    + '|'.join(sorted((re.escape(k) for k in _LOWER_HINT_TO_REGION), key=len, reverse=True))
    + r')(?![a-z0-9])',
    re.IGNORECASE,
)


def node_regions(names: List[str]) -> List[Dict[str, Any]]:
    """Aggregate node names into public region badges (region, flag, count)."""
    counts: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for name in names:
        text = str(name or '')
        m = _REGION_FLAG_RE.search(text)
        region, flag = None, ''
        if m:
            pair = m.group(0)
            info = _FLAG_NAMES.get(pair)
            if info:
                flag, region = pair, info
        if region is None:
            for _code, rname in REGION_FLAGS:
                if rname in text:
                    region, flag = rname, ''
                    break
        if region is None:
            iso_m = _UPPER_ISO_RE.search(text)
            if iso_m:
                region, flag = _CODE_TO_REGION[iso_m.group(1)], ''
        if region is None:
            hint_m = _CITY_HINT_RE.search(text)
            if hint_m:
                region, flag = _LOWER_HINT_TO_REGION[hint_m.group(1).lower()], ''
        if region is None:
            low = text.lower()
            if any(k in text for k in ('家宽', '内网', '专线')) or any(
                k in low for k in ('easytier', 'tebi', 'pxed', 'mesh', 'home-')
            ):
                region, flag = '专用线路', ''
            else:
                region, flag = '其他', ''
        if region not in counts:
            counts[region] = {'region': region, 'flag': flag, 'count': 0}
            order.append(region)
        counts[region]['count'] += 1
    return [counts[r] for r in sorted(order, key=lambda x: -counts[x]['count'])]


def plan_drop(proxies: List[Dict[str, Any]], rules: List[Any],
              exclude: List[str], pool_dead: List[str]) -> tuple:
    """Names to remove from a full-scope render: exclude.json + pool_dead."""
    by_name: Dict[str, Dict[str, Any]] = {}
    for p in proxies:
        if isinstance(p, dict) and p.get('name'):
            by_name[str(p['name'])] = p
    total = len(by_name)
    excl = set(exclude) & set(by_name)
    dead = (set(pool_dead) & set(by_name)) - excl
    floor_hit = False
    if dead and total - len(excl | dead) < max(5, math.ceil(total * 0.25)):
        dead, floor_hit = set(), True
    drop = excl | dead
    rule_targets = set()
    for r in rules or []:
        parts = [x.strip() for x in str(r).split(',')]
        rule_targets.update(parts[1:])
    while drop:
        kept = set(by_name) - drop
        needed = {str(by_name[n].get('dialer-proxy')) for n in kept
                  if by_name[n].get('dialer-proxy')} | rule_targets
        keep_back = drop & needed
        if not keep_back:
            break
        drop -= keep_back
    return drop, sorted(dead & drop), floor_hit


def prune_groups(groups: List[Any], drop: set) -> List[Any]:
    """Remove dropped node names from every group's member list."""
    out: List[Any] = []
    for g in groups or []:
        if not isinstance(g, dict) or not isinstance(g.get('proxies'), list):
            out.append(g)
            continue
        members = [m for m in g['proxies'] if m not in drop]
        if not members and not g.get('use'):
            members = ['DIRECT']
        out.append(dict(g, proxies=members))
    return out


_AUTO_GROUP_TYPES = ('fallback', 'url-test', 'load-balance')


def prune_subscriber_groups(groups: List[Any], drop: set, rules: List[Any]) -> List[Any]:
    """Subscriber-tier pruning: collapse empty auto groups and dangling refs."""
    rule_targets = set()
    for r in rules or []:
        parts = [x.strip() for x in str(r).split(',')]
        rule_targets.update(parts[1:])
    removed = set(drop)
    current = list(groups or [])
    while True:
        current = prune_groups(current, removed)
        dead = {str(g.get('name')) for g in current
                if isinstance(g, dict)
                and g.get('type') in _AUTO_GROUP_TYPES
                and not g.get('use')
                and [str(m) for m in (g.get('proxies') or [])] == ['DIRECT']
                and str(g.get('name')) not in rule_targets}
        dead -= removed
        if not dead:
            return current
        removed |= dead
        current = [g for g in current
                   if not (isinstance(g, dict) and str(g.get('name')) in dead)]


def sanitize_node(p: Dict[str, Any]) -> Dict[str, Any]:
    """Strip private-topology fields a public client cannot resolve."""
    q = dict(p)
    q.pop('dialer-proxy', None)
    return q


def select_nodes(
    proxies: List[Dict[str, Any]],
    whitelist: List[str],
    exclude: List[str],
) -> List[Dict[str, Any]]:
    """Pick public nodes under whitelist scope."""
    wl_set = set(whitelist)
    exclude_set = set(exclude)
    picked: List[Dict[str, Any]] = []
    for p in proxies:
        if not isinstance(p, dict):
            continue
        name = str(p.get('name') or '')
        if not name:
            continue
        if any(name.startswith(pre) for pre in LOOP_GUARD_PREFIXES):
            continue
        if FAKE_NODE_RE.search(name):
            continue
        if name in exclude_set or name not in wl_set:
            continue
        q = sanitize_node(p)
        q['name'] = NODE_PREFIX + name
        picked.append(q)
    return picked


# ------------------------------------------------- subscriber relay tier

SUBSCRIBER_RELAY_GROUP = 'mango-relay'
SUBSCRIBER_RELAY_CRED_KEY = 'MANGO-RELAY'
SUBSCRIBER_RELAY_MESH_GROUP = 'mango-relay-pool'
SUBSCRIBER_RELAY_MESH_NAME = 'mango-relay-mesh'
SUBSCRIBER_RELAY_MESH_SERVER = '10.144.144.32'


def _is_private_server(server: str) -> bool:
    host = str(server or '').strip().strip('[]')
    if not host:
        return False
    if host.lower() == 'localhost':
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _is_mesh_private(server: str) -> bool:
    """Private IP that a relay hop can reach (mesh/RFC1918), excluding
    loopback, unspecified (0.0.0.0/::), link-local (169.254.0.0/16, fe80::/10),
    multicast, and reserved ranges."""
    host = str(server or '').strip().strip('[]')
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        ip.is_private
        and not ip.is_loopback
        and not ip.is_unspecified
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
    )


def _strip_prefix(name: str) -> str:
    return name[len(NODE_PREFIX):] if name.startswith(NODE_PREFIX) else name


def _unreachable_for_subscribers(proxies: List[Dict[str, Any]]) -> set:
    """Nodes a remote subscriber cannot reach (private server or dialer chain
    ending in one)."""
    by_name = {str(p.get('name')): p for p in proxies if isinstance(p, dict)}
    relay_hops = {SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME}
    bad: set = set()
    for name, p in by_name.items():
        if name in relay_hops:
            continue
        if _is_private_server(str(p.get('server') or '')):
            bad.add(name)
            continue
        seen: set = set()
        cur = p
        while cur is not None:
            d = str(cur.get('dialer-proxy') or '')
            if not d or d in seen:
                break
            seen.add(d)
            nxt = by_name.get(d)
            if nxt is None:
                break
            if _is_private_server(str(nxt.get('server') or '')):
                bad.add(name)
                break
            cur = nxt
    return bad


# Self-built pools whose server (or dialer chain) lives on the mesh: a remote
# subscriber cannot dial 10.144.144.0/24 directly, but the public relay hop
# terminates inside the mesh, so these stay usable chained through it instead
# of being dropped from the subscription.
RELAYABLE_PREFIXES = ('[自建]', '[ip-pool]')


def _relayable_mesh_node(name: str, p: Dict[str, Any],
                         by_name: Dict[str, Dict[str, Any]]) -> bool:
    """True when the node is ours and only the mesh stands between it and a
    remote subscriber (own server or first private hop along dialer-proxy is
    mesh-private; local loopback/link-local/unspecified targets are rejected)."""
    if not _strip_prefix(name).startswith(RELAYABLE_PREFIXES):
        return False
    own_server = str(p.get('server') or '')
    if _is_private_server(own_server):
        return _is_mesh_private(own_server)
    seen: set = set()
    cur = p
    while cur is not None:
        d = str(cur.get('dialer-proxy') or '')
        if not d or d in seen:
            return False
        seen.add(d)
        nxt = by_name.get(d)
        if nxt is None:
            return False
        nxt_server = str(nxt.get('server') or '')
        if _is_private_server(nxt_server):
            return _is_mesh_private(nxt_server)
        cur = nxt
    return False


def subscriber_unreachable(proxies: List[Dict[str, Any]], *,
                           relay: bool = True) -> set:
    """Names a subscriber render actually drops (as opposed to the raw
    private/mesh-chain set, which includes relay-rescued self-built nodes)."""
    unreachable = _unreachable_for_subscribers(proxies)
    if not relay or not unreachable:
        return unreachable
    by_name = {str(p.get('name') or ''): p for p in proxies if isinstance(p, dict)}
    return {
        name for name in unreachable
        if not _relayable_mesh_node(name, by_name.get(name) or {}, by_name)
    }


def apply_subscriber_relay(picked: List[Dict[str, Any]], *, relay: bool = True) -> int:
    """Rewrite picked nodes in place for the subscriber tier.

    Mesh-only self-built nodes ([自建]/[ip-pool]) are chained through the
    public relay hop (not the mesh twin, which off-mesh clients cannot dial)
    when the subscriber has relay credentials; they are only dropped when no
    relay was provisioned. Everything else unreachable from outside
    (loopback chains, private third-party hosts) is still dropped.
    """
    unreachable = _unreachable_for_subscribers(picked)
    by_name = {str(p.get('name') or ''): p for p in picked if isinstance(p, dict)}
    dropped = 0
    keep: List[Dict[str, Any]] = []
    for p in picked:
        name = str(p.get('name') or '')
        if name in (SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME):
            keep.append(p)
            continue
        if name in unreachable:
            if relay and _relayable_mesh_node(name, p, by_name):
                p['dialer-proxy'] = SUBSCRIBER_RELAY_GROUP
                keep.append(p)
                continue
            dropped += 1
            continue
        if _strip_prefix(name).startswith('[自建]'):
            p.pop('dialer-proxy', None)
        elif relay:
            p['dialer-proxy'] = SUBSCRIBER_RELAY_MESH_GROUP
        elif str(p.get('dialer-proxy') or '') in unreachable:
            p.pop('dialer-proxy', None)
        keep.append(p)
    picked[:] = keep
    return dropped


def relay_node_for(
    username: str,
    uuid: str,
    *,
    config: Optional['RenderConfig'] = None,
) -> Dict[str, Any]:
    host = config.relay_host if config is not None else os.environ.get('SHARE_RELAY_HOST', '')
    port = config.relay_port if config is not None else int(os.environ.get('SHARE_RELAY_PORT', '20540'))
    return {
        'name': SUBSCRIBER_RELAY_GROUP,
        'type': 'socks5',
        'server': host,
        'port': port,
        'username': username,
        'password': uuid,
        'udp': True,
    }


def relay_mesh_node_for(
    username: str,
    uuid: str,
    *,
    config: Optional['RenderConfig'] = None,
) -> Dict[str, Any]:
    host = (
        config.relay_mesh_host
        if config is not None
        else os.environ.get('SHARE_RELAY_MESH_HOST', SUBSCRIBER_RELAY_MESH_SERVER)
    )
    port = config.relay_port if config is not None else int(os.environ.get('SHARE_RELAY_PORT', '20540'))
    return {
        'name': SUBSCRIBER_RELAY_MESH_NAME,
        'type': 'socks5',
        'server': host,
        'port': port,
        'username': username,
        'password': uuid,
        'udp': True,
    }


@dataclass(frozen=True)
class RenderConfig:
    """Explicit immutable configuration for subscription renders."""

    scope: str = 'whitelist'
    subscriber_relay: bool = False
    owner_only_prefixes: Tuple[str, ...] = ('[hutao]', '[pokemon]')
    relay_host: str = ''
    relay_mesh_host: str = SUBSCRIBER_RELAY_MESH_SERVER
    relay_port: int = 20540
    render_rev: str = _sh.RENDER_REV
    profile_title: str = _sh.PROFILE_TITLE

    @classmethod
    def from_env(
        cls,
        env: Optional[Dict[str, str]] = None,
        *,
        scope: Optional[str] = None,
        subscriber_relay: Optional[bool] = None,
        owner_only_prefixes: Optional[Tuple[str, ...]] = None,
    ) -> 'RenderConfig':
        src = env if env is not None else os.environ
        eff_scope = scope if scope is not None else (
            'full' if str(src.get('SHARE_SCOPE', '')).lower() == 'full' else 'whitelist'
        )
        eff_relay = (
            bool(subscriber_relay)
            if subscriber_relay is not None
            else (src.get('SHARE_SUBSCRIBER_RELAY', '') == '1')
        )
        if owner_only_prefixes is not None:
            eff_prefixes = tuple(owner_only_prefixes)
        else:
            raw_pre = src.get('SHARE_OWNER_ONLY_PREFIXES', '[hutao],[pokemon]')
            eff_prefixes = tuple(x.strip() for x in raw_pre.split(',') if x.strip())
        try:
            eff_port = int(src.get('SHARE_RELAY_PORT', '20540'))
        except ValueError:
            eff_port = 20540
        return cls(
            scope=eff_scope,
            subscriber_relay=eff_relay,
            owner_only_prefixes=eff_prefixes,
            relay_host=src.get('SHARE_RELAY_HOST', ''),
            relay_mesh_host=src.get('SHARE_RELAY_MESH_HOST', SUBSCRIBER_RELAY_MESH_SERVER),
            relay_port=eff_port,
        )


def build_clash_document(
    proxies: List[Dict[str, Any]],
    groups: Optional[List[Any]],
    rules: Optional[List[Any]],
) -> Dict[str, Any]:
    """Assemble a sanitized standalone Clash/Mihomo root document."""
    dns: Dict[str, Any] = {
        'enable': True,
        'ipv6': True,
        'enhanced-mode': 'fake-ip',
        'fake-ip-range': '198.18.0.1/16',
        'default-nameserver': ['223.5.5.5', '119.29.29.29'],
        'nameserver': ['https://doh.pub/dns-query', 'https://dns.alidns.com/dns-query'],
    }
    direct_owner_domains = sorted({
        dom for dom in (
            _owner_parent_domain(str(p.get('server') or ''))
            for p in proxies
            if isinstance(p, dict)
            and _strip_prefix(str(p.get('name') or '')).startswith('[owner]')
            and not p.get('dialer-proxy')
        )
        if dom
    })
    if direct_owner_domains:
        patterns = [f'+.{d}' for d in direct_owner_domains]
        dns['fake-ip-filter'] = ['*.lan', '*.local', 'localhost'] + patterns
        dns['proxy-server-nameserver-policy'] = {
            pat: ['https://223.5.5.5/dns-query', 'https://223.6.6.6/dns-query']
            for pat in patterns
        }
    return {
        'mixed-port': 7890,
        'allow-lan': False,
        'mode': 'rule',
        'log-level': 'info',
        'unified-delay': True,
        'ipv6': True,
        'dns': dns,
        'proxies': proxies,
        'proxy-groups': groups,
        'rules': rules,
    }


def _match_target(rules: List[Any]) -> str:
    for r in reversed(rules):
        parts = [x.strip() for x in str(r).split(',')]
        if len(parts) >= 2 and parts[0].upper() == 'MATCH':
            return parts[1]
    return 'PROXY'


def _server_direct_rule(server: str) -> Optional[str]:
    host = str(server or '').strip().strip('[]')
    if not host:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return f'DOMAIN,{host.lower()},DIRECT'
    if not ip.is_global:
        return None
    if ip.version == 4:
        return f'IP-CIDR,{ip}/32,DIRECT,no-resolve'
    return f'IP-CIDR6,{ip}/128,DIRECT,no-resolve'


def with_server_direct_rules(rules: List[Any], picked: List[Dict[str, Any]]) -> List[Any]:
    """Prepend DIRECT rules for every node the client dials directly."""
    existing = {str(r).strip() for r in rules}
    head: List[str] = []
    for p in picked:
        name = str(p.get('name') or '')
        base = _strip_prefix(name)
        direct_hop = (
            name in (SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME)
            or (base.startswith('[自建]') and not p.get('dialer-proxy'))
            or (base.startswith('[owner]') and not p.get('dialer-proxy'))
            or base.startswith('[入口]')
        )
        if not direct_hop:
            continue
        rule = _server_direct_rule(str(p.get('server') or ''))
        if rule and rule not in existing:
            existing.add(rule)
            head.append(rule)
    return head + list(rules)


def relay_pool_group_for() -> Dict[str, Any]:
    return {
        'name': SUBSCRIBER_RELAY_MESH_GROUP,
        'type': 'fallback',
        'hidden': True,
        'url': 'http://www.gstatic.com/generate_204',
        'interval': 120,
        'lazy': False,
        'proxies': [SUBSCRIBER_RELAY_GROUP, SUBSCRIBER_RELAY_MESH_NAME],
    }


def substitute_credentials(picked: List[Dict[str, Any]],
                           user_credentials: Dict[str, Any],
                           cred_map: List[Dict[str, Any]]) -> None:
    """Rewrite mapped nodes' credentials in place with the user's own values."""
    by_orig = {m.get('node'): m for m in cred_map if isinstance(m, dict)}
    for p in picked:
        orig = str(p.get('name') or '')
        if orig.startswith(NODE_PREFIX):
            orig = orig[len(NODE_PREFIX):]
        m = by_orig.get(orig)
        if not m:
            continue
        cred = user_credentials.get(str(m.get('key'))) or {}
        uuid = cred.get('uuid')
        if not uuid:
            continue
        ctype = str(m.get('type') or 'vless')
        if ctype == 'vless':
            p['uuid'] = uuid
        elif ctype == 'tuic':
            p['uuid'] = uuid
            p['password'] = uuid
        elif ctype == 'anytls':
            p['password'] = uuid
