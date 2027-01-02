"""Pure selection, pruning, region aggregation, relay-tier, and credential rules."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import share_constants as _sh
from owner_feed import parent_domain as _owner_parent_domain

_SHARED_ROOT = Path(__file__).resolve().parents[2] / 'shared'
if _SHARED_ROOT.is_dir() and str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))

try:
    from mango_shared.region import (
        REGION_ZH_NAMES as _SHARED_REGION_ZH,
        flag_to_iso as _flag_to_iso,
    )
except ImportError:
    _SHARED_REGION_ZH = {
        'hk': '香港', 'tw': '台湾', 'mo': '澳门', 'jp': '日本',
        'sg': '新加坡', 'kr': '韩国', 'us': '美国',
        'de': '德国', 'nl': '荷兰', 'gb': '英国', 'uk': '英国',
        'fr': '法国', 'it': '意大利', 'es': '西班牙', 'pt': '葡萄牙',
        'pl': '波兰', 'ch': '瑞士', 'se': '瑞典', 'no': '挪威',
        'fi': '芬兰', 'dk': '丹麦', 'ie': '爱尔兰', 'at': '奥地利',
        'be': '比利时', 'cz': '捷克', 'ro': '罗马尼亚', 'hu': '匈牙利',
        'gr': '希腊', 'bg': '保加利亚', 'lt': '立陶宛', 'lv': '拉脱维亚',
        'ee': '爱沙尼亚', 'sk': '斯洛伐克', 'si': '斯洛文尼亚', 'hr': '克罗地亚',
        'al': '阿尔巴尼亚', 'rs': '塞尔维亚', 'ba': '波黑', 'me': '黑山',
        'mk': '北马其顿', 'lu': '卢森堡', 'is': '冰岛', 'md': '摩尔多瓦',
        'ua': '乌克兰', 'ru': '俄罗斯', 'eu': '欧洲',
        'id': '印尼', 'th': '泰国', 'vn': '越南', 'my': '马来西亚',
        'ph': '菲律宾', 'in': '印度', 'bd': '孟加拉', 'pk': '巴基斯坦',
        'kh': '柬埔寨', 'la': '老挝', 'mm': '缅甸', 'lk': '斯里兰卡', 'np': '尼泊尔',
        'ca': '加拿大', 'mx': '墨西哥', 'br': '巴西', 'ar': '阿根廷',
        'cl': '智利', 'co': '哥伦比亚', 'pe': '秘鲁', 've': '委内瑞拉',
        'ec': '厄瓜多尔', 'gt': '危地马拉', 'py': '巴拉圭', 'pa': '巴拿马',
        'cr': '哥斯达黎加', 'uy': '乌拉圭',
        'au': '澳大利亚', 'nz': '新西兰', 'tr': '土耳其', 'il': '以色列',
        'ae': '阿联酋', 'sa': '沙特', 'kz': '哈萨克斯坦',
        'za': '南非', 'ke': '肯尼亚', 'ly': '利比亚', 'eg': '埃及',
        'ng': '尼日利亚', 'ma': '摩洛哥', 'cm': '喀麦隆', 'cn': '中国',
    }

    def _flag_to_iso(flag: Optional[str]) -> str:
        if not flag or not isinstance(flag, str):
            return ''
        cleaned = flag.strip()
        if len(cleaned) != 2:
            return ''
        chars = []
        for ch in cleaned:
            cp = ord(ch)
            if not (0x1F1E6 <= cp <= 0x1F1FF):
                return ''
            chars.append(chr(ord('A') + (cp - 0x1F1E6)))
        return ''.join(chars)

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
     'url': 'https://www.gstatic.com/generate_204', 'interval': 300, 'tolerance': 50,
     'lazy': True},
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


_BASE_REGION_FLAGS = [
    ('US', '美国'), ('JP', '日本'), ('HK', '香港'), ('TW', '台湾'),
    ('SG', '新加坡'), ('GB', '英国'), ('UK', '英国'), ('KR', '韩国'),
    ('AU', '澳大利亚'), ('CA', '加拿大'), ('DE', '德国'), ('IN', '印度'),
    ('NL', '荷兰'), ('CN', '中国'), ('CH', '瑞士'), ('VN', '越南'),
    ('FR', '法国'), ('RU', '俄罗斯'), ('TR', '土耳其'), ('MY', '马来西亚'),
    ('TH', '泰国'), ('ID', '印度尼西亚'), ('PH', '菲律宾'), ('BR', '巴西'),
    ('MO', '澳门'),
]
_BASE_REGION_CODES = {code for code, _ in _BASE_REGION_FLAGS}
REGION_FLAGS = list(_BASE_REGION_FLAGS) + [
    (code.upper(), zh)
    for code, zh in _SHARED_REGION_ZH.items()
    if len(code) == 2 and code.isascii() and code.isalpha()
    and code.upper() not in _BASE_REGION_CODES
    and code not in ('eu', 'uk')
]
_REGION_FLAG_RE = re.compile('[\U0001F1E6-\U0001F1FF]{2}')
_FLAG_NAMES = {''.join(chr(0x1F1E6 + ord(ch) - 65) for ch in code): rname
               for code, rname in REGION_FLAGS}
_CODE_TO_REGION = {code: rname for code, rname in REGION_FLAGS}
_ZH_MATCH_MAP: Dict[str, str] = {
    **{rname: rname for _code, rname in REGION_FLAGS},
    '欧洲': '欧洲',
    '🌐 全球': '其他',
    '🌐 其他': '其他',
    '印尼': '印度尼西亚',
    '中国香港': '香港',
    '中国台湾': '台湾',
    '中国澳门': '澳门',
    '美西': '美国',
    '美东': '美国',
    '美中': '美国',
}
_ZH_MATCH_LIST: List[Tuple[str, str]] = sorted(
    _ZH_MATCH_MAP.items(), key=lambda kv: len(kv[0]), reverse=True
)
_ISO_CODES_PATTERN = '|'.join(
    sorted(
        (code for code in _CODE_TO_REGION if len(code) == 2 and code.isascii() and code.isalpha()),
        key=len,
        reverse=True,
    )
)
_UPPER_ISO_RE = re.compile(rf'(?<![A-Za-z0-9])({_ISO_CODES_PATTERN})(?![A-Za-z0-9])')
_LOWER_HINT_TO_REGION = {
    'jp': '日本', 'tokyo': '日本', 'osaka': '日本', 'japan': '日本', 'narita': '日本',
    'sg': '新加坡', 'singapore': '新加坡',
    'hk': '香港', 'hongkong': '香港', 'hong-kong': '香港',
    'tw': '台湾', 'taipei': '台湾', 'taiwan': '台湾',
    'kr': '韩国', 'seoul': '韩国', 'korea': '韩国', 'south-korea': '韩国',
    'usa': '美国', 'nyc': '美国', 'losangeles': '美国', 'los-angeles': '美国',
    'seattle': '美国', 'sanjose': '美国', 'san-jose': '美国', 'silicon': '美国',
    'dallas': '美国', 'chicago': '美国', 'miami': '美国', 'ashburn': '美国',
    'lasvegas': '美国', 'las-vegas': '美国',
    'uk': '英国', 'london': '英国', 'britain': '英国', 'united-kingdom': '英国',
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
    'italy': '意大利', 'spain': '西班牙', 'portugal': '葡萄牙', 'poland': '波兰',
    'sweden': '瑞典', 'norway': '挪威', 'finland': '芬兰', 'denmark': '丹麦',
    'ireland': '爱尔兰', 'austria': '奥地利', 'belgium': '比利时', 'czech': '捷克',
    'romania': '罗马尼亚', 'hungary': '匈牙利', 'greece': '希腊', 'bulgaria': '保加利亚',
    'lithuania': '立陶宛', 'latvia': '拉脱维亚', 'estonia': '爱沙尼亚',
    'slovakia': '斯洛伐克', 'slovenia': '斯洛文尼亚', 'croatia': '克罗地亚',
    'albania': '阿尔巴尼亚', 'serbia': '塞尔维亚', 'luxembourg': '卢森堡',
    'iceland': '冰岛', 'moldova': '摩尔多瓦', 'ukraine': '乌克兰',
    'bangladesh': '孟加拉', 'pakistan': '巴基斯坦', 'cambodia': '柬埔寨',
    'myanmar': '缅甸', 'sri-lanka': '斯里兰卡', 'nepal': '尼泊尔',
    'mexico': '墨西哥', 'argentina': '阿根廷', 'chile': '智利', 'colombia': '哥伦比亚',
    'peru': '秘鲁', 'venezuela': '委内瑞拉', 'ecuador': '厄瓜多尔',
    'guatemala': '危地马拉', 'paraguay': '巴拉圭', 'panama': '巴拿马',
    'costa-rica': '哥斯达黎加', 'uruguay': '乌拉圭',
    'kazakhstan': '哈萨克斯坦', 'new-zealand': '新西兰', 'israel': '以色列',
    'uae': '阿联酋', 'saudi': '沙特', 'south-africa': '南非', 'kenya': '肯尼亚',
    'libya': '利比亚', 'egypt': '埃及', 'nigeria': '尼日利亚', 'morocco': '摩洛哥',
    'cameroon': '喀麦隆',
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
            if not info:
                iso = _flag_to_iso(pair)
                if iso:
                    info = _CODE_TO_REGION.get(iso) or _SHARED_REGION_ZH.get(iso.lower())
            if info:
                flag, region = pair, info
        if region is None:
            for token, rname in _ZH_MATCH_LIST:
                if token in text:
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
            dp = str(p.get('dialer-proxy') or '')
            if not (dp and dp in by_name and dp not in unreachable
                    and _strip_prefix(dp).startswith('[自建]')):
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


VALID_FREE_POOL_FEED_MODES = ('all', 'non_residential', 'none')
DEFAULT_FREE_SPECIALTY_GROUPS: Tuple[str, ...] = (
    '🎯Google', 'gpt', 'claude', 'muse', 'grok',
)


@dataclass(frozen=True)
class TierPolicy:
    """Declarative owner-only and free/paid tier isolation policy."""

    owner_only_nodes: Tuple[str, ...] = ()
    owner_only_groups: Tuple[str, ...] = ()
    limited_nodes: Tuple[str, ...] = ()
    limited_prefixes: Tuple[str, ...] = ()
    limited_name_patterns: Tuple[str, ...] = ()
    free_specialty_groups: Tuple[str, ...] = DEFAULT_FREE_SPECIALTY_GROUPS
    free_pool_feed_mode: str = 'all'
    free_split_youtube_to_proxy: bool = False

    def is_active(self) -> bool:
        return bool(
            self.owner_only_nodes
            or self.owner_only_groups
            or self.limited_nodes
            or self.limited_prefixes
            or self.limited_name_patterns
            or self.free_pool_feed_mode != 'all'
            or self.free_split_youtube_to_proxy
        )

    def is_owner_only_node(self, name: str) -> bool:
        text = str(name or '')
        if not text or not self.owner_only_nodes:
            return False
        bare = _strip_prefix(text)
        owners = set(self.owner_only_nodes)
        return text in owners or bare in owners

    def is_limited_node(self, name: str) -> bool:
        text = str(name or '')
        if not text:
            return False
        bare = _strip_prefix(text)
        if self.limited_nodes:
            limited = set(self.limited_nodes)
            if text in limited or bare in limited:
                return True
        if self.limited_prefixes and (
            bare.startswith(self.limited_prefixes)
            or text.startswith(self.limited_prefixes)
        ):
            return True
        for pat in self.limited_name_patterns:
            if not pat:
                continue
            if re.search(rf'(?<![A-Za-z0-9]){re.escape(pat)}(?![A-Za-z0-9])', bare, re.IGNORECASE):
                return True
        return False


def _policy_str_tuple(raw: Dict[str, Any], key: str,
                      default: Tuple[str, ...] = (), *, path: Path) -> Tuple[str, ...]:
    if key not in raw:
        return default
    val = raw[key]
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise ValueError(f'{path}: "{key}" must be a list of strings')
    return tuple(dict.fromkeys(x.strip() for x in val if x.strip()))


def load_tier_policy(path: Optional[Path]) -> TierPolicy:
    """Load tier-policy.json; missing file is a no-op, malformed file fails closed."""
    if path is None or not path.exists():
        return TierPolicy()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'{path}: invalid tier policy JSON: {exc}') from exc
    if not isinstance(raw, dict):
        raise ValueError(f'{path}: expected a JSON object')
    mode = raw.get('free_pool_feed_mode', 'all')
    if not isinstance(mode, str) or mode.strip() not in VALID_FREE_POOL_FEED_MODES:
        raise ValueError(
            f'{path}: "free_pool_feed_mode" must be one of {VALID_FREE_POOL_FEED_MODES}'
        )
    split_yt = raw.get('free_split_youtube_to_proxy', False)
    if not isinstance(split_yt, bool):
        raise ValueError(f'{path}: "free_split_youtube_to_proxy" must be a boolean')
    return TierPolicy(
        owner_only_nodes=_policy_str_tuple(raw, 'owner_only_nodes', path=path),
        owner_only_groups=_policy_str_tuple(raw, 'owner_only_groups', path=path),
        limited_nodes=_policy_str_tuple(raw, 'limited_nodes', path=path),
        limited_prefixes=_policy_str_tuple(raw, 'limited_prefixes', path=path),
        limited_name_patterns=_policy_str_tuple(raw, 'limited_name_patterns', path=path),
        free_specialty_groups=_policy_str_tuple(
            raw, 'free_specialty_groups', DEFAULT_FREE_SPECIALTY_GROUPS, path=path
        ),
        free_pool_feed_mode=mode.strip(),
        free_split_youtube_to_proxy=split_yt,
    )


def _rule_target(rule: Any) -> Optional[str]:
    parts = [x.strip() for x in str(rule).split(',')]
    if len(parts) < 2:
        return None
    if parts[0].upper() == 'MATCH':
        return parts[1]
    if len(parts) < 3:
        return None
    if parts[-1].lower() in ('no-resolve', 'src') and len(parts) >= 4:
        return parts[-2]
    return parts[-1]


def strip_owner_only_groups_and_rules(
    groups: List[Any],
    rules: List[Any],
    owner_only_groups: Tuple[str, ...],
) -> Tuple[List[Any], List[Any]]:
    """Remove owner-only groups, group references, and rules targeting them."""
    drop_groups = {str(g).strip() for g in (owner_only_groups or ()) if str(g).strip()}
    if not drop_groups:
        return list(groups or []), list(rules or [])
    kept_groups = [
        g for g in (groups or [])
        if not (isinstance(g, dict) and str(g.get('name') or '') in drop_groups)
    ]
    kept_groups = prune_groups(kept_groups, drop_groups)
    kept_rules = [r for r in (rules or []) if _rule_target(r) not in drop_groups]
    return kept_groups, kept_rules


_YOUTUBE_MEDIA_DOMAINS = frozenset({
    'youtube.com', 'googlevideo.com', 'ytimg.com', 'youtu.be',
    'ggpht.com', 'gvt0.com', 'gvt1.com', 'gvt2.com', 'gvt3.com',
})


def rewrite_youtube_rules_to_target(
    rules: List[Any],
    specialty_groups: Tuple[str, ...],
    target: str = 'PROXY',
) -> List[Any]:
    """Rewrite YouTube media rules from specialty groups to ``target`` (keeps accounts.youtube.com)."""
    spec = set(specialty_groups or ())
    if not spec:
        return list(rules or [])
    out: List[Any] = []
    for r in rules or []:
        parts = [x.strip() for x in str(r).split(',')]
        if (
            len(parts) >= 3
            and parts[0].upper() in ('DOMAIN', 'DOMAIN-SUFFIX')
            and parts[1].lower() in _YOUTUBE_MEDIA_DOMAINS
            and parts[2] in spec
        ):
            parts[2] = target
            out.append(','.join(parts))
        else:
            out.append(r)
    return out


def apply_free_tier_policy(
    picked: List[Dict[str, Any]],
    groups: List[Any],
    rules: List[Any],
    policy: TierPolicy,
    *,
    relay_hops: set,
) -> Tuple[List[Dict[str, Any]], List[Any], List[Any], set]:
    """Isolate limited nodes out of PROXY/AUTO while preserving specialty groups."""
    match_target = _match_target(rules or [])
    cur_rules = (
        rewrite_youtube_rules_to_target(rules or [], policy.free_specialty_groups, match_target)
        if policy.free_split_youtube_to_proxy
        else list(rules or [])
    )
    cur_groups: List[Any] = [
        dict(g, proxies=list(g['proxies']))
        if isinstance(g, dict) and isinstance(g.get('proxies'), list)
        else (dict(g) if isinstance(g, dict) else g)
        for g in (groups or [])
    ]
    limited_proxies = {
        str(p['name'])
        for p in picked
        if isinstance(p, dict)
        and p.get('name')
        and str(p['name']) not in relay_hops
        and policy.is_limited_node(str(p['name']))
    }
    group_names = {str(g.get('name')) for g in cur_groups if isinstance(g, dict) and g.get('name')}
    specialty_set = set(policy.free_specialty_groups) & group_names
    protected_groups = specialty_set | {match_target, 'AUTO', SUBSCRIBER_RELAY_MESH_GROUP}
    builtins = {'DIRECT', 'REJECT'}

    limited_only_groups: set = set()
    changed = True
    while changed:
        changed = False
        limited_all = limited_proxies | limited_only_groups
        for p in picked:
            if not isinstance(p, dict):
                continue
            pname = str(p.get('name') or '')
            if not pname or pname in relay_hops or pname in limited_proxies:
                continue
            dp = str(p.get('dialer-proxy') or '')
            if dp and dp in limited_all:
                limited_proxies.add(pname)
                changed = True
        limited_all = limited_proxies | limited_only_groups
        for g in cur_groups:
            if not isinstance(g, dict):
                continue
            gname = str(g.get('name') or '')
            if not gname or gname in protected_groups or gname in limited_only_groups:
                continue
            if g.get('use'):
                continue
            members = [str(m) for m in (g.get('proxies') or []) if str(m) not in builtins]
            if members and all(m in limited_all for m in members):
                limited_only_groups.add(gname)
                changed = True

    limited_all = limited_proxies | limited_only_groups
    if limited_all:
        cur_groups = [
            (
                dict(g, proxies=([m for m in g['proxies'] if str(m) not in limited_all] or ['DIRECT']))
                if (
                    isinstance(g, dict)
                    and isinstance(g.get('proxies'), list)
                    and str(g.get('name') or '') not in specialty_set
                    and str(g.get('name') or '') not in limited_only_groups
                    and str(g.get('name') or '') != SUBSCRIBER_RELAY_MESH_GROUP
                )
                else g
            )
            for g in cur_groups
        ]

    groups_by_name = {str(g.get('name')): g for g in cur_groups if isinstance(g, dict) and g.get('name')}
    proxies_by_name = {str(p.get('name')): p for p in picked if isinstance(p, dict) and p.get('name')}
    skip_expand = {match_target, 'AUTO', 'DIRECT', 'REJECT', SUBSCRIBER_RELAY_MESH_GROUP}

    required_groups: set = set()
    required_proxies: set = set()
    queue: List[str] = list(specialty_set)
    visited_groups: set = set()
    visited_dialers: set = set()

    def _follow_dialers(proxy_name: str) -> None:
        cur_name = proxy_name
        while cur_name and cur_name not in visited_dialers:
            visited_dialers.add(cur_name)
            node = proxies_by_name.get(cur_name)
            if node is None:
                break
            dp = str(node.get('dialer-proxy') or '')
            if not dp or dp in skip_expand:
                break
            if dp in proxies_by_name:
                required_proxies.add(dp)
                cur_name = dp
            elif dp in groups_by_name:
                if dp not in visited_groups:
                    queue.append(dp)
                break
            else:
                break

    while queue:
        gname = queue.pop(0)
        if gname in visited_groups or gname in skip_expand:
            continue
        grp = groups_by_name.get(gname)
        if grp is None:
            continue
        visited_groups.add(gname)
        if gname not in specialty_set:
            required_groups.add(gname)
        for member in (grp.get('proxies') or []):
            m = str(member)
            if not m or m in skip_expand:
                continue
            if m in groups_by_name:
                if m not in visited_groups:
                    queue.append(m)
            elif m in proxies_by_name:
                required_proxies.add(m)
                _follow_dialers(m)

    keep_limited = limited_proxies & required_proxies
    drop_limited = limited_proxies - keep_limited
    keep_limited_groups = limited_only_groups & required_groups
    drop_limited_groups = limited_only_groups - keep_limited_groups

    new_picked = [
        p for p in picked
        if not (isinstance(p, dict) and str(p.get('name') or '') in drop_limited)
    ]
    next_groups: List[Any] = []
    for g in cur_groups:
        if not isinstance(g, dict):
            next_groups.append(g)
            continue
        gname = str(g.get('name') or '')
        if gname in drop_limited_groups:
            continue
        if gname in keep_limited_groups:
            next_groups.append(dict(g, hidden=True))
        else:
            next_groups.append(g)

    to_prune = drop_limited | drop_limited_groups
    if to_prune:
        next_groups = prune_subscriber_groups(next_groups, to_prune, cur_rules)
    return new_picked, next_groups, cur_rules, (keep_limited | keep_limited_groups)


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
