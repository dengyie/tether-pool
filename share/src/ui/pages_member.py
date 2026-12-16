"""Member SSR pages: dashboard, reveal, live nodes status, usage detail."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from ui.qr import qr_svg
from ui.shell import (
    VISIBLE_BRAND,
    _client_links,
    _next_reset,
    _qr_targets,
    _shell,
    sanitize_user_summary,
)

_DASHBOARD_ERR_TEXT = {
    'disabled': '账号已停用，无法下载配置',
    'expired': '账号已到期，无法下载配置',
    'quota_exceeded': '本期流量已用完，无法下载配置',
}


def _build_client_links(url: str) -> List[Dict[str, str]]:
    if not url:
        return []
    return [{'name': name, 'href': href} for name, href in _client_links(url)]


def _build_qr_targets(url: str) -> List[Dict[str, str]]:
    if not url:
        return []
    out: List[Dict[str, str]] = []
    for key, label, payload, desc in _qr_targets(url):
        try:
            svg = qr_svg(payload, label=f'{label}订阅二维码')
        except ValueError:
            continue
        out.append({
            'key': key,
            'label': label,
            'payload': payload,
            'desc': desc,
            'svg': svg,
        })
    return out


def dashboard_page(user: Dict[str, Any], csrf: str, *, status_reason: str = '',
                   masked_url: str = '', sub_url: str = '', sub_kind: str = 'token',
                   node_count: int = 0, last_used: int = 0,
                   export_url: str = '', msg: str = '', err: str = '',
                   pool_showcase: Optional[Dict[str, Any]] = None) -> str:
    del masked_url  # unused in React UI; kept in signature for caller compatibility
    u = user or {}
    reset_day = int(u.get('reset_day', 1) or 1)
    role = str(u.get('role') or 'user')
    norm_role = role if role in ('user', 'admin') else 'user'
    link_base = sub_url or export_url
    payload = {
        'page': 'dashboard',
        'role': norm_role,
        'logoutCsrf': str(csrf or ''),
        'csrf': str(csrf or ''),
        'user': sanitize_user_summary(u),
        'statusReason': str(status_reason or ''),
        'subUrl': str(sub_url or ''),
        'subKind': str(sub_kind or 'token'),
        'exportUrl': str(export_url or ''),
        'clientLinks': _build_client_links(link_base),
        'qrTargets': _build_qr_targets(sub_url),
        'nodeCount': int(node_count or 0),
        'lastUsed': int(last_used or 0),
        'cycleStart': int(u.get('cycle_start') or 0),
        'nextReset': _next_reset(reset_day),
        'resetDay': reset_day,
        'msg': str(msg or ''),
        'err': str(_DASHBOARD_ERR_TEXT.get(err, err) or ''),
        'poolShowcase': pool_showcase,
    }
    return _shell(f'{VISIBLE_BRAND} · 用户中心', payload)


def reveal_page(url: str, *, back: str = '/dashboard',
                title_note: str = '', role: str = 'user',
                logout_csrf: str = '') -> str:
    """Display of a freshly minted subscription URL."""
    norm_role = role if role in ('user', 'admin') else 'user'
    payload = {
        'page': 'reveal',
        'role': norm_role,
        'logoutCsrf': str(logout_csrf or ''),
        'url': str(url or ''),
        'back': str(back or '/dashboard'),
        'titleNote': str(title_note or ''),
        'clientLinks': _build_client_links(url),
        'qrTargets': _build_qr_targets(url),
    }
    return _shell(f'{VISIBLE_BRAND} · 订阅链接', payload)


def _sanitize_page_latency(value: Optional[float]) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        f_val = float(value)
        if math.isfinite(f_val) and f_val >= 0.0:
            return round(f_val, 1)
    return None


def nodes_page(nodes: List[Dict[str, Any]], error: str, *, active: str = 'nodes',
               role: str = 'user', logout_csrf: str = '',
               aligned: Any = None, aligned_at: str = '',
               pool_p50_latency_ms: Optional[float] = None,
               pool_p90_latency_ms: Optional[float] = None) -> str:
    del active  # React AppShell binds active='nodes' directly
    norm_role = role if role in ('user', 'admin') else 'user'
    safe_nodes: List[Dict[str, Any]] = []
    for n in nodes or ():
        item: Dict[str, Any] = {
            'name': str(n.get('name') or ''),
            'type': str(n.get('type') or ''),
        }
        if 'status' in n and n['status'] is not None:
            item['status'] = str(n['status'])
        if 'alive' in n:
            item['alive'] = bool(n['alive'])
        if 'delay' in n:
            raw_delay = n['delay']
            if (isinstance(raw_delay, (int, float))
                    and not isinstance(raw_delay, bool)
                    and math.isfinite(float(raw_delay))):
                item['delay'] = raw_delay
            else:
                item['delay'] = None
        if 'fails' in n and n['fails'] is not None:
            item['fails'] = int(n['fails'])
        if 'udp' in n:
            item['udp'] = bool(n['udp'])
        raw_src = str(n.get('source') or '').strip().lower()
        if raw_src in ('ip-pool', 'core'):
            item['source'] = raw_src
        elif item['name'].startswith('[ip-pool] '):
            item['source'] = 'ip-pool'
        else:
            item['source'] = 'core'
        safe_nodes.append(item)

    payload = {
        'page': 'nodes',
        'role': norm_role,
        'logoutCsrf': str(logout_csrf or ''),
        'nodes': safe_nodes,
        'error': str(error or ''),
        'aligned': bool(aligned) if aligned is not None else None,
        'alignedAt': str(aligned_at or ''),
        'pool_p50_latency_ms': _sanitize_page_latency(pool_p50_latency_ms),
        'pool_p90_latency_ms': _sanitize_page_latency(pool_p90_latency_ms),
    }
    return _shell(f'{VISIBLE_BRAND} · 节点现状', payload)


def usage_page(user: Dict[str, Any], csrf: str, target_name: str,
               detail: Dict[str, Any], *, status_reason: str = '',
               is_admin: bool = False, days: int = 14,
               msg: str = '', err: str = '', actor_role: str = '') -> str:
    """Self-service traffic breakdown: daily trend + per-node table."""
    u = user or {}
    raw_total = (detail or {}).get('total') or {}
    raw_daily = (detail or {}).get('daily') or []
    raw_by_node = (detail or {}).get('by_node') or []
    safe_detail = {
        'total': {
            'up': int(raw_total.get('up') or 0),
            'down': int(raw_total.get('down') or 0),
        },
        'daily': [
            {
                'date': str(d.get('date') or ''),
                'up': int(d.get('up') or 0),
                'down': int(d.get('down') or 0),
            }
            for d in raw_daily
        ],
        'by_node': [
            {
                'node': str(r.get('node') or ''),
                'up': int(r.get('up') or 0),
                'down': int(r.get('down') or 0),
            }
            for r in raw_by_node
        ],
    }
    user_role = str(u.get('role') or 'user')
    norm_user_role = user_role if user_role in ('user', 'admin') else 'user'
    eff_actor_role = str(actor_role or norm_user_role)
    payload = {
        'page': 'usage',
        'role': norm_user_role,
        'actorRole': eff_actor_role,
        'logoutCsrf': str(csrf or ''),
        'csrf': str(csrf or ''),
        'isAdmin': bool(is_admin),
        'targetName': str(target_name or ''),
        'user': sanitize_user_summary(u),
        'statusReason': str(status_reason or ''),
        'days': int(days or 14),
        'detail': safe_detail,
        'msg': str(msg or ''),
        'err': str(_DASHBOARD_ERR_TEXT.get(err, err) or ''),
    }
    return _shell(f'{VISIBLE_BRAND} · 流量明细', payload)
