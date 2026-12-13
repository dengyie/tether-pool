"""Authentication, password hashing, HMAC sessions/exports, and login guard."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from share_constants import state_dir
import store_io

SECRET_MODE = 0o600
SESSION_TTL = 7 * 24 * 3600
SESSION_COOKIE = 'mango_session'
CSRF_COOKIE = 'mango_csrf'
CSRF_TTL = 7 * 24 * 3600
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DK = 2**15, 8, 1, 32
_SCRYPT_SLOTS = 4
_SCRYPT_GATE = threading.BoundedSemaphore(_SCRYPT_SLOTS)
MIN_PASSWORD_LEN = 8
SESSION_VERSION = 1

# One @, no whitespace, sane length caps for local part / domain.
EMAIL_RE = re.compile(r'^[^@\s]{1,64}@[^@\s]{1,251}$')

# Login brute-force guard: process-local counters.
LOCK_THRESHOLD = 5
IP_LOCK_THRESHOLD = 25
LOCK_SECONDS = 900
LOGIN_FAILS_MAX = 10_000
# key -> [lock_until, fail_count, last_fail_at]
_login_fails: Dict[str, List[int]] = {}
_ip_fails: Dict[str, List[int]] = {}
_login_lock = threading.Lock()

# Static valid scrypt record so unknown-username logins spend the same
# _SCRYPT_GATE + CPU work as real accounts (prevents 429-vs-401 enumeration).
_DUMMY_PASSWORD_REC: Dict[str, Any] = {
    'scrypt': '00' * SCRYPT_DK,
    'salt': '00' * 16,
    'n': SCRYPT_N,
    'r': SCRYPT_R,
    'p': SCRYPT_P,
}

_SECRET_CACHE = store_io.MtimeCache()


class ScryptBusy(Exception):
    """Too many password derivations are already in flight; the caller
    should shed load (429) instead of multiplying memory."""


def secret_file(env: Optional[Dict[str, str]] = None) -> Path:
    env = env or os.environ
    return state_dir(env) / 'secret.key'


# ---------------------------------------------------------------- passwords

def _derive(password: str, salt: bytes, n: int, r: int, p: int, blocking: bool) -> bytes:
    """scrypt under the concurrency gate. `blocking` (admin/CLI paths) waits
    for a slot; the pre-auth login path must pass False so floods shed load
    immediately instead of piling 33MB allocations onto the box."""
    if not _SCRYPT_GATE.acquire(blocking=blocking, timeout=10 if blocking else None):
        raise ScryptBusy()
    try:
        return hashlib.scrypt(
            password.encode('utf-8'), salt=salt,
            n=n, r=r, p=p, dklen=SCRYPT_DK, maxmem=64 << 20)
    finally:
        _SCRYPT_GATE.release()


def hash_password(password: str) -> Dict[str, Any]:
    salt = secrets.token_bytes(16)
    h = _derive(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, blocking=True)
    return {'scrypt': h.hex(), 'salt': salt.hex(),
            'n': SCRYPT_N, 'r': SCRYPT_R, 'p': SCRYPT_P}


def verify_password(rec: Dict[str, Any], password: str) -> bool:
    p = rec.get('password') or {}
    try:
        h = _derive(
            password, bytes.fromhex(str(p.get('salt', ''))),
            int(p.get('n', SCRYPT_N)), int(p.get('r', SCRYPT_R)),
            int(p.get('p', SCRYPT_P)), blocking=False)
    except (KeyError, ValueError, TypeError):
        return False
    return secrets.compare_digest(h.hex(), str(p.get('scrypt', '')))


def verify_dummy_password(password: str) -> None:
    """Spend one scrypt derivation slot for nonexistent-user logins."""
    verify_password({'password': _DUMMY_PASSWORD_REC}, password)


def validate_password(password: str) -> Optional[str]:
    if len(password) < MIN_PASSWORD_LEN:
        return f'密码至少 {MIN_PASSWORD_LEN} 位'
    return None


def validate_email(email: str) -> Optional[str]:
    """Return an error message for invalid reminder emails; '' / None are
    valid (means 'no email on file'). Shared by the web face and the CLI."""
    email = (email or '').strip()
    if not email:
        return None
    if not EMAIL_RE.match(email):
        return '邮箱格式不正确'
    return None


# ---------------------------------------------------------------- sessions

def _parse_secret(path: Path) -> bytes:
    data = path.read_bytes().strip()
    try:
        raw = bytes.fromhex(data.decode('ascii'))
    except ValueError:
        raw = b''
    if len(raw) < 32:
        raise RuntimeError(f'{path} is damaged; restore it from a state snapshot')
    return raw


def load_secret(env: Optional[Dict[str, str]] = None) -> bytes:
    """Read secret.key, generating it (0600, ownership follows the state dir)
    on first use. Only minted when ABSENT: damaged files raise instead of
    silently rotating (which would log everyone out and break export links)."""
    path = secret_file(env)
    cached = _SECRET_CACHE.get_or_load(path, _parse_secret, default=None, lock_on_miss=False)
    if cached is not None:
        return cached
    with store_io.file_lock(path):
        try:
            raw = _parse_secret(path)
            _SECRET_CACHE.set(path, raw)
            return raw
        except FileNotFoundError:
            pass
        raw = secrets.token_bytes(48)
        store_io.atomic_write_bytes(
            path,
            raw.hex().encode('ascii'),
            mode=SECRET_MODE,
            preserve_owner=True,
            owner_from_parent=True,
            fsync=True,
            prefix='secret-',
        )
        _SECRET_CACHE.set(path, raw)
        return raw


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def issue_session(secret: bytes, uid: str, ttl: int = SESSION_TTL,
                  now: Optional[int] = None, epoch: int = 0) -> str:
    now = int(now or time.time())
    payload = {'uid': uid, 'exp': now + int(ttl), 'v': SESSION_VERSION,
               'e': int(epoch)}
    body = _b64e(json.dumps(payload, separators=(',', ':')).encode('utf-8'))
    sig = hmac.new(secret, body.encode('ascii'), hashlib.sha256).hexdigest()
    return f'{body}.{sig}'


def read_session(secret: bytes, value: str, now: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not value or '.' not in value:
        return None
    body, sig = value.rsplit('.', 1)
    if not body.isascii() or not sig.isascii():
        return None
    expect = hmac.new(secret, body.encode('ascii'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        payload = json.loads(_b64d(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get('v') != SESSION_VERSION:
        return None
    exp = payload.get('exp')
    uid = payload.get('uid')
    if not isinstance(exp, int) or not isinstance(uid, str):
        return None
    if int(now or time.time()) >= exp:
        return None
    return payload


def session_needs_slide(payload: Dict[str, Any], now: Optional[int] = None) -> bool:
    """Re-issue when less than half the session TTL remains."""
    remaining = int(payload.get('exp', 0) or 0) - int(now or time.time())
    return 0 < remaining <= SESSION_TTL // 2


def new_csrf_token() -> str:
    return secrets.token_hex(16)


def sign_export(secret: bytes, uid: str, exp: int, generation: str = '') -> str:
    """HMAC signature for a long-lived export deep link binding (uid, exp, token_id)."""
    msg = f'export:{uid}:{exp}:{generation}'.encode('utf-8')
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def export_link_ok(secret: bytes, uid: str, exp: int, sig: str,
                   now: Optional[int] = None, generation: str = '',
                   current_generation: Optional[str] = None) -> bool:
    if int(exp or 0) < int(now or time.time()):
        return False
    if current_generation is not None and generation != str(current_generation):
        return False
    expect = sign_export(secret, uid, int(exp), str(generation))
    return secrets.compare_digest(expect, str(sig or ''))


# ---------------------------------------------------------------- login guard

def _fail_key(ip: str, username: str) -> str:
    return f'{ip}|{(username or "").strip().lower()}'


def _bump_guard_locked(table: Dict[str, List[int]], key: str,
                       threshold: int, now: int, cap: int) -> None:
    if len(table) >= cap and key not in table:
        _make_room_locked(table, now, cap)
    lock_until, count = table.get(key, (0, 0, 0))[:2]
    if lock_until and lock_until <= now:
        count = 0
    count += 1
    lock_until = now + LOCK_SECONDS if count >= threshold else 0
    if lock_until:
        count = 0
    table[key] = [lock_until, count, now]


def login_lockout_remaining(ip: str, username: str, now: Optional[int] = None) -> int:
    """Seconds the (ip, username) pair or IP bucket is still locked out; 0 when free."""
    now = int(now or time.time())
    key = _fail_key(ip, username)
    ip_key = str(ip or '')
    best = 0
    with _login_lock:
        for table, k in ((_login_fails, key), (_ip_fails, ip_key)):
            entry = table.get(k)
            if not entry:
                continue
            lock_until = entry[0]
            if lock_until > now:
                best = max(best, lock_until - now)
            elif lock_until:
                table.pop(k, None)
    return best


def record_login_fail(ip: str, username: str, now: Optional[int] = None,
                      *, max_entries: Optional[int] = None) -> None:
    now = int(now or time.time())
    cap = LOGIN_FAILS_MAX if max_entries is None else max_entries
    with _login_lock:
        _bump_guard_locked(_login_fails, _fail_key(ip, username), LOCK_THRESHOLD, now, cap)
        _bump_guard_locked(_ip_fails, str(ip or ''), IP_LOCK_THRESHOLD, now, cap)


def _make_room_locked(table: Dict[str, List[int]], now: int, cap: int) -> None:
    """Free one slot in a guard table (caller holds _login_lock)."""
    stale = [k for k, v in table.items()
             if v[0] <= now and (v[2] if len(v) > 2 else 0) <= now - LOCK_SECONDS]
    for k in stale:
        del table[k]
    if len(table) < cap:
        return
    unlocked = [(v[2] if len(v) > 2 else 0, k)
                for k, v in table.items() if v[0] <= now]
    if unlocked:
        del table[min(unlocked)[1]]
        return
    if table:
        # All slots locked: evict earliest-expiring entry rather than disabling tracking.
        del table[min((v[0], k) for k, v in table.items())[1]]


def clear_login_fails(ip: str, username: str) -> None:
    with _login_lock:
        _login_fails.pop(_fail_key(ip, username), None)


def reset_login_guard() -> None:
    """Forget all in-process lockout counters (ops/test hook)."""
    with _login_lock:
        _login_fails.clear()
        _ip_fails.clear()
