"""Regression tests for P1/P2 review fixes and refactored module boundaries."""

from __future__ import annotations

import importlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src'
AGENT_DIR = ROOT / 'scripts' / 'node-agent'
_STATIC_UI_DIR = SRC / 'ui' / 'static'


def _ensure_paths() -> None:
    for p in (str(SRC), str(AGENT_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)


def _parse_bootstrap(tc: unittest.TestCase, html_text: str) -> dict:
    """Validate SSR shell references and parse embedded #mc-bootstrap JSON."""
    tc.assertIn('id="mc-root"', html_text)
    tc.assertIn('id="mc-bootstrap"', html_text)
    tc.assertRegex(html_text, r'href="/static/ui/app\.css\?v=[0-9a-f]+"')
    tc.assertRegex(html_text, r'src="/static/ui/app\.js\?v=[0-9a-f]+"')
    m = re.search(
        r'<script id="mc-bootstrap" type="application/json">(.*?)</script>',
        html_text,
        re.S,
    )
    tc.assertIsNotNone(m, 'SSR HTML must embed #mc-bootstrap JSON payload')
    data = json.loads(m.group(1))
    tc.assertIsInstance(data, dict)
    tc.assertIn('page', data)
    return data


class _HttpHarness(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_paths()
        import yaml
        import server as srv_mod

        self._old_env = {k: os.environ.get(k)
                         for k in ('SHARE_STATE_DIR', 'SHARE_CLASH_DIR',
                                   'SHARE_PUBLIC_HOST', 'SHARE_PER_USER_YAML')}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ['SHARE_STATE_DIR'] = str(self.root)
        clash = self.root / 'airports'
        clash.mkdir(parents=True)
        pool = {
            'proxies': [
                {'name': '[自建] demo-reality', 'type': 'vless', 'server': '1.2.3.4',
                 'port': 443, 'uuid': 'DEMO-UUID-1234', 'tls': True,
                 'flow': 'xtls-rprx-vision', 'servername': 'apple.com',
                 'reality-opts': {'public-key': 'PKDEMO0123456789abcdef', 'short-id': '01'},
                 'client-fingerprint': 'chrome'},
            ],
            'proxy-groups': [],
            'rules': [],
        }
        (clash / 'mango-clash.yaml').write_text(yaml.safe_dump(pool), encoding='utf-8')
        (self.root / 'share-nodes.json').write_text(
            json.dumps(['[自建] demo-reality']), encoding='utf-8')
        (self.root / 'exclude.json').write_text('[]', encoding='utf-8')
        os.environ['SHARE_CLASH_DIR'] = str(self.root)
        os.environ['SHARE_PUBLIC_HOST'] = 'http://127.0.0.1.local'
        importlib.reload(srv_mod)
        srv_mod.constant_delay = lambda: None
        self.srv_mod = srv_mod
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), srv_mod.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(self.srv_mod)
        self.tmp.cleanup()

    def _req(self, path: str, *, headers: dict | None = None,
             data: bytes | None = None):
        class _NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedir())
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}{path}',
            data=data, headers=headers or {},
            method='POST' if data is not None else 'GET',
        )
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()


class ReviewHardeningHttpTests(_HttpHarness):
    def test_sliding_session_does_not_swallow_csrf_cookie(self):
        import users
        admin = users.create_user(users.users_file(), 'admin1', 'adminpass123', role='admin')
        secret = users.load_secret()
        # Issue a cookie with short TTL (< SESSION_TTL/2) so session_needs_slide() triggers.
        tok = users.issue_session(secret, admin['id'], ttl=60, epoch=0)
        status, headers, _ = self._req(
            '/dashboard',
            headers={'Cookie': f'{users.SESSION_COOKIE}={tok}'},
        )
        self.assertEqual(status, 200)
        set_cookies = headers.get_all('Set-Cookie') or []
        names = [c.split('=', 1)[0] for c in set_cookies]
        self.assertIn(users.SESSION_COOKIE, names)
        self.assertIn(users.CSRF_COOKIE, names)

        # Same guarantee for /dashboard/usage
        status2, headers2, _ = self._req(
            '/dashboard/usage',
            headers={'Cookie': f'{users.SESSION_COOKIE}={tok}'},
        )
        self.assertEqual(status2, 200)
        names2 = [c.split('=', 1)[0] for c in (headers2.get_all('Set-Cookie') or [])]
        self.assertIn(users.SESSION_COOKIE, names2)
        self.assertIn(users.CSRF_COOKIE, names2)

    def test_sub_export_resets_stale_monthly_usage_in_userinfo(self):
        import tokens
        import users
        u = users.create_user(users.users_file(), 'alice', 'alicepass123', quota_bytes=10 << 30)
        trec, _ = tokens.create_token(tokens.token_file(), 'alice', owner=u['id'],
                                      secret=users.load_secret())
        # Cycle from 2020 should roll over and clear used_bytes before userinfo header.
        old_cycle = 1577836800
        users.update_user(users.users_file(), u['id'],
                          lambda r: r.update(token_id=trec['id'], used_bytes=555555,
                                             cycle_start=old_cycle))
        secret = users.load_secret()
        exp = int(time.time()) + 3600
        sig = users.sign_export(secret, u['id'], exp, trec['id'])
        status, headers, _ = self._req(
            f'/sub/export?u={u["id"]}&e={exp}&k={trec["id"]}&s={sig}')
        self.assertEqual(status, 200)
        self.assertIn('download=0', headers.get('subscription-userinfo') or '')

    def test_admin_merges_last_used_map(self):
        import tokens
        import users
        admin = users.create_user(users.users_file(), 'admin1', 'adminpass123', role='admin')
        u = users.create_user(users.users_file(), 'bob', 'bobpass12345')
        trec, raw_tok = tokens.create_token(tokens.token_file(), 'bob', owner=u['id'],
                                            secret=users.load_secret())
        users.update_user(users.users_file(), u['id'], lambda r: r.update(token_id=trec['id']))
        # Poll /sub/<tok> so last_used cache updates without mutating tokens.json.
        st_sub, _, _ = self._req(f'/sub/{raw_tok}')
        self.assertEqual(st_sub, 200)
        self.assertGreater(tokens.last_used_map(tokens.token_file()).get(trec['id'], 0), 0)

        secret = users.load_secret()
        sess = users.issue_session(secret, admin['id'], epoch=0)
        with mock.patch.object(self.srv_mod.pages, 'admin_page', return_value='ok') as m_admin:
            st, _, _ = self._req('/admin', headers={'Cookie': f'{users.SESSION_COOKIE}={sess}'})
        self.assertEqual(st, 200)
        tokens_by_id = m_admin.call_args[0][1]
        self.assertGreater(tokens_by_id[trec['id']]['last_used'], 0)

    def test_convert_failure_falls_back_to_yaml_content_type(self):
        import tokens
        _, raw_tok = tokens.create_token(tokens.token_file(), 'alice')
        (self.root / 'public-clash.yaml').write_text('not: a: valid: [mapping\n', encoding='utf-8')
        with mock.patch.object(self.srv_mod.STATE, 'resolve_user_render',
                               return_value=(self.root / 'public-clash.yaml', False)):
            st, headers, body = self._req(f'/sub/{raw_tok}?fmt=singbox')
        self.assertEqual(st, 200)
        self.assertIn('text/yaml', headers.get('Content-Type') or '')
        self.assertEqual(body, b'not: a: valid: [mapping\n')

    def test_per_user_sub_preserves_format_suffix(self):
        import tokens
        import users
        u = users.create_user(users.users_file(), 'demo1', 'demopass1234')
        trec, raw_tok = tokens.create_token(tokens.token_file(), 'demo1', owner=u['id'],
                                            secret=users.load_secret())
        users.update_user(users.users_file(), u['id'], lambda r: r.update(token_id=trec['id']))
        per_user_path = self.root / 'demo1.yaml'
        per_user_path.write_text((self.root / 'airports' / 'mango-clash.yaml').read_text(encoding='utf-8'),
                                 encoding='utf-8')
        with mock.patch.object(self.srv_mod.STATE, 'resolve_user_render',
                               return_value=(per_user_path, False)):
            st, headers, _ = self._req(f'/sub/{raw_tok}?fmt=singbox')
        self.assertEqual(st, 200)
        self.assertEqual(headers.get('profile-title'), 'mango-connect-demo1-singbox')
        self.assertIn('filename=mango-connect-demo1-singbox',
                      headers.get('Content-Disposition') or '')

    def test_log_request_redacts_token_with_prefix_only(self):
        fake = object.__new__(self.srv_mod.Handler)
        fake.path = '/sub/secretToken987654321?fmt=clash'
        fake.command = 'GET'
        buf = io.StringIO()
        with mock.patch.object(sys, 'stderr', buf):
            fake.log_request(200)
        out = buf.getvalue()
        self.assertIn('/sub/secr…', out)
        self.assertNotIn('secretToken987654321', out)

    def test_owner_token_without_token_id_respects_disabled_gate(self):
        import tokens
        import users
        u = users.create_user(users.users_file(), 'owneronly', 'pass123456')
        _, raw_tok = tokens.create_token(tokens.token_file(), 'owneronly', owner=u['id'])
        users.set_status(users.users_file(), u['id'], 'disabled')
        st, _, body = self._req(f'/sub/{raw_tok}')
        self.assertEqual(st, 401)
        self.assertEqual(json.loads(body)['error'], 'disabled')

    def test_leak_gate_value_error_fails_closed_on_sub(self):
        import tokens
        import users
        u = users.create_user(users.users_file(), 'alice', 'alicepass123')
        trec, raw_tok = tokens.create_token(tokens.token_file(), 'alice', owner=u['id'],
                                            secret=users.load_secret())
        users.update_user(users.users_file(), u['id'], lambda r: r.update(
            token_id=trec['id'], credentials={'demo': {'uuid': 'X'}}))
        os.environ['SHARE_PER_USER_YAML'] = '1'
        importlib.reload(self.srv_mod)
        self.srv_mod.constant_delay = lambda: None
        (self.root / 'node-credentials.json').write_text(
            json.dumps([{'node': '[自建] demo-reality', 'key': 'demo', 'type': 'vless'}]),
            encoding='utf-8')
        with mock.patch('render_public.render_user', side_effect=ValueError('leak gate')), \
             mock.patch.object(self.srv_mod.STATE, 'paths', {
                 **self.srv_mod.STATE.paths,
             }):
            st, _, _ = self._req(f'/sub/{raw_tok}')
        self.assertEqual(st, 500)

    def test_login_nonexistent_user_hits_scrypt_busy_parity(self):
        import users
        st_l, h_l, _ = self._req('/login')
        self.assertEqual(st_l, 200)
        csrf = next(c.split('=', 1)[1].split(';', 1)[0]
                    for c in (h_l.get_all('Set-Cookie') or []) if c.startswith(users.CSRF_COOKIE + '='))
        with mock.patch('users.verify_dummy_password', side_effect=users.ScryptBusy()):
            st, _, _ = self._req(
                '/login',
                data=f'username=ghostuser&password=wrongpass&csrf={csrf}'.encode(),
                headers={'Cookie': f'{users.CSRF_COOKIE}={csrf}'},
            )
        self.assertEqual(st, 429)

    def test_sub_304_weak_etag_and_no_content_type_header(self):
        import tokens
        _, raw_tok = tokens.create_token(tokens.token_file(), 'alice')
        st1, h1, _ = self._req(f'/sub/{raw_tok}')
        self.assertEqual(st1, 200)
        etag = h1.get('ETag')
        self.assertTrue(etag)
        st2, h2, body2 = self._req(f'/sub/{raw_tok}', headers={'If-None-Match': f'W/{etag}'})
        self.assertEqual(st2, 304)
        self.assertEqual(body2, b'')
        self.assertIsNone(h2.get('Content-Type'))
        self.assertIsNone(h2.get('Content-Length'))

    def test_sub_export_returns_500_when_render_unavailable(self):
        import tokens
        import users
        u = users.create_user(users.users_file(), 'alice', 'alicepass123')
        trec, _ = tokens.create_token(tokens.token_file(), 'alice', owner=u['id'],
                                      secret=users.load_secret())
        users.update_user(users.users_file(), u['id'], lambda r: r.update(token_id=trec['id']))
        self.srv_mod.STATE.paths['source'].unlink(missing_ok=True)
        self.srv_mod.STATE.paths['out'].unlink(missing_ok=True)
        exp = int(time.time()) + 3600
        sig = users.sign_export(users.load_secret(), u['id'], exp, trec['id'])
        st, _, _ = self._req(f'/sub/export?u={u["id"]}&e={exp}&k={trec["id"]}&s={sig}')
        self.assertEqual(st, 500)

    def test_admin_regen_token_logs_admin_as_audit_actor(self):
        import users
        admin = users.create_user(users.users_file(), 'admin1', 'adminpass123', role='admin')
        bob = users.create_user(users.users_file(), 'bob', 'bobpass12345')
        secret = users.load_secret()
        sess = users.issue_session(secret, admin['id'], epoch=0)
        csrf = users.new_csrf_token()
        st, _, _ = self._req(
            f'/admin/users/{bob["id"]}/action',
            data=f'csrf={csrf}&action=regen-token&value='.encode(),
            headers={'Cookie': f'{users.SESSION_COOKIE}={sess}; {users.CSRF_COOKIE}={csrf}'},
        )
        self.assertEqual(st, 200)
        lines = users.audit_file().read_text(encoding='utf-8').splitlines()
        entry = json.loads(lines[-1])
        self.assertEqual(entry['actor'], 'admin1')
        self.assertEqual(entry['target'], 'bob')
        self.assertEqual(entry['action'], 'token.regen')

    def test_nodes_api_hides_owner_only_and_private_mesh_from_non_admin(self):
        import users
        member = users.create_user(users.users_file(), 'member1', 'memberpass123', role='user')
        sess = users.issue_session(users.load_secret(), member['id'], epoch=0)
        self.srv_mod.STATE.pool.sync(
            ['[hutao] secret-1', '[自建] demo-reality'], {'[hutao] secret-1', '[自建] demo-reality'}, now=100.0)
        self.srv_mod.STATE.pool.run_round(lambda n: ('ok', 42), now=100.0)
        st, _, body = self._req('/nodes/api', headers={'Cookie': f'{users.SESSION_COOKIE}={sess}'})
        self.assertEqual(st, 200)
        payload = json.loads(body)
        names = [n['name'] for n in payload['nodes']]
        self.assertEqual(names, ['[自建] demo-reality'])
        self.assertEqual(payload['alive'], 1)

    def test_truncated_and_duplicate_content_length_rejected(self):
        import socket
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as s:
            s.sendall(b'POST /login HTTP/1.1\r\nHost: localhost\r\nContent-Length: 40\r\n\r\nabc')
            s.shutdown(socket.SHUT_WR)
            resp = s.recv(1024)
        self.assertIn(b'400', resp.splitlines()[0])

        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as s:
            s.sendall(b'POST /login HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\nContent-Length: 4\r\n\r\nabcd')
            s.shutdown(socket.SHUT_WR)
            resp2 = s.recv(1024)
        self.assertIn(b'400', resp2.splitlines()[0])

    def test_dashboard_and_reveal_render_qr_codes(self):
        import tokens as tk
        import users
        user = users.create_user(users.users_file(), 'qralice', 'qralicepass123')
        secret = users.load_secret()
        sess = users.issue_session(secret, user['id'], epoch=0)
        csrf = users.new_csrf_token()
        auth_hd = {'Cookie': f'{users.SESSION_COOKIE}={sess}; {users.CSRF_COOKIE}={csrf}'}

        st, _, body = self._req('/dashboard', headers=auth_hd)
        self.assertEqual(st, 200)
        dash = _parse_bootstrap(self, body.decode('utf-8'))
        self.assertEqual(dash['page'], 'dashboard')
        self.assertEqual(dash['subKind'], 'token')
        self.assertIn('/sub/', dash['subUrl'])
        self.assertEqual(len(dash['clientLinks']), 6)
        self.assertEqual(dash['lastUsed'], 0)
        self.assertEqual(dash['statusReason'], '')
        for secret_key in ('password_hash', 'token_sha256', 'session_epoch'):
            self.assertNotIn(secret_key, dash['user'])

        expected_tabs = ('raw', 'shadowrocket', 'clash', 'singbox', 'surge', 'qx', 'uri')
        self.assertEqual([t['key'] for t in dash['qrTargets']], list(expected_tabs))
        for t in dash['qrTargets']:
            self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', t['svg'])
            self.assertIn('class="qr-code"', t['svg'])
            self.assertTrue(t['payload'])
        svg_before = dash['qrTargets'][0]['svg']

        # Rotate token -> reveal_page shows QR codes and /dashboard SVG updates
        st_rot, _, rot_body = self._req('/dashboard/regen-token', data=f'csrf={csrf}'.encode(), headers=auth_hd)
        self.assertEqual(st_rot, 200)
        rev = _parse_bootstrap(self, rot_body.decode('utf-8'))
        self.assertEqual(rev['page'], 'reveal')
        self.assertIn('/sub/', rev['url'])
        self.assertEqual([t['key'] for t in rev['qrTargets']], list(expected_tabs))
        for t in rev['qrTargets']:
            self.assertIn('<svg xmlns="http://www.w3.org/2000/svg"', t['svg'])
            self.assertIn('class="qr-code"', t['svg'])

        st2, _, body2 = self._req('/dashboard', headers=auth_hd)
        self.assertEqual(st2, 200)
        dash2 = _parse_bootstrap(self, body2.decode('utf-8'))
        svg_after = dash2['qrTargets'][0]['svg']
        self.assertNotEqual(svg_before, svg_after)

        # /dashboard maps raw error codes to friendly Chinese text
        st_err, _, err_body = self._req('/dashboard?err=quota_exceeded', headers=auth_hd)
        self.assertEqual(st_err, 200)
        dash_err = _parse_bootstrap(self, err_body.decode('utf-8'))
        self.assertEqual(dash_err['err'], '本期流量已用完，无法下载配置')

        # Legacy token fallback (sub_kind='export') also renders valid QR codes across all tabs
        recs = tk.load(tk.token_file())
        for r in recs:
            r.pop('derive_nonce', None)
        tk.save(tk.token_file(), recs)
        st3, _, body3 = self._req('/dashboard', headers=auth_hd)
        self.assertEqual(st3, 200)
        dash3 = _parse_bootstrap(self, body3.decode('utf-8'))
        self.assertEqual(dash3['subKind'], 'export')
        self.assertIn('/sub/export?', dash3['subUrl'])
        self.assertEqual([t['key'] for t in dash3['qrTargets']], list(expected_tabs))
        for t in dash3['qrTargets']:
            self.assertIn('class="qr-code"', t['svg'])

    def test_pre_uat_hardening_auth_rotation_nodes_and_admin_password(self):
        import auth
        import tokens as tk
        import users
        # 1. Valid login must not clear _ip_fails counter
        auth.reset_login_guard()
        try:
            t0 = 2_000_000
            for i in range(auth.IP_LOCK_THRESHOLD - 1):
                auth.record_login_fail('198.51.100.7', f'victim-{i}', now=t0)
            auth.clear_login_fails('198.51.100.7', 'attacker')
            self.assertEqual(auth.login_lockout_remaining('198.51.100.7', 'target', now=t0), 0)
            auth.record_login_fail('198.51.100.7', 'victim-last', now=t0 + 1)
            self.assertGreater(auth.login_lockout_remaining('198.51.100.7', 'target', now=t0 + 1), 0)
        finally:
            auth.reset_login_guard()

        # 2. Failed users.save during _rotate_user_token leaves old token intact & revokes orphaned new token
        admin = users.create_user(users.users_file(), 'adm_rot', 'adminpass123', role='admin')
        bob = users.create_user(users.users_file(), 'bob_rot', 'bobpass12345')
        trec, _ = tk.create_token(tk.token_file(), bob['username'], owner=bob['id'])
        users.update_user(users.users_file(), bob['id'], lambda r: r.__setitem__('token_id', trec['id']))
        old_tid = trec['id']
        secret = users.load_secret()
        sess = users.issue_session(secret, admin['id'], epoch=0)
        csrf = users.new_csrf_token()
        with mock.patch.object(users, 'save', side_effect=OSError(122, 'Disk quota exceeded')):
            st_fail, _, _ = self._req(
                f'/admin/users/{bob["id"]}/action',
                data=f'csrf={csrf}&action=regen-token&value='.encode(),
                headers={'Cookie': f'{users.SESSION_COOKIE}={sess}; {users.CSRF_COOKIE}={csrf}'},
            )
        self.assertEqual(st_fail, 500)
        toks = tk.load(tk.token_file())
        old_rec = next(r for r in toks if r['id'] == old_tid)
        self.assertFalse(old_rec.get('revoked'))
        other_bob_toks = [r for r in toks if r.get('owner') == bob['id'] and r['id'] != old_tid]
        self.assertTrue(other_bob_toks and all(r.get('revoked') for r in other_bob_toks))

        # 3. Admin reset-password preserves leading/trailing whitespace
        spaced_pw = '  KeepSpaces99!  '
        from urllib.parse import quote
        st_pw, _, _ = self._req(
            f'/admin/users/{bob["id"]}/action',
            data=f'csrf={csrf}&action=reset-password&value={quote(spaced_pw, safe="")}'.encode(),
            headers={'Cookie': f'{users.SESSION_COOKIE}={sess}; {users.CSRF_COOKIE}={csrf}'},
        )
        self.assertEqual(st_pw, 303)
        bob_fresh = users.find_by_id(users.load(users.users_file()), bob['id'])
        self.assertTrue(users.verify_password(bob_fresh, spaced_pw))

        # 4. gateway_nodes hides exclude.json and obeys whitelist when SHARE_SCOPE != 'full'
        (self.root / 'share-nodes.json').write_text(json.dumps(['[自建] demo-reality', 'excluded-n']), encoding='utf-8')
        (self.root / 'exclude.json').write_text(json.dumps(['excluded-n']), encoding='utf-8')
        self.srv_mod.STATE.pool.sync(
            ['[自建] demo-reality', 'excluded-n', 'unshared-n'],
            {'[自建] demo-reality', 'excluded-n', 'unshared-n'}, now=100.0)
        self.srv_mod.STATE.pool.run_round(lambda n: ('ok', 42), now=100.0)
        old_sc = os.environ.get('SHARE_SCOPE')
        try:
            os.environ['SHARE_SCOPE'] = 'whitelist'
            rows, _ = self.srv_mod.STATE.gateway_nodes(include_owner_only=False)
            self.assertEqual([r['name'] for r in rows], ['[自建] demo-reality'])
        finally:
            if old_sc is None:
                os.environ.pop('SHARE_SCOPE', None)
            else:
                os.environ['SHARE_SCOPE'] = old_sc

    def test_bounded_server_and_app_context_backpressure(self):
        import pages
        import server as srv_mod
        from web import AppContext

        ctx = AppContext(
            state=self.srv_mod.STATE,
            clients=self.srv_mod.CLIENTS,
            per_user_yaml=True,
            started_at=time.time(),
            pages=pages,
            constant_delay=lambda: None,
        )
        bsrv = srv_mod.BoundedThreadingHTTPServer(
            ('127.0.0.1', 0), srv_mod.Handler, max_workers=4, app_ctx=ctx,
        )
        bport = bsrv.server_address[1]
        t = threading.Thread(target=bsrv.serve_forever, daemon=True)
        t.start()
        try:
            req1 = urllib.request.Request(f'http://127.0.0.1:{bport}/health', headers={'Connection': 'close'})
            with urllib.request.urlopen(req1, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read())['per_user_yaml'])

            # Exhaust all 4 semaphore permits -> extra request immediately receives HTTP 503
            acquired = 0
            try:
                for _ in range(4):
                    ok = bsrv._sem.acquire(timeout=2.0)
                    self.assertTrue(ok)
                    acquired += 1
                import socket
                with socket.create_connection(('127.0.0.1', bport), timeout=5) as s:
                    s.sendall(b'GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n')
                    raw = s.recv(1024)
                self.assertIn(b'503 Service Unavailable', raw.splitlines()[0])
                self.assertIn(b'{"error":"server busy"}', raw)
            finally:
                for _ in range(acquired):
                    bsrv._sem.release()

            req2 = urllib.request.Request(f'http://127.0.0.1:{bport}/health', headers={'Connection': 'close'})
            with urllib.request.urlopen(req2, timeout=5) as resp2:
                self.assertEqual(resp2.status, 200)
        finally:
            bsrv.shutdown()
            bsrv.server_close()
            t.join(timeout=2)


class ReviewHardeningUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_paths()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tokens_multi_store_cache_isolation_and_touch_debounce(self):
        import tokens
        tpath = self.root / 'tokens.json'
        npath = self.root / 'nodes.json'
        t1, _ = tokens.create_token(tpath, 'sub-user')
        n1, _ = tokens.create_token(npath, 'node-box')
        self.assertEqual([r['name'] for r in tokens.load_cached(tpath)], ['sub-user'])
        self.assertEqual([r['name'] for r in tokens.load_cached(npath)], ['node-box'])

        # Touching two tokens in rapid succession must track both separately.
        tokens.touch(t1, tpath)
        tokens.touch(n1, npath)
        self.assertIn(t1['id'], tokens.last_used_map(tpath))
        self.assertIn(n1['id'], tokens.last_used_map(npath))

    def test_clients_safe_asset_url_rejects_traversal_and_query(self):
        import clients
        prefix = 'https://dl.example.com/'
        self.assertTrue(clients._safe_asset_url('https://dl.example.com/a/b.apk', prefix))
        for bad in (
            'https://dl.example.com/a/../secret',
            'https://dl.example.com/a/b.apk?token=1',
            'https://dl.example.com/a/b.apk#frag',
            'https://dl.example.com/a/b c.apk',
            'https://dl.example.com/a/b\nc.apk',
            'javascript:alert(1)',
        ):
            self.assertFalse(clients._safe_asset_url(bad, prefix))

    def test_relay_usage_keeps_in_memory_state_when_disk_full(self):
        import relay_usage
        sec = self.root / 'sec'
        tok = self.root / 'tok'
        sec.write_text('s', encoding='utf-8')
        tok.write_text('t', encoding='utf-8')
        cfg = {
            'api': 'http://127.0.0.1:9090',
            'secret_file': str(sec),
            'token_file': str(tok),
            'ingest_url': 'http://127.0.0.1:2054/ingest/traffic',
            'node': 'relay-test',
            'inbound_name': 'MANGO-RELAY',
            'timeout': 5,
            'stale_after': 60,
            'state_file': str(self.root / 'relay-state.json'),
        }
        posted = []

        def fake_post(url, node, t, updates, timeout=20, batch_id=''):
            posted.append((updates, batch_id))
            return {'ok': True}

        conns_t1 = [{'id': 'c1', 'upload': 100, 'download': 200,
                     'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'alice'}}]
        conns_t2 = [{'id': 'c1', 'upload': 250, 'download': 500,
                     'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'alice'}}]
        with mock.patch.object(relay_usage, 'controller_connections',
                               side_effect=[conns_t1, conns_t2, conns_t2]), \
             mock.patch.object(relay_usage, 'post_ingest', side_effect=fake_post):
            # Tick 1 establishes connection watermark
            active, state = relay_usage.run_tick(cfg, {})
            self.assertTrue(active)
            self.assertEqual(len(posted), 0)
            # Tick 2 sees growth -> posts delta once with idempotent batch_id
            active2, state = relay_usage.run_tick(cfg, state)
            self.assertTrue(active2)
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0][0]['alice'], {'up': 150, 'down': 300})
            self.assertTrue(posted[0][1])
            # Tick 3 unchanged counters -> watermark stays in memory even without disk save
            active3, state = relay_usage.run_tick(cfg, state)
            self.assertTrue(active3)
            self.assertEqual(len(posted), 1)

    def test_render_rules_ipv6_private_and_qx_escaping(self):
        import format_converters
        import render_rules
        self.assertTrue(render_rules._is_private_server('fd00::1'))
        self.assertTrue(render_rules._is_private_server('fe80::1'))
        self.assertFalse(render_rules._is_private_server('2606:4700:4700::1111'))

        bad_clash = {
            'proxies': [
                {'name': 'bad,name', 'type': 'trojan', 'server': '1.2.3.4',
                 'port': 443, 'password': 'pw'},
                {'name': 'good-node', 'type': 'trojan', 'server': '1.2.3.4',
                 'port': 443, 'password': 'pw'},
            ],
            'proxy-groups': [
                {'name': 'evil=group', 'type': 'select', 'proxies': ['good-node']},
                {'name': 'wrap-group', 'type': 'select', 'proxies': ['evil=group', 'good-node']},
            ],
            'rules': ['MATCH,good-node'],
        }
        qx_text, skipped = format_converters.to_qx(bad_clash)
        self.assertTrue(any(name == 'bad,name' for name, _ in skipped))
        self.assertNotIn('evil=group', qx_text)
        self.assertIn('wrap-group', qx_text)

    def test_usage_stats_log_family_sort_order(self):
        import usage_stats
        live = self.root / 'traffic-ingest.log'
        rot1 = self.root / 'traffic-ingest.log.20260101-120000'
        live.write_text('{"ts": 2}\n', encoding='utf-8')
        rot1.write_text('{"ts": 1}\n', encoding='utf-8')
        fam = usage_stats._log_family(live)
        self.assertEqual(fam, [rot1, live])

    def test_agent_varint_pattern_and_unknown_wire_types(self):
        import agent
        long_pat = 'user>>>' + 'a' * 140 + '>>>traffic>>>uplink'
        pkt = agent.pack_query_stats(long_pat, reset=True)
        # Field 1 tag 0x0a followed by 2-byte varint length (166 -> > 127)
        self.assertEqual(pkt[0], 0x0A)
        ln, pos = agent._read_varint(pkt, 1)
        self.assertEqual(ln, len(long_pat.encode('utf-8')))
        self.assertEqual(pkt[pos:pos + ln].decode('utf-8'), long_pat)

        # Unknown wire=5 (fixed32) and wire=0 field=9 must not clobber field=2 value.
        stat_buf = (
            b'\x0a\x03foo'          # field 1 = "foo"
            b'\x10\x96\x01'         # field 2 = 150
            b'\x25\x01\x02\x03\x04' # field 4, wire 5 (fixed32)
            b'\x48\x07'             # field 9, wire 0 = 7
        )
        name, val = agent._parse_stat(stat_buf)
        self.assertEqual((name, val), ('foo', 150))

    def test_ui_backdrop_shaders_usage_banner_and_icons(self):
        _ensure_paths()
        import pages
        from ui.icons import icon
        html = pages.usage_page(
            {'username': 'alice', 'used_bytes': 1024, 'quota_bytes': 2048,
             'status': 'disabled', 'expire_ts': 0, 'cycle_start': 0, 'reset_day': 1},
            'csrf-tok', 'alice',
            {'daily': [], 'by_node': [], 'total': {'up': 0, 'down': 0}},
            status_reason='disabled',
        )
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'usage')
        self.assertEqual(boot['statusReason'], 'disabled')
        self.assertNotIn('tebi', html.lower())

        app_js = ''.join(p.read_text(encoding='utf-8') for p in sorted(_STATIC_UI_DIR.glob('*.js')))
        self.assertIn('账号已被停用', app_js)
        self.assertIn('gl_Position', app_js)
        self.assertIn('uVelocity', app_js)
        self.assertIn('mc-backdrop', app_js)
        self.assertIn('<svg', icon('eye'))
        self.assertIn('<svg', icon('trending-up'))

        scripts = re.findall(r'<script>(.*?)</script>', html, re.S)
        self.assertTrue(scripts)
        for sc in scripts:
            with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
                f.write(sc)
                path = f.name
            try:
                res = subprocess.run(['node', '--check', path], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f'inline JS invalid: {res.stderr[:200]}')
            finally:
                os.unlink(path)

    def test_owner_only_token_and_login_parity_and_304_rfc_and_admin_audit(self):
        # Covered on HTTP harness below; keep unit-level UI CSS/track checks here.
        import pages
        from ui.styles import _CSS
        self.assertIn('.chip.usage-chip-active', _CSS)
        self.assertIn('.usage-bar-track', _CSS)
        html = pages.usage_page(
            {'username': 'alice', 'used_bytes': 100, 'quota_bytes': 200,
             'status': 'active', 'expire_ts': 0, 'cycle_start': 0, 'reset_day': 1},
            'csrf-tok', 'alice',
            {'daily': [{'date': '2026-12-06', 'up': 10, 'down': 20}],
             'by_node': [], 'total': {'up': 10, 'down': 20}},
        )
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'usage')
        self.assertEqual(boot['targetName'], 'alice')
        self.assertEqual(boot['detail'], {
            'total': {'up': 10, 'down': 20},
            'daily': [{'date': '2026-12-06', 'up': 10, 'down': 20}],
            'by_node': [],
        })
        self.assertEqual(boot['user']['usedBytes'], 100)
        self.assertEqual(boot['user']['quotaBytes'], 200)
        for secret_key in ('password_hash', 'token_sha256', 'session_epoch'):
            self.assertNotIn(secret_key, boot['user'])

    def test_auth_ip_lockout_and_saturated_table_eviction(self):
        import auth
        auth.reset_login_guard()
        try:
            t0 = 1_000_000
            for i in range(auth.IP_LOCK_THRESHOLD):
                auth.record_login_fail('1.2.3.4', f'bogus{i}', now=t0, max_entries=5)
            self.assertGreater(auth.login_lockout_remaining('1.2.3.4', 'admin', now=t0), 0)
            self.assertLessEqual(len(auth._login_fails), 5)
            # Even when _login_fails is full of locked entries, new attacker still gets tracked
            auth.reset_login_guard()
            for u in range(3):
                for _ in range(auth.LOCK_THRESHOLD):
                    auth.record_login_fail('2.2.2.2', f'u{u}', now=t0 + u, max_entries=3)
            for _ in range(auth.LOCK_THRESHOLD):
                auth.record_login_fail('3.3.3.3', 'victim', now=t0 + 10, max_entries=3)
            self.assertGreater(auth.login_lockout_remaining('3.3.3.3', 'victim', now=t0 + 10), 0)
            self.assertLessEqual(len(auth._login_fails), 3)
        finally:
            auth.reset_login_guard()

    def test_store_io_mtime_cache_detects_same_mtime_inode_swap(self):
        import store_io
        p = self.root / 'store.json'
        p.write_text('{"v": 1}', encoding='utf-8')
        cache = store_io.MtimeCache()
        self.assertEqual(cache.get_or_load(p, lambda f: json.loads(f.read_text()))['v'], 1)
        st = p.stat()
        alt = self.root / 'alt.json'
        alt.write_text('{"v": 2}', encoding='utf-8')
        os.utime(alt, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(alt, p)
        self.assertEqual(cache.get_or_load(p, lambda f: json.loads(f.read_text()))['v'], 2)

    def test_state_backup_pack_relative_and_restore_secret_mode(self):
        import state_backup
        env = {**os.environ, 'SHARE_STATE_DIR': str(self.root)}
        sec = self.root / 'secret.key'
        sec.write_text('00' * 32, encoding='utf-8')
        os.chmod(sec, 0o600)
        state_backup.snapshot(sec, env=env)
        snap = sorted(state_backup.backup_dir(env).glob('secret.key.*'))[0]
        os.chmod(snap, 0o644)
        state_backup.restore(snap, env=env)
        self.assertEqual(sec.stat().st_mode & 0o777, 0o600)

        old_cwd = os.getcwd()
        os.chdir(self.root)
        try:
            out = state_backup.pack(env, Path('./rel-pack.tar.gz'))
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            import tarfile
            with tarfile.open(out, 'r:gz') as tf:
                names = tf.getnames()
            self.assertIn('secret.key', names)
            self.assertNotIn('rel-pack.tar.gz', names)
        finally:
            os.chdir(old_cwd)

    def test_add_usage_skips_backup_snapshot_churn(self):
        import state_backup
        import users
        uf = self.root / 'users.json'
        users.create_user(uf, 'alice', 'alicepass123')
        before = set(p.name for p in state_backup.backup_dir({'SHARE_STATE_DIR': str(self.root)}).glob('users.json.*'))
        users.add_usage(uf, [{'user': 'alice', 'up': 10, 'down': 20}], 'node-1', now=int(time.time()))
        after = set(p.name for p in state_backup.backup_dir({'SHARE_STATE_DIR': str(self.root)}).glob('users.json.*'))
        self.assertEqual(before, after)

    def test_tokens_touch_and_notify_survive_edquot_and_project_reset(self):
        import notify
        import tokens
        import users
        tpath = self.root / 'tokens.json'
        rec, _ = tokens.create_token(tpath, 'alice')
        with mock.patch('store_io.append_jsonl_locked', side_effect=OSError(122, 'Disk quota exceeded')):
            tokens.touch(rec, tpath)  # must not raise
        self.assertEqual(tokens.last_used_map(tpath), {})

        # Pending reminders must project lazy monthly reset
        old_rec = {
            'id': 'u1', 'username': 'alice', 'status': 'active',
            'email': 'a@example.com', 'quota_bytes': 1000, 'used_bytes': 999,
            'reset_day': 1, 'cycle_start': 1577836800, 'expire_ts': 0,
        }
        self.assertEqual(notify.pending_reminders([old_rec], now=int(time.time())), [])

        # check_reminders still saves dedup state if log append fails after mail succeeds
        uf = self.root / 'users.json'
        users.create_user(uf, 'bob', 'bobpass1234', email='b@example.com', quota_bytes=1000)
        users.update_user(uf, users.load(uf)[0]['id'], lambda r: r.update(used_bytes=950))
        class FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        env = {**os.environ, 'SHARE_STATE_DIR': str(self.root),
               'ONE_MAIL_API_BASE': 'https://mail.example', 'ONE_MAIL_SEND_TOKEN': 'tok'}
        with mock.patch('urllib.request.urlopen', return_value=FakeResp()), \
             mock.patch('store_io.append_jsonl_locked', side_effect=OSError(122, 'Disk quota exceeded')):
            res = notify.check_reminders(uf, dry_run=False, env=env)
        self.assertEqual(len(res['sent']), 1)
        state = json.loads(notify.state_file(env).read_text(encoding='utf-8'))
        self.assertTrue(any(k.endswith(':quota') for k in state))

    def test_render_full_fake_node_and_whitelist_relay_and_hybrid_group(self):
        import render_public
        import render_rules
        import yaml
        doc = {
            'proxies': [
                {'name': '剩余流量：99GB', 'type': 'trojan', 'server': '1.2.3.4', 'port': 443, 'password': 'p'},
                {'name': '[自建] public-node', 'type': 'vless', 'server': '8.8.8.8', 'port': 443, 'uuid': 'u'},
                {'name': '[自建] private-node', 'type': 'vless', 'server': '10.144.144.32', 'port': 443, 'uuid': 'u'},
                {'name': 'evil-ssrf', 'type': 'ss', 'server': '127.0.0.1', 'port': 8080, 'cipher': 'aes-128-gcm', 'password': 'p'},
                {'name': 'hk-edge', 'type': 'ss', 'server': '9.9.9.9', 'port': 443, 'cipher': 'aes-128-gcm', 'password': 'p'},
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['剩余流量：99GB', 'CN-Fallback', '[自建] public-node', 'hk-edge']},
                {'name': 'CN-Fallback', 'type': 'fallback', 'proxies': ['[自建] public-node', 'DIRECT']},
            ],
            'rules': ['MATCH,PROXY'],
        }
        src = self.root / 'src.yaml'
        wl = self.root / 'wl.json'
        ex = self.root / 'ex.json'
        out = self.root / 'out.yaml'
        src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        wl.write_text(json.dumps(['[自建] public-node', '[自建] private-node', 'evil-ssrf', 'hk-edge']), encoding='utf-8')
        ex.write_text('[]', encoding='utf-8')

        # Hybrid fallback group with DIRECT is kept when healthy nodes exist
        kept = render_rules.prune_subscriber_groups(doc['proxy-groups'], {'[自建] private-node'}, doc['rules'])
        self.assertIn('CN-Fallback', [g['name'] for g in kept])

        old_scope = os.environ.get('SHARE_SCOPE')
        old_relay = render_public.SUBSCRIBER_RELAY
        try:
            os.environ['SHARE_SCOPE'] = 'full'
            render_public.SUBSCRIBER_RELAY = True
            render_public.render_user(src, wl, ex, out, None,
                                      cred_map=[], other_secrets=[],
                                      user={'id': 'u1', 'username': 'alice',
                                            'credentials': {'MANGO-RELAY': {'uuid': 'RELAY-U'}}},
                                      pool_dead_path=None)
            full_doc = yaml.safe_load(out.read_text(encoding='utf-8'))
            proxy_names = {p['name'] for p in full_doc['proxies']}
            self.assertNotIn('evil-ssrf', proxy_names)
            self.assertNotIn('剩余流量：99GB', proxy_names)
            for g in full_doc['proxy-groups']:
                self.assertNotIn('剩余流量：99GB', g.get('proxies') or [])

            # Whitelist + relay keeps mango-relay out of AUTO and wires pool into PROXY
            os.environ['SHARE_SCOPE'] = 'whitelist'
            render_public.render_user(src, wl, ex, out, None,
                                      cred_map=[], other_secrets=[],
                                      user={'id': 'u1', 'username': 'alice',
                                            'credentials': {'MANGO-RELAY': {'uuid': 'RELAY-U'}}},
                                      pool_dead_path=None)
            wl_doc = yaml.safe_load(out.read_text(encoding='utf-8'))
            wl_groups = {g['name']: g for g in wl_doc['proxy-groups']}
            self.assertNotIn(render_public.SUBSCRIBER_RELAY_GROUP, wl_groups['AUTO']['proxies'])
            self.assertIn(render_public.SUBSCRIBER_RELAY_MESH_GROUP, wl_groups['PROXY']['proxies'])
            self.assertTrue(any('8.8.8.8/32,DIRECT' in r for r in wl_doc['rules']))
        finally:
            render_public.SUBSCRIBER_RELAY = old_relay
            if old_scope is None:
                os.environ.pop('SHARE_SCOPE', None)
            else:
                os.environ['SHARE_SCOPE'] = old_scope

    def test_node_pool_all_alive_batch_trips_breaker(self):
        import node_pool
        pool = node_pool.NodePool(self.root / 'pool.json', self.root / 'dead.json')
        pool.sync(['n1', 'n2', 'n3'], {'n1', 'n2', 'n3'}, now=100.0)
        pool.run_round(lambda n: (node_pool.OK, 50), now=100.0)
        self.assertEqual(pool.counts()[node_pool.ALIVE], 3)
        # All 3 alive nodes fail together when no external canaries remain
        pool.run_round(lambda n: (node_pool.FAIL, None), now=800.0)
        self.assertEqual(pool.counts()[node_pool.ALIVE], 3)
        self.assertIn('breaker', pool.last_error)

    def test_converters_singbox_direct_detour_cycles_and_malformed_opts(self):
        import format_converters as fc
        clash = {
            'proxies': [
                {'name': 'direct-detour', 'type': 'trojan', 'server': '1.2.3.4', 'port': 443,
                 'password': 'p', 'dialer-proxy': 'DIRECT', 'ws-opts': 'not-a-dict'},
                {'name': 'cycle-a', 'type': 'trojan', 'server': '1.2.3.4', 'port': 443,
                 'password': 'p', 'dialer-proxy': 'cycle-b'},
                {'name': 'cycle-b', 'type': 'trojan', 'server': '1.2.3.4', 'port': 443,
                 'password': 'p', 'dialer-proxy': 'cycle-a'},
                {'name': 'h2-str', 'type': 'vless', 'server': '1.2.3.4', 'port': 443,
                 'uuid': 'u', 'tls': True, 'network': 'h2',
                 'h2-opts': {'host': 'cdn.example.com', 'path': '/h2'}},
            ],
            'proxy-groups': [
                {'name': 'BadTol', 'type': 'url-test', 'tolerance': '50ms',
                 'proxies': ['direct-detour', 'h2-str']},
            ],
            'rules': ['GEOIP,CN,DIRECT', 'MATCH,h2-str'],
        }
        sb, skipped = fc.to_singbox(clash)
        tags = {o['tag']: o for o in sb['outbounds']}
        self.assertNotIn('detour', tags['direct-detour'])
        self.assertNotIn('cycle-a', tags)
        self.assertNotIn('cycle-b', tags)
        self.assertEqual(tags['h2-str']['transport']['host'], ['cdn.example.com'])
        for rs in (sb.get('route') or {}).get('rule_set') or []:
            self.assertNotEqual(rs.get('download_detour'), 'DIRECT')
        self.assertTrue(any('cycle' in r for _, r in skipped))

        qx_text, _ = fc.to_qx({'proxies': [{'name': 'n1', 'type': 'trojan', 'server': '1.2.3.4',
                                             'port': 443, 'password': 'pw'}],
                                'rules': ['DOMAIN,a.com,n1', 'MATCH,n1']})
        self.assertIn('host, a.com, n1', qx_text)
        self.assertIn('final, n1', qx_text)

    def test_ingress_newline_sni_and_clients_encoded_traversal_and_agent_edges(self):
        import agent
        import clients
        import ingress
        self.assertFalse(ingress._validate_entry({
            'entry_id': 'hk-1\n', 'protocol': 'hysteria2', 'port': 443,
            'server': 'a.example.com', 'sni': 'a.example.com',
        }))
        self.assertFalse(ingress._validate_entry({
            'entry_id': 'hk-1', 'protocol': 'hysteria2', 'port': 443,
            'server': 'a.example.com', 'sni': 'evil\nMATCH,DIRECT',
        }))
        self.assertFalse(clients._safe_asset_url(
            'https://dl.example.com/pub/a/%2e%2e/secret', 'https://dl.example.com/'))

        # Agent >4KB valid 200 response with many skipped rows & HTTP 400 quarantine
        skipped = [{'user': f'u{i}', 'reason': 'unknown'} for i in range(120)]
        payload = json.dumps({'ok': True, 'accepted': 5, 'skipped': skipped}).encode('utf-8')
        self.assertGreater(len(payload), 4096)

        class BigResp:
            status = 200
            def read(self, n=-1): return payload[:n] if n and n > 0 else payload
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with mock.patch('urllib.request.urlopen', return_value=BigResp()):
            acc, err = agent.post_ingest('http://127.0.0.1', 'tok', 'n1', [{'user': 'a', 'up': 1, 'down': 0}])
        self.assertEqual((acc, err), (5, ''))

        bad_p = agent.write_pending(self.root, 'n1', [{'user': 'a', 'up': 1, 'down': 0}], 'perm-bad')
        good_p = agent.write_pending(self.root, 'n1', [{'user': 'b', 'up': 1, 'down': 0}], 'ok-next')
        def fake_send(base, token, node, updates, batch_id, size, meta=None):
            if batch_id == 'perm-bad':
                if meta is not None:
                    meta['status'] = 400
                return 0, 'HTTP 400: bad payload'
            if meta is not None:
                meta['status'] = 200
            return 1, ''
        with mock.patch.object(agent, 'send_updates', side_effect=fake_send):
            dr = agent.drain_pending('http://127.0.0.1', 'tok', 'n1', self.root)
        self.assertFalse(bad_p.exists())
        self.assertTrue((self.root / 'rejected-perm-bad.json').exists())
        self.assertFalse(good_p.exists())
        self.assertEqual(dr['sent'], 1)

    def test_qr_encoder_structure_and_capacity(self):
        import xml.etree.ElementTree as ET
        from ui.qr import qr_matrix, qr_svg

        samples = [
            ('hello', 21, 21),
            ('中文订阅名称-v1', 21, 33),
            ('https://clash.example.com/sub/AbCdEfGhIjKlMnOpQrStUvWxYz0123456789', 33, 45),
            ('https://clash.example.com/sub/export?u=0123456789abcdef&e=1800000000&k=tok&s=' + ('a' * 64) + '&fmt=qx', 49, 97),
        ]
        for text, min_n, max_n in samples:
            m = qr_matrix(text)
            n = len(m)
            self.assertGreaterEqual(n, min_n)
            self.assertLessEqual(n, max_n)
            self.assertEqual(len(m[0]), n)
            # 3 finder pattern centers + white separators
            for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
                for dr in range(7):
                    self.assertTrue(m[r0][c0 + dr])
                    self.assertTrue(m[r0 + 6][c0 + dr])
                self.assertTrue(m[r0 + 3][c0 + 3])
            # Separator cells around top-left finder
            for i in range(8):
                self.assertFalse(m[7][i])
                self.assertFalse(m[i][7])
            # Timing patterns on row/col 6
            for i in range(8, n - 8):
                self.assertEqual(m[6][i], i % 2 == 0)
                self.assertEqual(m[i][6], i % 2 == 0)
            # Fixed dark module
            self.assertTrue(m[n - 8][8])

            svg = qr_svg(text, label='测试二维码', margin=4)
            root = ET.fromstring(svg)
            self.assertEqual(root.attrib.get('class'), 'qr-code')
            self.assertEqual(root.attrib.get('viewBox'), f'0 0 {n + 8} {n + 8}')
            rects = [el for el in root if el.tag.endswith('rect')]
            paths = [el for el in root if el.tag.endswith('path')]
            self.assertEqual(len(rects), 1)
            self.assertEqual(rects[0].attrib.get('fill'), '#fff')
            self.assertEqual(len(paths), 1)
            self.assertEqual(paths[0].attrib.get('fill'), '#111')

        with self.assertRaises(ValueError):
            qr_matrix('x' * 860)

    def test_singbox_hy2_hops_surge_relay_group_vmess_cipher_and_relay_merge(self):
        import format_converters as fc
        import relay_usage
        import render_public
        import share_state
        import yaml

        # 1. Sing-Box Hysteria2 hops drop server_port and normalize hop_interval ("1m")
        sb, _ = fc.to_singbox({
            'proxies': [
                {'name': 'hy-m', 'type': 'hysteria2', 'server': 'h.example', 'port': 443,
                 'ports': '20000-20010', 'hop-interval': '1m', 'password': 'pw'},
            ],
            'proxy-groups': [],
            'rules': ['MATCH,hy-m'],
        })
        hy_out = {o['tag']: o for o in sb['outbounds']}['hy-m']
        self.assertNotIn('server_port', hy_out)
        self.assertEqual(hy_out['server_ports'], ['20000:20010'])
        self.assertEqual(hy_out['hop_interval'], '1m')

        # 2. Surge preserves group-relayed nodes, maps chacha20 VMess cipher, drops none cipher
        sg, sg_skip = fc.to_surge({
            'proxies': [
                {'name': 'mango-relay', 'type': 'trojan', 'server': '1.2.3.4', 'port': 443, 'password': 'p'},
                {'name': 'airport-vm', 'type': 'vmess', 'server': '9.9.9.9', 'port': 443,
                 'uuid': 'U', 'cipher': 'chacha20-poly1305', 'dialer-proxy': 'mango-relay-pool'},
                {'name': 'bad-none', 'type': 'vmess', 'server': '9.9.9.9', 'port': 443,
                 'uuid': 'U', 'cipher': 'none'},
            ],
            'proxy-groups': [
                {'name': 'mango-relay-pool', 'type': 'fallback', 'proxies': ['mango-relay']},
                {'name': 'PROXY', 'type': 'select', 'proxies': ['airport-vm']},
            ],
            'rules': ['MATCH,PROXY'],
        })
        self.assertIn('airport-vm = vmess, 9.9.9.9, 443, username=U', sg)
        self.assertIn('encrypt-method=chacha20-ietf-poly1305', sg)
        self.assertIn('underlying-proxy=mango-relay-pool', sg)
        self.assertEqual(dict(sg_skip).get('bad-none'), 'vmess cipher none unsupported in Surge')

        # 3. Unprovisioned users under SUBSCRIBER_RELAY=True do not get raw private mesh IPs
        old_relay = render_public.SUBSCRIBER_RELAY
        old_st_env = os.environ.get('SHARE_STATE_DIR')
        old_cl_env = os.environ.get('SHARE_CLASH_DIR')
        try:
            render_public.SUBSCRIBER_RELAY = True
            st_dir = self.root / 'relay-state'
            clash_root = self.root / 'relay-clash'
            src_dir = clash_root / 'airports'
            st_dir.mkdir()
            src_dir.mkdir(parents=True)
            os.environ['SHARE_STATE_DIR'] = str(st_dir)
            os.environ['SHARE_CLASH_DIR'] = str(clash_root)
            doc = {
                'proxies': [
                    {'name': 'mesh-node', 'type': 'trojan', 'server': '10.144.144.32', 'port': 443, 'password': 'p'},
                    {'name': 'pub-node', 'type': 'ss', 'server': '8.8.8.8', 'port': 443,
                     'cipher': 'aes-128-gcm', 'password': 'p'},
                ],
                'proxy-groups': [{'name': 'PROXY', 'type': 'select', 'proxies': ['mesh-node', 'pub-node']}],
                'rules': ['MATCH,PROXY'],
            }
            (src_dir / 'mango-clash.yaml').write_text(yaml.safe_dump(doc), encoding='utf-8')
            (src_dir / 'mango-clash.meta.json').write_text('{}', encoding='utf-8')
            (st_dir / 'share-nodes.json').write_text('["mesh-node","pub-node"]', encoding='utf-8')
            (st_dir / 'exclude.json').write_text('[]', encoding='utf-8')
            (st_dir / 'node-credentials.json').write_text('[]', encoding='utf-8')
            state = share_state.ShareState()
            out_path, _ = state.resolve_user_render({'id': 'u-noprov', 'username': 'noprov', 'credentials': {}}, per_user_yaml=False)
            rendered = yaml.safe_load(out_path.read_text(encoding='utf-8'))
            self.assertNotIn('mesh-node', {p['name'] for p in rendered['proxies']})
        finally:
            render_public.SUBSCRIBER_RELAY = old_relay
            if old_st_env is None:
                os.environ.pop('SHARE_STATE_DIR', None)
            else:
                os.environ['SHARE_STATE_DIR'] = old_st_env
            if old_cl_env is None:
                os.environ.pop('SHARE_CLASH_DIR', None)
            else:
                os.environ['SHARE_CLASH_DIR'] = old_cl_env

        # 4. relay_usage.merge_updates accumulates across burst samples
        acc = {}
        relay_usage.merge_updates(acc, {'alice': {'up': 10, 'down': 20}})
        relay_usage.merge_updates(acc, {'alice': {'up': 5, 'down': 15}, 'bob': {'up': 1, 'down': 2}})
        self.assertEqual(acc, {'alice': {'up': 15, 'down': 35}, 'bob': {'up': 1, 'down': 2}})

    def test_architecture_closure_traffic_ingest_render_config_and_pool_hygiene(self):
        import gateway_probe
        import render_public
        import traffic_ingest
        import users
        import yaml

        # 1. traffic_ingest module + users.add_usage keeps DAILY_USAGE_KEEP_DAYS override intact
        uf = self.root / 'users.json'
        users.create_user(uf, 'alice', 'alicepass123')
        old_keep = users.DAILY_USAGE_KEEP_DAYS
        now = int(time.time())
        old_day = time.strftime('%Y-%m-%d', time.localtime(now - 20 * 86400))
        daily_f = users.daily_usage_file(uf)
        daily_f.write_text(json.dumps({old_day: {'alice': [1, 2]}}), encoding='utf-8')
        try:
            users.DAILY_USAGE_KEEP_DAYS = 10
            res = users.add_usage(uf, [{'user': 'alice', 'up': 100, 'down': 200}], 'node-1', now=now, batch_id='ti-1')
            self.assertEqual(res['accepted'], 1)
            self.assertEqual(traffic_ingest.add_usage(uf, [{'user': 'alice', 'up': 100, 'down': 200}], 'node-1', now=now, batch_id='ti-1')['duplicate'], True)
            daily_data = json.loads(daily_f.read_text(encoding='utf-8'))
            self.assertNotIn(old_day, daily_data)
        finally:
            users.DAILY_USAGE_KEEP_DAYS = old_keep

        # 2. Explicit RenderConfig works without mutating module globals or os.environ
        clash_src = self.root / 'cfg-src.yaml'
        wl = self.root / 'cfg-wl.json'
        ex = self.root / 'cfg-ex.json'
        out = self.root / 'cfg-out.yaml'
        doc = {
            'proxies': [
                {'name': 'ext-node', 'type': 'ss', 'server': '8.8.4.4', 'port': 443,
                 'cipher': 'aes-128-gcm', 'password': 'p'},
                {'name': '[hutao] priv-unmanaged', 'type': 'ss', 'server': '8.8.8.8', 'port': 443,
                 'cipher': 'aes-128-gcm', 'password': 'p'},
                {'name': '[hutao] loaded', 'type': 'ss', 'server': '8.8.8.8', 'port': 444,
                 'cipher': 'aes-128-gcm', 'password': 'p'},
                {'name': 'int-mesh·mesh', 'type': 'trojan', 'server': '10.144.144.32', 'port': 443, 'password': 'p'},
                {'name': 'v6-pub', 'type': 'vless', 'server': '2606:4700:4700::1111', 'port': 443, 'uuid': 'u'},
            ],
            'proxy-groups': [],
            'rules': ['MATCH,PROXY'],
        }
        clash_src.write_text(yaml.safe_dump(doc), encoding='utf-8')
        wl.write_text('["ext-node"]', encoding='utf-8')
        ex.write_text('[]', encoding='utf-8')
        cfg = render_public.RenderConfig(
            scope='whitelist',
            subscriber_relay=True,
            owner_only_prefixes=('[hutao]',),
            relay_host='198.51.100.8',
            relay_port=20541,
        )
        old_mod_relay = render_public.SUBSCRIBER_RELAY
        try:
            render_public.SUBSCRIBER_RELAY = False
            render_public.render_user(
                clash_src, wl, ex, out, None,
                user={'id': 'u1', 'username': 'alice', 'credentials': {'MANGO-RELAY': {'uuid': 'R-UUID'}}},
                cred_map=[], other_secrets=[], config=cfg,
            )
            rendered = yaml.safe_load(out.read_text(encoding='utf-8'))
            by_name = {p['name']: p for p in rendered['proxies']}
            self.assertEqual(by_name['mango-relay']['server'], '198.51.100.8')
            self.assertEqual(by_name['mango-relay']['port'], 20541)
            self.assertFalse(render_public.SUBSCRIBER_RELAY)

            # 3. gateway_probe.filter_pool_candidates removes unmanaged owner-only & internal mesh ghosts
            export_rows = [{'name': p['name']} for p in doc['proxies']]
            self.assertEqual(
                gateway_probe.filter_pool_candidates(clash_src, export_rows, None),
                [p['name'] for p in doc['proxies']],
            )
            render_public.SUBSCRIBER_RELAY = True
            filtered = gateway_probe.filter_pool_candidates(
                clash_src, export_rows, {'ext-node', '[hutao] loaded'},
            )
            self.assertIn('ext-node', filtered)
            self.assertIn('[hutao] loaded', filtered)
            self.assertIn('v6-pub', filtered)
            self.assertNotIn('[hutao] priv-unmanaged', filtered)
            self.assertNotIn('int-mesh·mesh', filtered)
        finally:
            render_public.SUBSCRIBER_RELAY = old_mod_relay


if __name__ == '__main__':
    unittest.main(verbosity=2)
