"""Shared HTTP handler base: cookies, sessions, CSRF, security headers, health."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import math
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import render_public
import share_constants as const
import usage_outbox
import users


# Whole-site CSP: every asset is same-origin (brand PNG, inline style/script
# for the self-contained SSR pages), no third-party anything by design.
_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'self'"
)

_TOKEN_IN_PATH = re.compile(r'(/(?:sub|info)/)([^?\s]+)')

_STATIC_UI_DIR = Path(__file__).resolve().parent.parent / 'ui' / 'static'
_STATIC_UI_FILE_RE = re.compile(r'^[a-z0-9][a-z0-9-]*\.(js|css)$')
_STATIC_UI_HASHED_CHUNK_RE = re.compile(r'^chunk-[a-z0-9-]+-[0-9a-f]{8}\.js$')
_STATIC_EXT_TYPES = {
    'js': 'application/javascript; charset=utf-8',
    'css': 'text/css; charset=utf-8',
}
_STATIC_CACHE_LOCK = threading.Lock()
_STATIC_CACHE: dict[Path, tuple[tuple[int, int], bytes, bytes, str]] = {}


def _load_static_cached(path: Path, *, compress: bool) -> tuple[bytes, bytes, str] | None:
    """Return (raw_bytes, gzip_bytes, strong_etag) cached by (mtime_ns, size)."""
    try:
        st = path.stat()
    except OSError:
        return None
    sig = (int(st.st_mtime_ns), int(st.st_size))
    with _STATIC_CACHE_LOCK:
        cached = _STATIC_CACHE.get(path)
        if cached and cached[0] == sig and (not compress or cached[2] or not cached[1]):
            return cached[1], cached[2], cached[3]
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
    gz = gzip.compress(raw, compresslevel=6) if compress else b''
    with _STATIC_CACHE_LOCK:
        _STATIC_CACHE[path] = (sig, raw, gz, etag)
    return raw, gz, etag


def _static_etag_matches(header_value: str, current_etag: str) -> bool:
    """Match If-None-Match tags (including weak W/\"...\") against current_etag."""
    target = current_etag.strip()
    if target.startswith(('W/', 'w/')):
        target = target[2:].strip()
    for part in (header_value or '').split(','):
        tok = part.strip()
        if not tok:
            continue
        if tok == '*':
            return True
        if tok.startswith(('W/', 'w/')):
            tok = tok[2:].strip()
        if len(tok) == len(target) and hmac.compare_digest(
            tok.encode('latin-1', 'ignore'),
            target.encode('latin-1', 'ignore'),
        ):
            return True
    return False


def _accepts_gzip(header_value: str) -> bool:
    """Return True when Accept-Encoding permits gzip (without q=0)."""
    for part in (header_value or '').lower().split(','):
        token = part.strip()
        if not token:
            continue
        name, *params = [p.strip() for p in token.split(';')]
        if name not in ('gzip', 'x-gzip'):
            continue
        q_zero = False
        for param in params:
            if param.startswith('q='):
                try:
                    if float(param[2:].strip()) <= 0.0:
                        q_zero = True
                except ValueError:
                    pass
        if not q_zero:
            return True
    return False


def _html_security_headers() -> list:
    """Headers for HTML faces (defense-in-depth on top of the fully
    self-contained pages: no framing, no referrer leak, no sniffing)."""
    return [
        ('Content-Security-Policy', _CSP),
        ('X-Frame-Options', 'DENY'),
        ('Referrer-Policy', 'no-referrer'),
    ]


def _csv_cell(value: Any) -> str:
    """Neutralise spreadsheet formula injection: audit fields carry
    user-controlled text (usernames, login attempts), and a cell starting
    with = + - @ (or tab/CR) is executed by Excel/Sheets on open."""
    text = '' if value is None else str(value)
    if text and text[0] in '=+-@\t\r':
        return "'" + text
    return text


@dataclass(frozen=True)
class AppContext:
    """Explicit runtime dependencies injected into HTTP request handlers."""

    state: Any
    clients: Any
    per_user_yaml: bool
    started_at: float
    pages: Any
    constant_delay: Callable[[], None]


class _ModuleAppContext:
    """Compatibility view reading live attributes off `server` when tests run
    bare ThreadingHTTPServer(..., server.Handler) without `app_ctx`."""

    def __init__(self, mod: Any) -> None:
        self._mod = mod

    @property
    def state(self) -> Any:
        return self._mod.STATE

    @property
    def clients(self) -> Any:
        return self._mod.CLIENTS

    @property
    def per_user_yaml(self) -> bool:
        return bool(self._mod.PER_USER_YAML)

    @property
    def started_at(self) -> float:
        return float(self._mod._STARTED_AT)

    @property
    def pages(self) -> Any:
        return self._mod.pages

    @property
    def constant_delay(self) -> Callable[[], None]:
        return self._mod.constant_delay


class BaseShareHandler(BaseHTTPRequestHandler):
    server_version = 'mango-share/1'
    protocol_version = 'HTTP/1.1'
    # Socket timeout: a client that stalls mid-request (or idles on a
    # keep-alive connection) must not pin a server thread forever.
    timeout = 30

    _TOKEN_IN_PATH = _TOKEN_IN_PATH
    _BRAND_ASSET = Path(__file__).resolve().parent.parent.parent / 'assets/brand/mango-connect-mark.png'

    @property
    def _srv(self) -> Any:
        """Dynamic lookup of the active `server` module so reload() and test
        monkeypatches (STATE, CLIENTS, PER_USER_YAML, pages, constant_delay)
        always take effect."""
        mod = sys.modules.get('server')
        return mod if mod is not None else sys.modules[type(self).__module__]

    @property
    def _ctx(self) -> Any:
        """Return attached server.app_ctx when present, else module proxy."""
        srv = getattr(self, 'server', None)
        app_ctx = getattr(srv, 'app_ctx', None)
        if app_ctx is not None:
            return app_ctx
        return _ModuleAppContext(self._srv)

    def log_request(self, code: int | str = '-', size: int | str = '-') -> None:  # noqa: N802
        # Default log_request logs the request line, which carries the full
        # token. Redact it; keep only the first 4 chars for correlation.
        raw = getattr(self, 'path', '-') or '-'
        command = getattr(self, 'command', '-')
        path = urlsplit(raw).path
        redacted = self._TOKEN_IN_PATH.sub(
            lambda mm: mm.group(1) + mm.group(2)[:4] + '…',
            path,
        )
        sys.stderr.write('%s mango-share %s %s %s\n' % (
            time.strftime('%Y-%m-%dT%H:%M:%S'), command, redacted, code))

    def log_message(self, fmt: str, *args) -> None:  # noqa: N802
        msg = fmt % args
        if msg.startswith('Request timed out'):
            return  # idle keep-alive socket hitting `timeout`: not an error
        msg = self._TOKEN_IN_PATH.sub(lambda mm: mm.group(1) + '…', msg)
        sys.stderr.write('%s mango-share %s\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), msg))

    def _send(self, code: int, body: bytes = b'', ctype: str = 'application/json',
              headers: dict | list | None = None) -> None:
        self.send_response(code)
        no_body = code in (204, 304) or 100 <= code < 200
        if not no_body:
            self.send_header('Content-Type', ctype)
        self.send_header('X-Content-Type-Options', 'nosniff')
        # Invite-only site: no page or subscription body belongs in a search
        # index (the edge-managed robots.txt allows search crawlers).
        self.send_header('X-Robots-Tag', 'noindex, nofollow, noarchive')
        items = (headers or {}).items() if isinstance(headers, dict) else (headers or [])
        for k, v in items:
            self.send_header(k, v)
        if not no_body:
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body and not no_body and self.command != 'HEAD':
            self.wfile.write(body)

    def _internal_error(self) -> None:
        """Unhandled failure: full traceback to the server log, a generic
        body to the (public) client - exception text carries internal paths
        and state that must not leave the box."""
        sys.stderr.write('mango-share ERROR %s %s\n%s' % (
            getattr(self, 'command', '-'),
            self._TOKEN_IN_PATH.sub(r'\1…', urlsplit(getattr(self, 'path', '') or '').path),
            traceback.format_exc()))
        try:
            self._send(500, b'{"error":"internal server error"}')
        except OSError:
            pass  # client already gone

    def _serve_brand_asset(self) -> None:
        loaded = _load_static_cached(self._BRAND_ASSET, compress=False)
        if not loaded:
            self._send(404, b'{"error":"not found"}')
            return
        raw, _, etag = loaded
        cache = 'public, max-age=86400, immutable'
        inm = self.headers.get('If-None-Match') or ''
        if inm and _static_etag_matches(inm, etag):
            self._send(304, b'', headers={'ETag': etag, 'Cache-Control': cache})
            return
        self._send(200, raw, ctype='image/png',
                   headers={'Cache-Control': cache, 'ETag': etag})

    def _serve_static_ui(self, filename: str) -> None:
        m = _STATIC_UI_FILE_RE.match(filename or '')
        if not m:
            self._send(404, b'{"error":"not found"}')
            return
        ctype = _STATIC_EXT_TYPES[m.group(1)]
        static_root = _STATIC_UI_DIR.resolve()
        path = (_STATIC_UI_DIR / filename).resolve()
        if path.parent != static_root:
            self._send(404, b'{"error":"not found"}')
            return
        loaded = _load_static_cached(path, compress=True)
        if not loaded:
            self._send(404, b'{"error":"not found"}')
            return
        raw, gz, etag = loaded
        is_immutable = (
            'v=' in urlsplit(self.path).query
            or bool(_STATIC_UI_HASHED_CHUNK_RE.match(filename or ''))
        )
        cache = ('public, max-age=31536000, immutable'
                 if is_immutable
                 else 'private, no-cache')
        inm = self.headers.get('If-None-Match') or ''
        if inm and _static_etag_matches(inm, etag):
            self._send(304, b'', headers={
                'ETag': etag,
                'Cache-Control': cache,
                'Vary': 'Accept-Encoding',
            })
            return
        headers = {
            'Cache-Control': cache,
            'ETag': etag,
            'Vary': 'Accept-Encoding',
        }
        if _accepts_gzip(self.headers.get('Accept-Encoding') or '') and gz and len(gz) < len(raw):
            headers['Content-Encoding'] = 'gzip'
            self._send(200, gz, ctype=ctype, headers=headers)
            return
        self._send(200, raw, ctype=ctype, headers=headers)

    def _serve_health(self) -> None:
        """Unauthenticated liveness probe for supervisor/CF checks: public
        metadata only (node count is already on the homepage), no state."""
        state = self._ctx.state
        clients_cache = self._ctx.clients
        meta = state.read_meta()
        count = state.effective_node_count()
        c_data = clients_cache.get()
        payload = {
            'ok': True,
            'service': 'mango-share',
            'node_count': count,
            'uptime_s': int(time.time() - self._ctx.started_at),
            'render_rev': const.RENDER_REV,
            'share_scope': render_public.share_scope(),
            'aligned_with_gateway': meta.get('aligned'),
            'node_pool': state.pool.counts(),
            'pool_feed': state.pool_feed_status(),
            'usage_outbox': usage_outbox.stats(state.paths['state']),
            'clients_mirror': {
                'enabled': clients_cache.enabled,
                'apps': len(c_data['apps']),
                'generated': int(c_data['generated']),
                'error': clients_cache.last_error,
            },
            'per_user_yaml': bool(self._ctx.per_user_yaml),
        }
        self._send(200, json.dumps(payload).encode(),
                   headers={'Cache-Control': 'no-store'})

    # ------------------------------------------------------------- sessions

    def _cookies(self) -> dict:
        out = {}
        for part in (self.headers.get('Cookie') or '').split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                out[k.strip()] = v.strip()
        return out

    def _secure_cookies(self) -> bool:
        return (self.headers.get('X-Forwarded-Proto') or '') == 'https'

    def _cookie_header(self, name: str, value: str, max_age: int) -> str:
        parts = [f'{name}={value}', 'Path=/', f'Max-Age={max_age}', 'SameSite=Lax', 'HttpOnly']
        if self._secure_cookies():
            parts.append('Secure')
        return '; '.join(parts)

    def _client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else ''
        if peer in ('127.0.0.1', '::1') or peer.startswith('127.'):
            cip = (self.headers.get('CF-Connecting-IP') or '').strip()
            if cip:
                return cip[:64]
        return peer

    def _current_user(self) -> dict | None:
        self._session_payload = None
        tok = self._cookies().get(users.SESSION_COOKIE, '')
        if not tok:
            return None
        try:
            secret = users.load_secret()
            payload = users.read_session(secret, tok)
        except OSError:
            return None
        if not payload:
            return None
        records = users.load_cached(users.users_file())
        rec = users.find_by_id(records, payload.get('uid'))
        if rec is None:
            return None
        if int(payload.get('e', 0) or 0) != int(rec.get('session_epoch', 0) or 0):
            return None
        if rec.get('status') == 'disabled':
            return None
        self._session_payload = payload
        return rec

    def _slide_session_cookie(self, user: dict) -> str | None:
        """Sliding expiry: when less than half the session TTL remains,
        re-issue the cookie so an actively-used session is never logged out
        mid-usage. Returns a Set-Cookie header or None."""
        payload = getattr(self, '_session_payload', None)
        if not payload or not users.session_needs_slide(payload):
            return None
        session = users.issue_session(
            users.load_secret(), user['id'],
            ttl=users.SESSION_TTL,
            epoch=int(user.get('session_epoch', 0) or 0))
        return self._cookie_header(users.SESSION_COOKIE, session, users.SESSION_TTL)

    def _csrf_pair(self) -> tuple:
        """(csrf_token, set_cookie_header_or_None). Reuse the browser's token
        so forms rendered earlier still validate on submit."""
        tok = self._cookies().get(users.CSRF_COOKIE, '')
        if tok:
            return tok, None
        tok = users.new_csrf_token()
        return tok, self._cookie_header(users.CSRF_COOKIE, tok, users.CSRF_TTL)

    def _csrf_ok(self, form: dict) -> bool:
        cookie = self._cookies().get(users.CSRF_COOKIE, '')
        field = (form.get('csrf') or [''])[0]
        return bool(cookie) and bool(field) and hmac.compare_digest(cookie, field)

    def _csrf_header_ok(self, body: dict | None = None) -> bool:
        """Validate CSRF token via X-CSRF-Token header or JSON body field."""
        cookie = self._cookies().get(users.CSRF_COOKIE, '')
        header_tok = (self.headers.get('X-CSRF-Token') or '').strip()
        body_tok = str((body or {}).get('csrf') or '').strip() if isinstance(body, dict) else ''
        candidate = header_tok or body_tok
        return bool(cookie) and bool(candidate) and hmac.compare_digest(cookie, candidate)

    def _require_admin_api(self) -> dict | None:
        """Return active admin user or send 401/403 JSON without redirecting."""
        user = self._current_user()
        if user is None:
            self._send(401, b'{"error":"unauthorized"}')
            return None
        if user.get('role') != 'admin':
            self._send(403, b'{"error":"admin only"}')
            return None
        return user

    @staticmethod
    def _field(form: dict, name: str) -> str:
        return (form.get(name) or [''])[0]

    @staticmethod
    def _num(raw: str, default: float, hi: float) -> float:
        raw = (raw or '').strip()
        if not raw:
            return default
        v = float(raw)
        if not math.isfinite(v) or abs(v) > hi:
            raise ValueError('数值超出范围')
        return v

    def _redirect(self, location: str, extra: list | None = None) -> None:
        headers = [('Location', location)] + (extra or [])
        self._send(303, b'', headers=headers)

    def _page_headers(self, *setcs: str | None) -> list:
        """Common response headers for HTML faces; emits every non-empty Set-Cookie."""
        headers = [('Cache-Control', 'no-store'), *_html_security_headers()]
        for c in setcs:
            if c:
                headers.append(('Set-Cookie', c))
        return headers

    def _send_authed_html(self, html_body: str, actor: dict,
                          csrf_set_cookie: str | None) -> None:
        """Send an authenticated HTML page with both sliding-session and CSRF cookies."""
        headers = self._page_headers(self._slide_session_cookie(actor), csrf_set_cookie)
        self._send(200, html_body.encode('utf-8'),
                   ctype='text/html; charset=utf-8', headers=headers)

    def _audit(self, actor: str, action: str, **detail) -> None:
        """Append the admin/account action to the append-only audit trail."""
        try:
            users.append_audit({'actor': actor, 'ip': self._client_ip(),
                                'action': action, **detail})
        except OSError:
            pass
