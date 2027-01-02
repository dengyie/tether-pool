"""CLI entrypoints for user account and node-credential management."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time

import users as us


def _prompt_password(reason: str) -> str:
    for _ in range(3):
        p1 = getpass.getpass(f'{reason}: ')
        err = us.validate_password(p1)
        if err:
            print(err)
            continue
        p2 = getpass.getpass('再输入一次确认: ')
        if p1 == p2:
            return p1
        print('两次输入不一致')
    raise SystemExit('密码设置失败')


def cmd_add_admin(args: argparse.Namespace) -> int:
    if args.password_stdin:
        password = sys.stdin.readline().rstrip('\n')
        err = us.validate_password(password)
        if err:
            raise SystemExit(err)
    else:
        password = _prompt_password(f'为 [{args.username}] 设置密码')
    expire_ts = int(time.time()) + args.expire_days * 86400 if args.expire_days else 0
    quota_bytes = int(args.quota_gb * (1 << 30)) if args.quota_gb else 0
    rec = us.create_user(
        us.users_file(), args.username, password, role='admin',
        quota_bytes=quota_bytes, reset_day=args.reset_day,
        expire_ts=expire_ts, notes=args.notes or '')
    us.audit_cli(
        'user.create', target=rec['username'],
        quota_gb=args.quota_gb, expire_days=args.expire_days, role='admin')
    print(f'admin [{rec["username"]}] created (id={rec["id"]})')
    return 0


def cmd_set_quota(args: argparse.Namespace) -> int:
    if args.gb < 0:
        raise SystemExit('配额不能为负数（0 = 不限量）')
    quota_bytes = int(args.gb * (1 << 30)) if args.gb else 0
    rec = us._update_by_name(
        us.users_file(), args.username, lambda r: r.update(quota_bytes=quota_bytes))
    us.audit_cli('user.set-quota', target=rec['username'], value=args.gb)
    print(f'[{rec["username"]}] quota -> {us.usage_view(rec)}')
    return 0


def cmd_set_expire(args: argparse.Namespace) -> int:
    if args.days < 0:
        raise SystemExit('天数不能为负数（--never = 永不过期）')
    expire_ts = 0 if args.never else int(time.time()) + args.days * 86400
    rec = us._update_by_name(
        us.users_file(), args.username, lambda r: r.update(expire_ts=expire_ts))
    us.audit_cli('user.set-expire', target=rec['username'], value=args.days)
    print(f'[{rec["username"]}] expire -> '
          f'{time.strftime("%Y-%m-%d", time.localtime(expire_ts)) if expire_ts else "never"}')
    return 0


def cmd_reset_password(args: argparse.Namespace) -> int:
    if args.password_stdin:
        password = sys.stdin.readline().rstrip('\n')
        err = us.validate_password(password)
        if err:
            raise SystemExit(err)
    else:
        password = _prompt_password(f'为 [{args.username}] 设置新密码')
    rec = us.set_password_by_name(us.users_file(), args.username, password)
    us.audit_cli('user.reset-password', target=rec['username'])
    print(f'[{rec["username"]}] password updated (existing sessions revoked)')
    return 0


def cmd_set_status(args: argparse.Namespace) -> int:
    status = 'disabled' if args.action == 'disable' else 'active'
    with us.locked(us.users_file()):
        records = us.load(us.users_file())
        rec = us.find_by_username(records, args.username)
        if rec is None:
            raise SystemExit(f'user not found: {args.username}')
    rec = us.set_status(us.users_file(), rec['id'], status)
    us.audit_cli(f'user.{args.action}', target=rec['username'])
    print(f'[{rec["username"]}] status -> {status} (sessions revoked)')
    return 0


def cmd_gen_node_users(args: argparse.Namespace) -> int:
    entries = us.ensure_node_credentials(us.users_file(), args.node)
    if args.type == 'vless':
        for e in entries:
            e.pop('password', None)
    us.audit_cli('node.users-assigned', target=args.node, count=len(entries),
                 type=args.type)
    print(json.dumps(entries, ensure_ascii=False, indent=2))
    return 0


def cmd_set_email(args: argparse.Namespace) -> int:
    email = args.email.strip().lower()
    err = us.validate_email(email)
    if err:
        raise SystemExit(f'{err}（留空 = 清除）')
    rec = us._update_by_name(
        us.users_file(), args.username, lambda r: r.update(email=email))
    us.audit_cli('user.set-email', target=rec['username'])
    print(f'[{rec["username"]}] email -> {email or "(cleared)"}')
    return 0


def cmd_rotate_node_credential(args: argparse.Namespace) -> int:
    try:
        rec = us.rotate_node_credential(us.users_file(), args.username, args.node)
    except KeyError as e:
        raise SystemExit(str(e))
    us.audit_cli('user.rotate-node-credential', target=rec['username'], node=args.node)
    print(f'[{rec["username"]}] credential for [{args.node}] rotated '
          f'-> {rec["credentials"][args.node]["uuid"]}')
    print('NOTE: sync the node\'s sing-box config with the new uuid, or that '
          'user loses connectivity on this node.')
    return 0


def cmd_set_plan(args: argparse.Namespace) -> int:
    rec = us.set_plan_by_name(us.users_file(), args.username, args.plan)
    us.audit_cli('user.set-plan', target=rec['username'], value=args.plan)
    print(f'[{rec["username"]}] plan -> {rec["plan"]} (effective={us.effective_plan(rec)})')
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    with us.locked(us.users_file()):
        records = us.load(us.users_file())
    for r in records:
        expire = (time.strftime('%Y-%m-%d', time.localtime(r['expire_ts']))
                  if r.get('expire_ts') else 'never')
        email = r.get('email') or '-'
        print(f'{r["id"]:14} {r["username"]:20} {r.get("role", "user"):6} '
              f'plan={us.effective_plan(r):4} '
              f'{r.get("status", "active"):9} {us.usage_view(r):34} expire={expire} '
              f'token={r.get("token_id") or "-"} {email}')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description='Manage mango-connect user accounts.')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('add-admin', help='create an admin account')
    p.add_argument('username')
    p.add_argument('--password-stdin', action='store_true',
                   help='read the password from stdin (one line) instead of prompting')
    p.add_argument('--quota-gb', type=float, default=0, help='monthly quota GB (0 = unlimited)')
    p.add_argument('--expire-days', type=int, default=0, help='days from now (0 = never)')
    p.add_argument('--reset-day', type=int, default=1, help='monthly reset day 1-28')
    p.add_argument('--notes', default='')
    p.set_defaults(func=cmd_add_admin)

    p = sub.add_parser('set-quota', help='set monthly quota GB (0 = unlimited)')
    p.add_argument('username')
    p.add_argument('gb', nargs='?', type=float, default=0)
    p.set_defaults(func=cmd_set_quota)

    p = sub.add_parser('set-expire', help='set expiry')
    p.add_argument('username')
    p.add_argument('--days', type=int, default=0, help='days from now')
    p.add_argument('--never', action='store_true')
    p.set_defaults(func=cmd_set_expire)

    p = sub.add_parser('reset-password', help='reset a password (prompted)')
    p.add_argument('username')
    p.add_argument('--password-stdin', action='store_true',
                   help='read the new password from stdin (one line)')
    p.set_defaults(func=cmd_reset_password)

    p = sub.add_parser('disable', help='disable an account')
    p.add_argument('username')
    p.set_defaults(func=cmd_set_status, action='disable')

    p = sub.add_parser('enable', help='enable an account')
    p.add_argument('username')
    p.set_defaults(func=cmd_set_status, action='enable')

    p = sub.add_parser('gen-node-users', help='print sing-box users entries for a node (assigns per-user uuids)')
    p.add_argument('node')
    p.add_argument('--type', choices=('vless', 'tuic', 'anytls'), default='vless',
                   help='entry shape: vless{name,uuid} / tuic+anytls{name,uuid,password}')
    p.set_defaults(func=cmd_gen_node_users)

    p = sub.add_parser('set-email', help='set the reminder email for an account')
    p.add_argument('username')
    p.add_argument('email')
    p.set_defaults(func=cmd_set_email)

    p = sub.add_parser('rotate-node-credential', help='replace a user\'s uuid on one node (incident response)')
    p.add_argument('username')
    p.add_argument('node')
    p.set_defaults(func=cmd_rotate_node_credential)

    p = sub.add_parser('set-plan', help='set account plan (free or paid)')
    p.add_argument('username')
    p.add_argument('plan', choices=us.VALID_PLANS)
    p.set_defaults(func=cmd_set_plan)

    p = sub.add_parser('list', help='list accounts')
    p.set_defaults(func=cmd_list)

    args = ap.parse_args()
    return args.func(args)
