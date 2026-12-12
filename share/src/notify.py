#!/usr/bin/env python3
"""Reminder emails for mango-share (quota / expiry), via one-mail.

CLI: python3 notify.py check-reminders [--dry-run]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from share_constants import public_host, state_dir
from state_backup import rotate_log_if_large, snapshot
import store_io
import users as us

REMIND_EXPIRY_DAYS = 7
REMIND_QUOTA_PCT = 85
REMIND_COOLDOWN = 7 * 24 * 3600
STATE_FILE = 'notify_state.json'


def state_file(env: Optional[Dict[str, str]] = None) -> Path:
    env = env or os.environ
    return state_dir(env) / STATE_FILE


def _log_path(env: Optional[Dict[str, str]] = None) -> Path:
    env = env or os.environ
    return state_dir(env) / 'notify.log'


def one_mail_configured(env: Optional[Dict[str, str]] = None) -> bool:
    env = env or os.environ
    return bool(env.get('ONE_MAIL_API_BASE')) and bool(env.get('ONE_MAIL_SEND_TOKEN'))


def send_mail(to: str, subject: str, html_body: str,
              env: Optional[Dict[str, str]] = None) -> Tuple[bool, str]:
    """Send via one-mail; without a configured token, log the would-be mail
    instead and report False so callers keep the dedup state untouched."""
    env = env or os.environ
    if not to or '@' not in to:
        return False, 'no recipient address'
    base = env.get('ONE_MAIL_API_BASE', '')
    token = env.get('ONE_MAIL_SEND_TOKEN', '')
    entry = {'at': int(time.time()), 'to': to, 'subject': subject}
    if not base or not token:
        entry['transport'] = 'log(unconfigured)'
        _append_log(entry, env)
        return False, 'one-mail not configured'
    body = json.dumps({
        'token': token,
        'from_name': 'mango-connect',
        'to_mail': to,
        'to_name': to.split('@', 1)[0],
        'subject': subject,
        'content': html_body,
        'is_html': True,
    }).encode('utf-8')
    req = urllib.request.Request(
        base.rstrip('/') + '/external/api/send_mail', data=body,
        headers={'Content-Type': 'application/json',
                 'User-Agent': 'mango-share-notify/1'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            entry['status'] = resp.status
            ok = 200 <= resp.status < 300
            msg = f'status {resp.status}'
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(256).decode('utf-8', 'replace')
        finally:
            e.close()
        entry.update(status=e.code, detail=detail)
        _append_log(entry, env)
        return False, f'HTTP {e.code}'
    except OSError as e:
        entry['detail'] = str(e)[:256]
        _append_log(entry, env)
        return False, str(e)[:128]
    _append_log(entry, env)
    return ok, msg


def _append_log(entry: Dict[str, Any], env: Optional[Dict[str, str]] = None) -> None:
    p = _log_path(env)
    try:
        store_io.append_jsonl_locked(
            p, [json.dumps(entry, ensure_ascii=False)], rotate_fn=rotate_log_if_large)
    except OSError as e:
        sys.stderr.write(f'mango-share WARN notify log append failed: {e!r}\n')


def _load_state(path: Path) -> Dict[str, int]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: Dict[str, int]) -> None:
    snapshot(path)
    store_io.atomic_write_text(
        path,
        json.dumps(state, ensure_ascii=False, indent=2) + '\n',
        mode=0o640,
        preserve_owner=True,
        owner_from_parent=True,
        fsync=False,
        prefix='notify-state-',
    )


def pending_reminders(records: List[Dict[str, Any]],
                      now: Optional[int] = None) -> List[Tuple[Dict[str, Any], str, str]]:
    """(user, kind, subject) pairs that currently deserve a reminder."""
    now = int(now or time.time())
    out: List[Tuple[Dict[str, Any], str, str]] = []
    for r in records:
        if r.get('status') != 'active':
            continue
        probe = dict(r)
        us.monthly_reset(probe, now)
        expire = int(probe.get('expire_ts') or 0)
        if expire and 0 < expire - now <= REMIND_EXPIRY_DAYS * 86400:
            days = max(1, (expire - now) // 86400)
            out.append((probe, 'expiry', f'【mango-connect】订阅将于 {days} 天后到期'))
        quota = int(probe.get('quota_bytes') or 0)
        used = int(probe.get('used_bytes') or 0)
        if quota and used >= quota * REMIND_QUOTA_PCT // 100:
            pct = min(100, used * 100 // quota)
            out.append((probe, 'quota', f'【mango-connect】本期流量已用 {pct}%'))
    return out


def check_reminders(path: Path, dry_run: bool = False,
                    env: Optional[Dict[str, str]] = None,
                    now: Optional[int] = None) -> Dict[str, Any]:
    """Scan accounts, send due reminders, persist dedup state."""
    env = env or os.environ
    now = int(now or time.time())
    state_path = path.parent / STATE_FILE
    with us.locked(state_path):
        state = _load_state(state_path)
        records = us.load(path)
        sent, skipped_cooldown, skipped_noemail = [], [], []
        try:
            for rec, kind, subject in pending_reminders(records, now):
                key = f"{rec['id']}:{kind}"
                last = state.get(key, 0)
                if now - last < REMIND_COOLDOWN:
                    skipped_cooldown.append(key)
                    continue
                email = str(rec.get('email') or '')
                if not email or '@' not in email:
                    skipped_noemail.append(key)
                    continue
                body = _mail_body(rec, kind, now, env=env)
                if dry_run:
                    sent.append({'key': key, 'dry': True})
                    continue
                ok, detail = send_mail(email, subject, body, env)
                if ok:
                    state[key] = now
                    sent.append({'key': key, 'to': email})
                else:
                    skipped_noemail.append(f'{key} ({detail})')
        finally:
            if not dry_run:
                _save_state(state_path, state)
    return {'sent': sent, 'cooldown': skipped_cooldown,
            'unsent': skipped_noemail, 'dry_run': dry_run}


def _mail_body(rec: Dict[str, Any], kind: str, now: int,
               env: Optional[Dict[str, str]] = None) -> str:
    expire = int(rec.get('expire_ts') or 0)
    quota = int(rec.get('quota_bytes') or 0)
    used = int(rec.get('used_bytes') or 0)
    if kind == 'expiry':
        rows = (f'<p>你的订阅账号将于 <strong>{time.strftime("%Y-%m-%d", time.localtime(expire))}</strong> '
                f'到期。到期后订阅将停止服务，如需续期请联系分享者。</p>')
    else:
        rows = (f'<p>本期流量已使用 <strong>{us.fmt_bytes(used)} / {us.fmt_bytes(quota)}</strong>。'
                f'达到配额后订阅将暂停，下个周期自动恢复。</p>')
    host = html.escape(public_host(env))
    return (f'<div style="font-family:sans-serif;max-width:560px">'
            f'<h2 style="color:#c2410c">mango-connect 订阅提醒</h2>{rows}'
            f'<p>登录管理：<a href="{host}/login">{host}/login</a></p>'
            f'<p style="color:#888;font-size:12px">此为系统提醒，请勿回复。'
            f'账号：{html.escape(str(rec.get("username", "")))}</p></div>')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('check-reminders', help='send due quota/expiry reminders')
    p.add_argument('--dry-run', action='store_true', help='list what would be sent')
    args = ap.parse_args()
    result = check_reminders(us.users_file(), dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
