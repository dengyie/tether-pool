"""Member & public web routes: landing, login/logout, dashboard, usage, nodes, clients, docs."""

from __future__ import annotations

import json
import sys
import time
from typing import Optional, Tuple
from urllib.parse import parse_qs, quote, urlsplit

import clients
import node_pool
import pool_admin
import render_public
import tokens as token_store
import usage_stats
import users

from .base import _html_security_headers


def _user_has_relay(user: dict) -> bool:
    creds = user.get('credentials') or {}
    return bool((creds.get(render_public.SUBSCRIBER_RELAY_CRED_KEY) or {}).get('uuid'))


def _nodes_pool_latencies_ms(state: object) -> Tuple[Optional[float], Optional[float]]:
    """Resolve sanitized non-secret IP-Pool P50/P90 latencies (ms) for /nodes."""
    try:
        showcase = pool_admin.fetch_public_pool_showcase(state)
    except Exception:
        return None, None
    if not isinstance(showcase, dict) or not showcase.get('pool_reachable'):
        return None, None
    p50: Optional[float] = None
    p90: Optional[float] = None
    se = showcase.get('share_export')
    if isinstance(se, dict):
        p50 = pool_admin._sanitize_latency_ms(se.get('p50_latency_ms'))
        p90 = pool_admin._sanitize_latency_ms(se.get('p90_latency_ms'))
    for key in ('trends_24h', 'trends'):
        tr = showcase.get(key)
        if isinstance(tr, dict):
            if p50 is None:
                p50 = pool_admin._sanitize_latency_ms(tr.get('current_p50_latency_ms'))
            if p90 is None:
                p90 = pool_admin._sanitize_latency_ms(tr.get('current_p90_latency_ms'))
    return p50, p90


class MemberRoutesMixin:
    def _export_url(self, user: dict, ttl: int = 30 * 86400) -> str:
        secret = users.load_secret()
        exp = int(time.time()) + ttl
        generation = str(user.get('token_id') or '')
        sig = users.sign_export(secret, str(user['id']), exp, generation)
        return (f'/sub/export?u={quote(str(user["id"]))}&e={exp}'
                f'&k={quote(generation)}&s={sig}')

    def _provision_user_token(self, user: dict) -> dict:
        minted = False
        with users.locked(users.users_file()):
            records = users.load(users.users_file())
            target = users.find_by_id(records, user['id'])
            if target is None:
                return user
            if not target.get('token_id'):
                rec, _ = token_store.create_token(
                    token_store.token_file(), target['username'],
                    owner=str(target['id']), secret=users.load_secret())
                target['token_id'] = rec['id']
                users.save(users.users_file(), records)
                minted = True
            fresh = dict(target)
        if minted:
            self._audit(user['username'], 'token.provision', target=user['username'])
        return fresh

    def _rotate_user_token(self, user: dict, *, actor: Optional[str] = None) -> str:
        with users.locked(users.users_file()):
            records = users.load(users.users_file())
            target = users.find_by_id(records, user['id'])
            if target is None:
                raise KeyError(f'user not found: {user.get("id")}')
            tokens_path = token_store.token_file()
            old_id = str(target.get('token_id') or '')
            rec, plaintext = token_store.create_token(
                tokens_path, target['username'], owner=str(target['id']),
                secret=users.load_secret())
            try:
                target['token_id'] = rec['id']
                users.save(users.users_file(), records)
            except Exception:
                try:
                    token_store.revoke_by_id(tokens_path, rec['id'])
                except Exception:
                    pass
                raise
            if old_id:
                try:
                    token_store.revoke_by_id(tokens_path, old_id)
                except Exception as exc:
                    sys.stderr.write('mango-share WARN old token revoke failed for %s: %r\n'
                                     % (target['username'], exc))
        self._audit(actor or user['username'], 'token.regen', target=user['username'])
        return plaintext

    def _serve_home(self) -> None:
        user = self._current_user()
        role = str(user.get('role') or 'anon') if user else 'anon'
        state = self._ctx.state
        count = state.effective_node_count()
        regions = state.landing_regions()
        tok, setc = self._csrf_pair() if user else ('', None)
        headers = self._page_headers(setc)
        try:
            showcase = pool_admin.fetch_public_pool_showcase(state)
        except Exception:
            showcase = None
        html_body = self._ctx.pages.landing_page(
            node_count=count, regions=regions, role=role, logout_csrf=tok,
            pool_showcase=showcase)
        self._send(200, html_body.encode('utf-8'),
                   ctype='text/html; charset=utf-8', headers=headers)

    def _serve_docs(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        tok, setc = self._csrf_pair()
        html_body = self._ctx.pages.docs_page(
            role=str(user.get('role') or 'user'), logout_csrf=tok)
        self._send_authed_html(html_body, user, setc)

    def _serve_clients(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        tok, setc = self._csrf_pair()
        clients_cache = self._ctx.clients
        html_body = self._ctx.pages.clients_page(
            clients_cache.get(), mirror_enabled=clients_cache.enabled,
            role=str(user.get('role') or 'user'), logout_csrf=tok,
            device=clients.detect_platform(self.headers.get('User-Agent', '')))
        self._send_authed_html(html_body, user, setc)

    def _serve_nodes(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        tok, setc = self._csrf_pair()
        state = self._ctx.state
        is_admin = user.get('role') == 'admin'
        nodes, err = state.gateway_nodes(
            include_owner_only=is_admin, relay=_user_has_relay(user),
            plan=users.effective_plan(user))
        meta = state.read_meta()
        pool_p50, pool_p90 = _nodes_pool_latencies_ms(state)
        html_body = self._ctx.pages.nodes_page(
            nodes, err, active='nodes',
            role=str(user.get('role') or 'user'), logout_csrf=tok,
            aligned=meta.get('aligned'),
            aligned_at=str(meta.get('generated_at') or ''),
            pool_p50_latency_ms=pool_p50,
            pool_p90_latency_ms=pool_p90)
        self._send_authed_html(html_body, user, setc)

    def _serve_nodes_api(self) -> None:
        user = self._current_user()
        if user is None:
            self._send(401, json.dumps({'error': 'login required'}).encode())
            return
        state = self._ctx.state
        is_admin = user.get('role') == 'admin'
        nodes, err = state.gateway_nodes(
            include_owner_only=is_admin, relay=_user_has_relay(user),
            plan=users.effective_plan(user))
        if not nodes and err:
            self._send(503, json.dumps({'error': err}).encode())
            return
        if is_admin and not state.pool_feed_enabled():
            counts = state.pool.counts()
        else:
            counts = {k: 0 for k in (
                node_pool.ALIVE, node_pool.SUSPECT,
                node_pool.DEAD, node_pool.UNMANAGED)}
            for n in nodes:
                st = n.get('status')
                if st in counts:
                    counts[st] += 1
        pool_p50, pool_p90 = _nodes_pool_latencies_ms(state)
        payload = {
            'ok': True, 'nodes': nodes,
            'fetchedAt': int(time.time()),
            'alive': counts[node_pool.ALIVE],
            'counts': counts,
            'lastRound': state.pool.last_round,
            'error': err or None,
            'pool_p50_latency_ms': pool_p50,
            'pool_p90_latency_ms': pool_p90,
        }
        self._send(200, json.dumps(payload, ensure_ascii=False).encode(),
                   headers=[('Cache-Control', 'no-store')])

    def _serve_login(self) -> None:
        if self._current_user():
            self._redirect('/dashboard')
            return
        tok, setc = self._csrf_pair()
        headers = self._page_headers(setc)
        body = self._ctx.pages.login_page(tok).encode('utf-8')
        self._send(200, body, ctype='text/html; charset=utf-8', headers=headers)

    def _serve_dashboard(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        tok, setc = self._csrf_pair()
        fresh = users.refresh_cycle(users.users_file(), user)
        ok, reason = users.check_service(fresh)
        query = parse_qs(urlsplit(self.path).query)
        msg = (query.get('msg') or [''])[0]
        err = (query.get('err') or [''])[0]
        count = self._ctx.state.effective_node_count()
        host = self._ctx.pages.public_host()
        masked = f'{host}/sub/<你的专属令牌>'
        sub_url, sub_kind = '', 'token'
        if not fresh.get('token_id'):
            try:
                fresh = self._provision_user_token(fresh)
            except Exception as e:
                sys.stderr.write('mango-share ERROR token provisioning failed for %s: %r\n'
                                 % (fresh.get('username'), e))
        export_url = self._export_url(fresh)
        try:
            plain = token_store.recover_token(
                users.load_secret(),
                token_store.find_by_id(token_store.token_file(),
                                       str(fresh.get('token_id') or '')))
            if plain:
                sub_url = f'{host}/sub/{plain}'
        except Exception:
            pass
        if not sub_url:
            sub_url, sub_kind = f'{host}{export_url}', 'export'
        last_used = 0
        try:
            last_map = token_store.last_used_map(token_store.token_file())
            last_used = int(last_map.get(str(fresh.get('token_id') or '')) or 0)
        except Exception:
            pass
        try:
            showcase = pool_admin.fetch_public_pool_showcase(self._ctx.state)
        except Exception:
            showcase = None
        html_body = self._ctx.pages.dashboard_page(
            fresh, tok, status_reason='' if ok else reason,
            masked_url=masked, sub_url=sub_url, sub_kind=sub_kind,
            node_count=count, last_used=last_used,
            export_url=f'{host}{export_url}', msg=msg, err=err,
            pool_showcase=showcase)
        self._send_authed_html(html_body, fresh, setc)

    def _usage_target(self, user: dict, query: dict) -> tuple:
        target_name = str(user.get('username') or '')
        if user.get('role') == 'admin':
            wanted = (query.get('u') or [''])[0].strip()
            if wanted:
                records = users.load_cached(users.users_file())
                found = users.find_by_username(records, wanted)
                if found is None:
                    return user, None
                target_name = str(found.get('username') or wanted)
        return user, target_name

    def _serve_dashboard_usage(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        query = parse_qs(urlsplit(self.path).query)
        actor, target_name = self._usage_target(user, query)
        if target_name is None:
            self._redirect('/dashboard/usage?err=' + quote('用户不存在'))
            return
        days = usage_stats.clamp_days((query.get('days') or ['14'])[0])
        try:
            detail = usage_stats.usage_detail(users.ingest_file(), target_name,
                                              days=days)
        except Exception as e:
            sys.stderr.write('mango-share ERROR usage detail for %s: %r\n' % (target_name, e))
            self._redirect('/dashboard/usage?err=' + quote('用量数据暂时不可读，请稍后再试'))
            return
        records = users.load_cached(users.users_file())
        rec = users.find_by_username(records, target_name) or {}
        fresh = users.refresh_cycle(users.users_file(), rec) if rec else rec
        ok, reason = users.check_service(fresh) if fresh else (True, '')
        tok, setc = self._csrf_pair()
        html_body = self._ctx.pages.usage_page(
            fresh, tok, target_name, detail,
            status_reason='' if ok else reason,
            is_admin=actor.get('role') == 'admin',
            days=days,
            msg=(query.get('msg') or [''])[0],
            err=(query.get('err') or [''])[0],
            actor_role=str(actor.get('role') or 'user'))
        self._send_authed_html(html_body, actor, setc)

    def _serve_api_usage(self) -> None:
        user = self._current_user()
        if user is None:
            self._send(401, json.dumps({'error': 'login required'}).encode(),
                       headers=[('Cache-Control', 'no-store')])
            return
        query = parse_qs(urlsplit(self.path).query)
        actor, target_name = self._usage_target(user, query)
        if target_name is None:
            self._send(404, json.dumps({'error': 'no such user'}).encode(),
                       headers=[('Cache-Control', 'no-store')])
            return
        days = usage_stats.clamp_days((query.get('days') or ['14'])[0])
        try:
            detail = usage_stats.usage_detail(users.ingest_file(), target_name,
                                              days=days)
        except Exception as e:
            sys.stderr.write('mango-share ERROR usage api for %s: %r\n' % (target_name, e))
            self._send(503, json.dumps({'error': 'usage data unavailable'}).encode(),
                       headers=[('Cache-Control', 'no-store')])
            return
        payload = {
            'ok': True, 'user': target_name,
            'viewer': str(actor.get('username') or ''),
            'self': target_name == str(actor.get('username') or ''),
            **detail,
        }
        self._send(200, json.dumps(payload, ensure_ascii=False).encode(),
                   headers=[('Cache-Control', 'no-store')])

    def _post_login(self, form: dict) -> None:
        # A browser or edge retry can replay the login POST after the first
        # request has already rotated both cookies.  Treat that retry as an
        # idempotent navigation for the session that was just established;
        # otherwise the stale form CSRF token produces a misleading 403 page
        # even though login succeeded.
        if self._current_user() is not None:
            self._redirect('/dashboard')
            return
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        username = self._field(form, 'username').strip()
        password = self._field(form, 'password')
        ip = self._client_ip()
        remain = users.login_lockout_remaining(ip, username)
        if remain > 0:
            body = self._ctx.pages.login_page(
                self._field(form, 'csrf'),
                error=f'失败次数过多，已临时锁定，请约 {max(1, remain // 60)} 分钟后再试',
                username=username).encode('utf-8')
            self._send(429, body, ctype='text/html; charset=utf-8',
                       headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
            return
        records = users.load_cached(users.users_file())
        rec = users.find_by_username(records, username)
        try:
            if rec is None:
                users.verify_dummy_password(password)
                password_ok = False
            else:
                password_ok = users.verify_password(rec, password)
        except users.ScryptBusy:
            body = self._ctx.pages.login_page(
                self._field(form, 'csrf'),
                error='系统繁忙，请稍后再试', username=username).encode('utf-8')
            self._send(429, body, ctype='text/html; charset=utf-8',
                       headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
            return
        if rec is None or not password_ok:
            users.record_login_fail(ip, username)
            self._ctx.constant_delay()
            body = self._ctx.pages.login_page(
                self._field(form, 'csrf'),
                error='用户名或密码错误', username=username).encode('utf-8')
            self._send(401, body, ctype='text/html; charset=utf-8',
                       headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
            return
        if rec.get('status') == 'disabled':
            body = self._ctx.pages.login_page(
                self._field(form, 'csrf'),
                error='账号已停用，订阅已停止服务。请联系分享者。',
                username=username).encode('utf-8')
            self._send(403, body, ctype='text/html; charset=utf-8',
                       headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
            return
        users.clear_login_fails(ip, username)
        rec = users.refresh_cycle(users.users_file(), rec)
        secret = users.load_secret()
        session = users.issue_session(secret, rec['id'],
                                      epoch=int(rec.get('session_epoch', 0) or 0))
        csrf = users.new_csrf_token()
        self._redirect('/dashboard', extra=[
            ('Set-Cookie', self._cookie_header(users.SESSION_COOKIE, session, users.SESSION_TTL)),
            ('Set-Cookie', self._cookie_header(users.CSRF_COOKIE, csrf, users.CSRF_TTL)),
        ])

    def _post_logout(self, form: dict) -> None:
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        self._redirect('/login', extra=[
            ('Set-Cookie', self._cookie_header(users.SESSION_COOKIE, '', 0)),
            ('Set-Cookie', self._cookie_header(users.CSRF_COOKIE, '', 0)),
        ])

    def _post_dashboard_password(self, form: dict) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        old = self._field(form, 'old_password')
        new = self._field(form, 'new_password')
        try:
            old_ok = users.verify_password(user, old)
        except users.ScryptBusy:
            self._redirect('/dashboard?err=' + quote('系统繁忙，请稍后再试'))
            return
        if not old_ok:
            self._redirect('/dashboard?err=' + quote('当前密码不正确'))
            return
        try:
            updated = users.set_password(users.users_file(), user['id'], new)
        except ValueError as e:
            self._redirect('/dashboard?err=' + quote(str(e)))
            return
        secret = users.load_secret()
        session = users.issue_session(secret, user['id'],
                                      epoch=int(updated.get('session_epoch', 0) or 0))
        self._audit(user['username'], 'password.change', target=user['username'])
        self._redirect('/dashboard?msg=' + quote('密码已更新，其余登录已全部失效'), extra=[
            ('Set-Cookie', self._cookie_header(
                users.SESSION_COOKIE, session, users.SESSION_TTL)),
        ])

    def _post_dashboard_regen(self, form: dict) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        if not self._csrf_ok(form):
            self._send(403, b'{"error":"csrf validation failed"}')
            return
        plaintext = self._rotate_user_token(user)
        url = f'{self._ctx.pages.public_host()}/sub/{plaintext}'
        body = self._ctx.pages.reveal_page(
            url, back='/dashboard',
            role=str(user.get('role') or 'user'),
            logout_csrf=self._field(form, 'csrf')).encode('utf-8')
        self._send(200, body, ctype='text/html; charset=utf-8',
                   headers=[('Cache-Control', 'no-store'), *_html_security_headers()])
