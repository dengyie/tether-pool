"""Shared SSR HTML shell, asset fingerprinting, safe JSON bootstrap, and subscription helpers."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import quote

from share_constants import public_host as _public_host_default

VISIBLE_BRAND = 'mango-connect'
_BRAND_MARK = '/brand/mango-connect-mark.png'
_STATIC_UI_DIR = Path(__file__).resolve().parent / 'static'
_ASSET_CACHE_LOCK = threading.Lock()
_ASSET_CACHE: Dict[str, Tuple[Tuple[int, int], str]] = {}

_THEME_STORAGE_KEY = 'mango-connect-theme'
_THEME_HEAD = (
    '<script>'
    'try{'
    f'var r=document.documentElement,m=localStorage.getItem("{_THEME_STORAGE_KEY}")||"auto",'
    'd=m==="dark"||(m==="auto"&&matchMedia("(prefers-color-scheme: dark)").matches),'
    'res=d?"dark":"light";'
    'r.dataset.theme=m;r.dataset.resolvedTheme=res;r.style.colorScheme=res;'
    'r.classList.toggle("dark",d);'
    'var mc=document.querySelector(\'meta[name="theme-color"]\');'
    'if(mc)mc.setAttribute("content",d?"#0a0a0c":"#f4ebdc");'
    '}catch(e){'
    'var d2=matchMedia("(prefers-color-scheme: dark)").matches,'
    'r2=document.documentElement;'
    'r2.dataset.resolvedTheme=d2?"dark":"light";'
    'r2.classList.toggle("dark",d2);'
    '}'
    '</script>'
)


def public_host() -> str:
    """Public base URL, read lazily so tests can override SHARE_PUBLIC_HOST."""
    return _public_host_default()


def _esc(v: Any) -> str:
    return html.escape(str(v if v is not None else ''), quote=True)


def static_asset_url(name: str) -> str:
    """Return fingerprinted static asset URL under /static/ui/."""
    path = _STATIC_UI_DIR / name
    try:
        st = path.stat()
        sig = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return f'/static/ui/{name}'
    with _ASSET_CACHE_LOCK:
        cached = _ASSET_CACHE.get(name)
        if cached and cached[0] == sig:
            return cached[1]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return f'/static/ui/{name}'
    url = f'/static/ui/{name}?v={digest}'
    with _ASSET_CACHE_LOCK:
        _ASSET_CACHE[name] = (sig, url)
    return url


def _safe_json(payload: Any) -> str:
    """Serialize payload as HTML-script-safe JSON."""
    return (
        json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        .replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
        .replace('\u2028', '\\u2028')
        .replace('\u2029', '\\u2029')
    )


def sanitize_user_summary(user: Dict[str, Any] | None) -> Dict[str, Any]:
    """Return a public-safe UserSummary dict without password hashes or internal fields."""
    u = user or {}
    return {
        'id': str(u.get('id') or ''),
        'username': str(u.get('username') or ''),
        'role': str(u.get('role') or 'user'),
        'status': str(u.get('status') or 'active'),
        'quotaBytes': int(u.get('quota_bytes') or 0),
        'usedBytes': int(u.get('used_bytes') or 0),
        'expireTs': int(u.get('expire_ts') or 0),
        'cycleStart': int(u.get('cycle_start') or 0),
        'resetDay': int(u.get('reset_day', 1) or 1),
        'email': str(u.get('email') or ''),
        'notes': str(u.get('notes') or ''),
    }


def usage_summary(user: Dict[str, Any], fmt_bytes_fn) -> Tuple[str, str, str, str]:
    """Return (plain_text, value_html, note_text, meter_html) for a user's quota."""
    quota = int((user or {}).get('quota_bytes') or 0)
    used = int((user or {}).get('used_bytes') or 0)
    if quota > 0:
        pct = min(100.0, used / quota * 100)
        plain = f'{fmt_bytes_fn(used)} / {fmt_bytes_fn(quota)}'
        value_html = f'{_esc(fmt_bytes_fn(used))}<small>/ {_esc(fmt_bytes_fn(quota))}</small>'
        note = f'本期剩余 {_esc(fmt_bytes_fn(max(0, quota - used)))} · 已用 {pct:.0f}%'
        cls = 'meter is-over' if pct >= 100 else ('meter is-high' if pct >= 85 else 'meter')
        meter = f'<div class="{cls}" role="presentation"><span style="width:{pct:.1f}%"></span></div>'
    else:
        plain = f'{fmt_bytes_fn(used)} / 不限量'
        value_html = f'{_esc(fmt_bytes_fn(used))}<small>不限量</small>'
        note = '本期累计用量'
        meter = ''
    return plain, value_html, note, meter


def _with_fmt(url: str, fmt: str) -> str:
    return f'{url}{"&" if "?" in url else "?"}fmt={fmt}'


def _deep_link_map(url: str) -> Dict[str, str]:
    enc = quote(url, safe='')
    surge = quote(_with_fmt(url, 'surge'), safe='')
    singbox = quote(_with_fmt(url, 'singbox'), safe='')
    qx = 'quantumult-x:///add-resource?remote-resource=' + quote(
        json.dumps({'server_remote': [f'{_with_fmt(url, "qx")}, tag={VISIBLE_BRAND}']},
                   separators=(',', ':'), ensure_ascii=False), safe='')
    rocket = base64.b64encode(url.encode('utf-8')).decode('ascii')
    return {
        'clash': f'clash://install-config?url={enc}',
        'singbox': f'sing-box://import-remote-profile?url={singbox}#{quote(VISIBLE_BRAND)}',
        'stash': f'stash://install-config?url={enc}',
        'shadowrocket': f'sub://{rocket}#{quote(VISIBLE_BRAND)}',
        'surge': f'surge:///install-config?url={surge}',
        'qx': qx,
    }


def _client_links(url: str) -> List[Tuple[str, str]]:
    """Deep links per client."""
    links = _deep_link_map(url)
    return [
        ('Clash / Mihomo', links['clash']),
        ('Sing-Box', links['singbox']),
        ('Stash', links['stash']),
        ('Shadowrocket', links['shadowrocket']),
        ('Surge', links['surge']),
        ('Quantumult X', links['qx']),
    ]


def _qr_targets(url: str) -> List[Tuple[str, str, str, str]]:
    """Scannable QR payloads: generic URL first, followed by client deep links."""
    links = _deep_link_map(url)
    return [
        ('raw', '通用订阅', url, '适合 Clash / FlClash / Mihomo / Stash 等客户端内扫码导入'),
        ('shadowrocket', 'Shadowrocket', links['shadowrocket'], '小火箭内扫码或相机直达订阅导入'),
        ('clash', 'Clash 唤起', links['clash'], '手机系统相机扫码直接唤起 Clash / Stash / Mihomo'),
        ('singbox', 'Sing-Box', links['singbox'], 'Sing-Box 客户端或相机扫码导入（JSON 格式）'),
        ('surge', 'Surge', links['surge'], 'Surge 客户端或相机扫码导入（CONF 格式）'),
        ('qx', 'Quantumult X', links['qx'], 'Quantumult X 扫码导入远程配置'),
        ('uri', 'v2rayNG', _with_fmt(url, 'uri'), 'v2rayNG / v2rayN 扫码导入（URI 列表，不含中继链节点）'),
    ]


def _page_preload_links(bootstrap_payload: Dict[str, Any]) -> str:
    """Emit modulepreload links matching the exact URLs fetched by app.js."""
    candidates = ['chunk-vendor-react.js', 'chunk-app-shared.js', 'chunk-ambient-backdrop.js']
    page = str((bootstrap_payload or {}).get('page') or '')
    if re.match(r'^[a-z0-9-]+$', page):
        if page == 'landing':
            candidates.append('chunk-clash-globe.js')
        candidates.append(f'chunk-page-{page}.js')
    tags: List[str] = []
    for name in candidates:
        if (_STATIC_UI_DIR / name).is_file():
            tags.append(f'<link rel="modulepreload" href="/static/ui/{_esc(name)}">')
    return '\n'.join(tags) + ('\n' if tags else '')


def _shell(title: str, bootstrap_payload: Dict[str, Any], *, noscript_msg: str = '') -> str:
    """Render minimal SSR document embedding JSON bootstrap for the React client bundle."""
    css_href = static_asset_url('app.css')
    js_src = static_asset_url('app.js')
    chunk_preloads = _page_preload_links(bootstrap_payload)
    ns = noscript_msg or f'请启用 JavaScript 以访问 {VISIBLE_BRAND}。'
    return (
        '<!doctype html>\n'
        '<html lang="zh-CN" data-theme="auto">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="theme-color" content="#f4ebdc">\n'
        '<meta name="color-scheme" content="light dark">\n'
        f'<link rel="icon" type="image/png" sizes="192x192" href="{_BRAND_MARK}">\n'
        f'<title>{_esc(title)}</title>\n'
        f'<link rel="stylesheet" href="{_esc(css_href)}">\n'
        f'<link rel="modulepreload" href="{_esc(js_src)}" fetchpriority="high">\n'
        f'{chunk_preloads}'
        f'{_THEME_HEAD}\n'
        '</head>\n'
        '<body>\n'
        '<div id="mc-root"></div>\n'
        f'<noscript>{_esc(ns)}</noscript>\n'
        f'<script id="mc-bootstrap" type="application/json">{_safe_json(bootstrap_payload)}</script>\n'
        f'<script type="module" src="{_esc(js_src)}"></script>\n'
        '</body>\n'
        '</html>'
    )


def _fmt_date(ts: int) -> str:
    return time.strftime('%Y-%m-%d', time.localtime(ts)) if ts else '—'


def _fmt_ts(ts: int) -> str:
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(ts)) if ts else '—'


def _next_reset(reset_day: int) -> str:
    t = time.localtime()
    if t.tm_mday < reset_day:
        ny, nm = t.tm_year, t.tm_mon
    else:
        nm = t.tm_mon + 1
        ny = t.tm_year + (1 if nm > 12 else 0)
        nm = 1 if nm > 12 else nm
    return _fmt_date(int(time.mktime((ny, nm, reset_day, 0, 0, 0, 0, 0, -1))))
