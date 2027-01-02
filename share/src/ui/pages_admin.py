"""Admin SSR pages: user/quota console and append-only audit log."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

import users as _users
from ui.shell import VISIBLE_BRAND, _shell


def _admin_user_row(
    u: Dict[str, Any],
    tokens_by_id: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Map a raw user record into a sanitized AdminUserRow without secret fields."""
    tinfo = tokens_by_id.get(str(u.get('token_id') or '')) or {}
    return {
        'id': str(u.get('id') or ''),
        'username': str(u.get('username') or ''),
        'role': str(u.get('role') or 'user'),
        'plan': _users.effective_plan(u),
        'status': str(u.get('status') or 'active'),
        'email': str(u.get('email') or ''),
        'notes': str(u.get('notes') or ''),
        'quotaBytes': int(u.get('quota_bytes') or 0),
        'usedBytes': int(u.get('used_bytes') or 0),
        'expireTs': int(u.get('expire_ts') or 0),
        'resetDay': int(u.get('reset_day', 1) or 1),
        'lastUsed': int(tinfo.get('last_used') or 0),
    }


def audit_page(entries: Iterable[Dict[str, Any]], q: str,
               logout_csrf: str = '') -> str:
    rows: List[Dict[str, Any]] = []
    for e in entries or ():
        detail = {
            k: v for k, v in e.items()
            if k not in ('at', 'actor', 'action', 'target', 'ip')
        }
        item: Dict[str, Any] = {
            'at': int(e.get('at') or 0),
            'actor': str(e.get('actor') or ''),
            'action': str(e.get('action') or ''),
            'target': str(e.get('target') or ''),
            'ip': str(e.get('ip') or ''),
        }
        if detail:
            item['detail'] = detail
        rows.append(item)
    payload = {
        'page': 'audit',
        'role': 'admin',
        'logoutCsrf': str(logout_csrf or ''),
        'entries': rows,
        'q': str(q or ''),
    }
    return _shell(f'{VISIBLE_BRAND} · 审计', payload)


def admin_page(users: Iterable[Dict[str, Any]], tokens_by_id: Dict[str, Dict[str, Any]],
               csrf: str, *, msg: str = '', err: str = '', q: str = '',
               expiring: Optional[Iterable[Dict[str, Any]]] = None,
               near_quota: Optional[Iterable[Dict[str, Any]]] = None,
               pool_showcase: Optional[Dict[str, Any]] = None) -> str:
    tmap = tokens_by_id or {}
    user_rows = [_admin_user_row(u, tmap) for u in (users or ())]
    expiring_rows = [_admin_user_row(u, tmap) for u in (expiring or ())]
    near_quota_rows = [_admin_user_row(u, tmap) for u in (near_quota or ())]
    active_n = sum(1 for u in user_rows if u['status'] != 'disabled')
    csrf_str = str(csrf or '')
    payload = {
        'page': 'admin',
        'role': 'admin',
        'logoutCsrf': csrf_str,
        'csrf': csrf_str,
        'users': user_rows,
        'expiring': expiring_rows,
        'nearQuota': near_quota_rows,
        'q': str(q or ''),
        'msg': str(msg or ''),
        'err': str(err or ''),
        'totalCount': len(user_rows),
        'activeCount': active_n,
        'poolShowcase': pool_showcase,
    }
    return _shell(f'{VISIBLE_BRAND} · 管理', payload)
