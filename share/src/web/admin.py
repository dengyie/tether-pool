"""Admin web routes and node-agent traffic ingest endpoint."""

from __future__ import annotations

import csv as _csv
import io as _io
import json
import time
from urllib.parse import parse_qs, quote, urlsplit

import pool_admin
import tokens as token_store
import users

from .base import _csv_cell, _html_security_headers


class AdminRoutesMixin:
    def _require_admin(self) -> dict | None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return None
        if user.get('role') != 'admin':
            self._send(403, b'{"error":"admin only"}')
            return None
        return user

    def _serve_admin(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        if user.get('role') != 'admin':
            self._redirect('/dashboard?err=' + quote('仅管理员可访问管理页'))
            return
        tok, setc = self._csrf_pair()
        query = parse_qs(urlsplit(self.path).query)
        msg = (query.get('msg') or [''])[0]
        err = (query.get('err') or [''])[0]
        q = (query.get('q') or [''])[0].strip().lower()
        records = users.load_cached(users.users_file())
        now = int(time.time())
        expiring = [u for u in records if u.get('status') == 'active'
                    and 0 < int(u.get('expire_ts') or 0) - now <= 7 * 86400]
        near_quota = []
        for u in records:
            if u.get('status') != 'active':
                continue
            quota = int(u.get('quota_bytes') or 0)
            if quota <= 0:
                continue
            probe = dict(u)
            users.monthly_reset(probe, now)
            if int(probe.get('used_bytes', 0) or 0) * 100 >= quota * 85:
                near_quota.append(u)
        if q:
            records = [r for r in records
                       if q in str(r.get('username', '')).lower()
                       or q in str(r.get('notes', '')).lower()
                       or q in str(r.get('email', '')).lower()]
        tokens_by_id = {}
        try:
            tfile = token_store.token_file()
            last_map = token_store.last_used_map(tfile)
            for t in token_store.load_cached(tfile):
                tid = str(t.get('id') or '')
                tokens_by_id[tid] = dict(t, last_used=int(last_map.get(tid) or t.get('last_used') or 0))
        except Exception:
            pass
        try:
            showcase = pool_admin.fetch_public_pool_showcase(self._ctx.state)
        except Exception:
            showcase = None
        html_body = self._ctx.pages.admin_page(
            records, tokens_by_id, tok, msg=msg, err=err,
            q=q, expiring=expiring, near_quota=near_quota,
            pool_showcase=showcase)
        self._send_authed_html(html_body, user, setc)

    def _serve_admin_audit(self, export: bool = False) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        if user.get('role') != 'admin':
            self._redirect('/dashboard?err=' + quote('仅管理员可访问审计页'))
            return
        tok, setc = self._csrf_pair()
        query = parse_qs(urlsplit(self.path).query)
        q = (query.get('q') or [''])[0].strip().lower()
        entries: list = []
        log_path = users.audit_file()
        if log_path.exists():
            for line in log_path.read_text(encoding='utf-8').splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if q and q not in json.dumps(e, ensure_ascii=False).lower():
                    continue
                entries.append(e)
        entries.reverse()  # newest first
        if export:
            buf = _io.StringIO()
            w = _csv.writer(buf)
            w.writerow(['time', 'actor', 'action', 'target', 'ip', 'detail'])
            for e in entries[:2000]:
                detail = {k: v for k, v in e.items()
                          if k not in ('at', 'actor', 'action', 'target', 'ip')}
                w.writerow([_csv_cell(c) for c in (
                    time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e.get('at', 0))),
                    e.get('actor', ''), e.get('action', ''), e.get('target', ''),
                    e.get('ip', ''), json.dumps(detail, ensure_ascii=False))])
            self._send(200, buf.getvalue().encode('utf-8'),
                       ctype='text/csv; charset=utf-8',
                       headers=[('Content-Disposition', 'attachment; filename=audit.csv'),
                                ('Cache-Control', 'no-store')])
            return
        html_body = self._ctx.pages.audit_page(entries[:500], q, logout_csrf=tok)
        self._send_authed_html(html_body, user, setc)

    def _post_admin_create(self, form: dict) -> None:
        admin = self._require_admin()
        if admin is None:
            return
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        username = self._field(form, 'username').strip().lower()
        password = self._field(form, 'password')
        email = self._field(form, 'email').strip().lower()
        email_err = users.validate_email(email)
        if email_err:
            self._redirect('/admin?err=' + quote(email_err))
            return
        try:
            quota_gb = self._num(self._field(form, 'quota_gb'), 0, 1 << 20)
            expire_days = int(self._num(self._field(form, 'expire_days'), 0, 36500))
            reset_day = int(self._num(self._field(form, 'reset_day'), 1, 31))
        except ValueError:
            self._redirect('/admin?err=' + quote('配额/有效期/重置日格式不正确'))
            return
        raw_plan = self._field(form, 'plan').strip().lower()
        plan = raw_plan or 'free'
        if plan not in users.VALID_PLANS:
            self._redirect('/admin?err=' + quote('套餐类型仅支持 free 或 paid'))
            return
        notes = self._field(form, 'notes').strip()
        if quota_gb < 0 or expire_days < 0:
            self._redirect('/admin?err=' + quote('配额/有效期天数不能为负数'))
            return
        try:
            rec = users.create_user(
                users.users_file(), username, password,
                plan=plan,
                quota_bytes=int(quota_gb * (1 << 30)) if quota_gb > 0 else 0,
                reset_day=reset_day,
                expire_ts=int(time.time() + expire_days * 86400) if expire_days > 0 else 0,
                email=email, notes=notes)
        except ValueError as e:
            self._redirect('/admin?err=' + quote(str(e)))
            return
        except users.ScryptBusy:
            self._redirect('/admin?err=' + quote('系统繁忙，请稍后再试'))
            return
        user_id = rec['id']
        tokens_path = token_store.token_file()
        users_path = users.users_file()
        with users.locked(users_path):
            tok_rec, plaintext = token_store.create_token(
                tokens_path, rec['username'], owner=user_id,
                secret=users.load_secret())
            try:
                all_records = users.load(users_path)
                created = users.find_by_id(all_records, user_id)
                if created is not None:
                    created['token_id'] = tok_rec['id']
                    users.save(users_path, all_records)
            except Exception:
                token_store.revoke_by_id(tokens_path, tok_rec['id'])
                raise
        self._audit(admin['username'], 'user.create', target=username,
                    plan=plan, quota_gb=quota_gb, expire_days=expire_days, reset_day=reset_day)
        url = f'{self._ctx.pages.public_host()}/sub/{plaintext}'
        body = self._ctx.pages.reveal_page(
            url, back='/admin', title_note=f'新用户 {username}',
            role='admin', logout_csrf=self._field(form, 'csrf')).encode('utf-8')
        self._send(200, body, ctype='text/html; charset=utf-8',
                   headers=[('Cache-Control', 'no-store'), *_html_security_headers()])

    def _post_admin_action(self, uid: str, form: dict) -> None:
        admin = self._require_admin()
        if admin is None:
            return
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        action = self._field(form, 'action')
        raw_value = self._field(form, 'value')
        value = raw_value.strip()
        try:
            records = users.load_cached(users.users_file())
            target = users.find_by_id(records, uid)
            if target is None:
                self._redirect('/admin?err=' + quote('用户不存在'))
                return
            if action == 'set-quota':
                gb = self._num(value, 0, 1 << 20)
                if gb < 0:
                    self._redirect('/admin?err=' + quote('配额不能为负数（0 = 不限量）'))
                    return
                users.update_user(users.users_file(), uid,
                                  lambda r: r.update(quota_bytes=int(gb * (1 << 30)) if gb > 0 else 0))
                self._audit(admin['username'], 'user.set-quota',
                            target=target['username'], value=gb)
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 配额已更新'))
            elif action == 'set-expire':
                days = int(self._num(value, 0, 36500))
                if days < 0:
                    self._redirect('/admin?err=' + quote('天数不能为负数（0 = 不限）'))
                    return
                expire = int(time.time() + days * 86400) if days > 0 else 0
                users.update_user(users.users_file(), uid,
                                  lambda r: r.update(expire_ts=expire))
                self._audit(admin['username'], 'user.set-expire',
                            target=target['username'], value=days)
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 到期时间已更新'))
            elif action == 'reset-password':
                users.set_password(users.users_file(), uid, raw_value)
                self._audit(admin['username'], 'user.reset-password',
                            target=target['username'])
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 密码已重置，该用户登录已全部失效'))
            elif action == 'regen-token':
                plaintext = self._rotate_user_token(target, actor=admin['username'])
                url = f'{self._ctx.pages.public_host()}/sub/{plaintext}'
                body = self._ctx.pages.reveal_page(
                    url, back='/admin', title_note=f'用户 {target["username"]} 的新订阅',
                    role='admin', logout_csrf=self._field(form, 'csrf')).encode('utf-8')
                self._send(200, body, ctype='text/html; charset=utf-8',
                           headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
            elif action == 'set-email':
                email_err = users.validate_email(value.strip().lower())
                if email_err and value.strip():
                    self._redirect('/admin?err=' + quote(email_err))
                    return
                users.update_user(users.users_file(), uid,
                                  lambda r: r.update(email=value.strip().lower()))
                self._audit(admin['username'], 'user.set-email',
                            target=target['username'])
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 邮箱已更新'))
            elif action == 'set-plan':
                plan = value.lower()
                if plan not in users.VALID_PLANS:
                    self._redirect('/admin?err=' + quote('套餐类型仅支持 free 或 paid'))
                    return
                users.set_plan(users.users_file(), uid, plan)
                self._audit(admin['username'], 'user.set-plan',
                            target=target['username'], value=plan)
                label = '付费版' if plan == 'paid' else '免费版'
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 套餐已切换为 {label}'))
            elif action in ('disable', 'enable'):
                status = 'disabled' if action == 'disable' else 'active'
                users.set_status(users.users_file(), uid, status)
                self._audit(admin['username'], f'user.{action}',
                            target=target['username'])
                label = '停用' if action == 'disable' else '启用'
                self._redirect('/admin?msg=' + quote(f'[{target["username"]}] 已{label}'))
            else:
                self._redirect('/admin?err=' + quote('未知操作'))
        except (ValueError, KeyError) as e:
            self._redirect('/admin?err=' + quote(str(e)))
        except users.ScryptBusy:
            self._redirect('/admin?err=' + quote('系统繁忙，请稍后再试'))

    def _post_ingest(self, raw: bytes) -> None:
        bearer = (self.headers.get('Authorization') or '').removeprefix('Bearer ').strip()
        rec = token_store.verify(token_store.nodes_file(), bearer) if bearer else None
        if rec is None:
            self._ctx.constant_delay()
            self._send(401, json.dumps({'error': 'invalid node token'}).encode())
            return
        ctype = (self.headers.get('Content-Type') or '').lower()
        try:
            if 'json' in ctype and raw:
                data = json.loads(raw.decode('utf-8', 'replace'))
                if not isinstance(data, dict):
                    raise ValueError('expected a JSON object')
                node = str(data.get('node') or 'unknown-node')[:64]
                updates = data.get('updates') or []
                batch_id = data.get('batch_id')
            else:
                form = parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
                node = (self._field(form, 'node') or 'unknown-node')[:64]
                updates = json.loads(self._field(form, 'updates') or '[]')
                batch_id = self._field(form, 'batch_id')
        except ValueError as e:
            self._send(400, json.dumps({'error': f'bad payload: {e}'}).encode())
            return
        if not isinstance(updates, list):
            self._send(400, json.dumps({'error': 'updates must be a list'}).encode())
            return
        batch_id = str(batch_id).strip()[:128] if batch_id else None
        try:
            result = users.add_usage(users.users_file(), updates, node,
                                     batch_id=batch_id)
        except ValueError as e:
            self._send(400, json.dumps({'error': f'bad payload: {e}'}).encode())
            return
        token_store.touch(rec, token_store.nodes_file())
        self._send(200, json.dumps({'ok': True, **result}).encode())
