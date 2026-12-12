"""Subscription endpoints: /sub/<token>, /sub/download, /sub/export, /info/<token>."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import threading
from collections import OrderedDict
from urllib.parse import parse_qs, quote, urlsplit

import format_converters as fmtconv
import share_constants as const
import tokens as token_store
import users


_CONVERT_CACHE: 'OrderedDict[tuple, bytes]' = OrderedDict()
_CONVERT_CACHE_MAX = 16
_CONVERT_LOCK = threading.Lock()


class SubRoutesMixin:
    _FMT_META = {
        'clash': ('text/yaml; charset=utf-8', ''),
        'singbox': ('application/json; charset=utf-8', '-singbox'),
        'surge': ('text/plain; charset=utf-8', '-surge'),
        'qx': ('text/plain; charset=utf-8', '-qx'),
        'uri': ('text/plain; charset=utf-8', '-urilist'),
    }

    def _token(self) -> str:
        parts = urlsplit(self.path).path.split('/')
        return parts[-1] if len(parts) >= 3 else ''

    def _authorized(self) -> bool:
        token = self._token()
        rec = token_store.verify(token_store.token_file(), token)
        if rec is None:
            self._ctx.constant_delay()
            return False
        self._rec = rec
        return True

    def _sub_user_gate(self) -> tuple:
        """Token -> owning user -> service gate. Returns (user, ok, reason).
        Legacy tokens with no bound owner pass through (user=None, ok=True)."""
        rec = getattr(self, '_rec', None)
        if not rec:
            return None, True, ''
        records = users.load_cached(users.users_file())
        user = users.find_by_token_id(records, rec.get('id'))
        if user is None:
            owner_id = str(rec.get('owner') or '')
            if not owner_id:
                return None, True, ''
            owner = users.find_by_id(records, owner_id)
            if owner is None:
                return None, False, 'disabled'
            if owner.get('token_id') and owner.get('token_id') != rec.get('id'):
                return owner, False, 'revoked'
            user = owner
        return users.refresh_and_check(users.users_file(), user)

    @staticmethod
    def _userinfo_header(user: dict | None) -> str | None:
        if not user:
            return None
        parts = ['upload=0', f"download={int(user.get('used_bytes', 0) or 0)}"]
        quota = int(user.get('quota_bytes') or 0)
        if quota > 0:
            parts.append(f'total={quota}')
        expire = int(user.get('expire_ts') or 0)
        if expire > 0:
            parts.append(f'expire={expire}')
        return '; '.join(parts)

    def _user_yaml_bytes(self, user: dict) -> bytes:
        state = self._ctx.state
        body_path, _ = state.resolve_user_render(
            user, per_user_yaml=self._ctx.per_user_yaml, require_global=False)
        try:
            return body_path.read_bytes() if body_path.exists() else b''
        except OSError:
            return b''

    def _convert_body(self, fmt: str, body: bytes,
                      managed_url: str | None = None) -> tuple[bytes, str]:
        """Convert the Clash YAML body to `fmt`; returns (bytes, effective_fmt).
        Unknown or failing conversions fall back to ('clash', body) so headers
        always match the returned payload."""
        fmt = (fmt or 'clash').lower()
        if fmt == 'clash' or fmt not in self._FMT_META:
            return body, 'clash'
        key = (hashlib.sha256(body).digest(), fmt, managed_url)
        with _CONVERT_LOCK:
            hit = _CONVERT_CACHE.get(key)
            if hit is not None:
                _CONVERT_CACHE.move_to_end(key)
                return hit, fmt
        try:
            clash = const.yaml_load(body.decode('utf-8'))
            if not isinstance(clash, dict):
                raise ValueError('mirror is not a mapping')
            if fmt == 'singbox':
                text, skipped = fmtconv.to_singbox_json(clash)
            elif fmt == 'surge':
                text, skipped = fmtconv.to_surge(clash, managed_url=managed_url)
            elif fmt == 'qx':
                text, skipped = fmtconv.to_qx(clash)
            else:
                text, skipped = fmtconv.to_uri_list(clash)
        except Exception as e:
            sys.stderr.write(f'mango-share ERROR convert fmt={fmt}: {type(e).__name__}: {e}\n')
            return body, 'clash'
        out = text.encode('utf-8')
        sys.stderr.write(f'mango-share convert fmt={fmt} skipped={len(skipped)}\n')
        with _CONVERT_LOCK:
            _CONVERT_CACHE[key] = out
            while len(_CONVERT_CACHE) > _CONVERT_CACHE_MAX:
                _CONVERT_CACHE.popitem(last=False)
        return out, fmt

    def _serve_sub_download(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect('/login')
            return
        user, ok, reason = users.refresh_and_check(users.users_file(), user)
        if not ok:
            self._redirect('/dashboard?err=' + quote(reason))
            return
        qs = parse_qs(urlsplit(self.path).query)
        fmt = (qs.get('fmt') or ['clash'])[0].lower()
        raw_yaml = self._user_yaml_bytes(user)
        if not raw_yaml:
            self._send(500, b'{"error":"render failed"}')
            return
        body, eff_fmt = self._convert_body(fmt, raw_yaml)
        ctype, title_suffix = self._FMT_META.get(eff_fmt, self._FMT_META['clash'])
        safe = re.sub(r'[^A-Za-z0-9_-]', '', str(user.get('username') or 'user')) or 'user'
        self._send(200, body, ctype=ctype,
                   headers=[('Content-Disposition',
                             f'attachment; filename=mango-connect-{safe}{title_suffix}'),
                            ('Cache-Control', 'no-store')])

    def _serve_sub_export(self) -> None:
        """Signed export for client one-click import links (token-epoch bound)."""
        qs = parse_qs(urlsplit(self.path).query)
        uid = (qs.get('u') or [''])[0]
        exp = (qs.get('e') or ['0'])[0]
        generation = (qs.get('k') or [''])[0]
        sig = (qs.get('s') or [''])[0]
        try:
            secret = users.load_secret()
        except OSError:
            self._send(500, json.dumps({'error': 'server error'}).encode())
            return
        try:
            exp_i = int(exp or 0)
        except ValueError:
            exp_i = -1
        records = users.load_cached(users.users_file())
        user = users.find_by_id(records, uid)
        if user is not None:
            if not users.export_link_ok(secret, uid, exp_i, sig,
                                        generation=generation,
                                        current_generation=str(user.get('token_id') or '')):
                user = None
        if user is None:
            self._ctx.constant_delay()
            self._send(401, json.dumps({'error': 'expired or invalid export link; '
                                                're-open the dashboard to get a fresh one'}).encode())
            return
        user, ok, reason = users.refresh_and_check(users.users_file(), user)
        if not ok:
            self._send(401, json.dumps({'error': reason}).encode())
            return
        fmt = (qs.get('fmt') or ['clash'])[0].lower()
        host = self._ctx.pages.public_host()
        managed = f'{host}{self.path}' if fmt == 'surge' else None
        raw_yaml = self._user_yaml_bytes(user)
        if not raw_yaml:
            self._send(500, b'{"error":"render failed"}')
            return
        body, eff_fmt = self._convert_body(fmt, raw_yaml, managed_url=managed)
        ctype, title_suffix = self._FMT_META.get(eff_fmt, self._FMT_META['clash'])
        safe = re.sub(r'[^A-Za-z0-9_-]', '', str(user.get('username') or 'user')) or 'user'
        headers = [
            ('Content-Disposition', f'attachment; filename=mango-connect-{safe}{title_suffix}'),
            ('Cache-Control', 'private, no-store'),
            ('profile-title', f'mango-connect-{safe}{title_suffix}'),
            ('profile-update-interval', '6'),
        ]
        userinfo = self._userinfo_header(user)
        if userinfo:
            headers.append(('subscription-userinfo', userinfo))
        self._send(200, body, ctype=ctype, headers=headers)

    def _serve_sub(self) -> None:
        if not self._authorized():
            self._send(401, b'', headers={'WWW-Authenticate': 'Bearer'})
            return
        user, ok, reason = self._sub_user_gate()
        if not ok:
            self._send(401, json.dumps({'error': reason}).encode(),
                       headers={'WWW-Authenticate': 'Bearer'})
            return
        state = self._ctx.state
        try:
            body_path, stale = state.resolve_user_render(
                user, per_user_yaml=self._ctx.per_user_yaml, require_global=True)
        except Exception as e:
            sys.stderr.write(f'mango-share ERROR render failed: {e}\n')
            self._send(500, b'{"error":"render failed"}')
            return
        body = body_path.read_bytes()
        qs = parse_qs(urlsplit(self.path).query)
        fmt = (qs.get('fmt') or ['clash'])[0].lower()
        host = self._ctx.pages.public_host()
        managed = f'{host}{self.path}' if fmt == 'surge' else None
        body, eff_fmt = self._convert_body(fmt, body, managed_url=managed)
        ctype, title_suffix = self._FMT_META.get(eff_fmt, self._FMT_META['clash'])
        userinfo = self._userinfo_header(user)
        digest = hashlib.sha256(body + b'\0' + (userinfo or '').encode()).hexdigest()
        etag = f'"{digest}"'
        token_store.touch(self._rec, token_store.token_file())
        profile_title = f'{const.PROFILE_TITLE}{title_suffix}'
        disposition = f'attachment; filename={profile_title}'
        if body_path != state.paths['out'] and user is not None:
            safe = re.sub(r'[^A-Za-z0-9_-]', '', str(user.get('username') or ''))
            if safe:
                profile_title = f'{const.PROFILE_TITLE}-{safe}{title_suffix}'
                disposition = f'attachment; filename={profile_title}'
        inm = (self.headers.get('If-None-Match') or '').strip()
        if inm and self._etag_matches(inm, etag):
            self._send(304, b'', headers={'ETag': etag,
                                          'Cache-Control': 'private, no-cache',
                                          'profile-title': profile_title})
            return
        headers = {
            'ETag': etag,
            'Cache-Control': 'private, no-cache',
            'Content-Disposition': disposition,
            'profile-update-interval': '6',
            'profile-title': profile_title,
        }
        if userinfo:
            headers['subscription-userinfo'] = userinfo
        headers['profile-web-page-url'] = f'{host}/dashboard'
        if stale:
            headers['X-Mango-Share-Stale'] = '1'
        self._send(200, body, ctype=ctype, headers=headers)

    @staticmethod
    def _etag_matches(header_value: str, current_etag: str) -> bool:
        """Match comma-separated or weak-prefixed ETags (e.g. Cloudflare W/"...")."""
        for tag in header_value.split(','):
            t = tag.strip()
            if not t:
                continue
            if t == '*':
                return True
            if t.startswith('W/') or t.startswith('w/'):
                t = t[2:].strip()
            if hmac.compare_digest(t.encode(), current_etag.encode()):
                return True
        return False

    def _serve_info(self) -> None:
        if not self._authorized():
            self._send(401, b'', headers={'WWW-Authenticate': 'Bearer'})
            return
        state = self._ctx.state
        try:
            meta = state.ensure_fresh()
        except Exception as e:
            sys.stderr.write(f'mango-share ERROR render failed: {e}\n')
            meta = state.read_meta()
            if not meta:
                self._send(500, b'{"error":"render failed"}')
                return
        user, ok, reason = self._sub_user_gate()
        payload = {
            'profile': const.PROFILE_TITLE,
            'render_rev': meta.get('render_rev'),
            'node_count': meta.get('node_count'),
            'generated_at': meta.get('generated_at'),
            'recipient': self._rec.get('name'),
        }
        if user:
            payload['service'] = 'ok' if ok else reason
            payload['used_bytes'] = int(user.get('used_bytes', 0) or 0)
            payload['quota_bytes'] = int(user.get('quota_bytes') or 0)
            payload['expire_ts'] = int(user.get('expire_ts') or 0)
        self._send(200, json.dumps(payload, ensure_ascii=False).encode())
