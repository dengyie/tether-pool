#!/usr/bin/env python3
"""Client software catalog + download-mirror manifest."""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple
from urllib.parse import unquote, urlsplit

import store_io

PLATFORMS: Tuple[Tuple[str, str], ...] = (
    ('windows', 'Windows'),
    ('macos', 'macOS'),
    ('android', 'Android'),
    ('ios', 'iOS / iPadOS'),
    ('linux', 'Linux'),
)

FORMAT_HINT = {
    'clash': 'Clash YAML · 用户中心「一键导入」或粘贴订阅链接',
    'singbox': 'Sing-Box JSON · 用户中心「一键导入 Sing-Box」或下载 JSON',
    'uri': 'URI 列表 · 订阅链接末尾加 ?fmt=uri（已含 ? 时用 &fmt=uri）后添加为订阅',
    'surge': 'Surge CONF · 用户中心「一键导入」',
    'qx': 'Quantumult X · 用户中心「一键导入」',
}

SAFE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,199}$')
SAFE_TAG = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$')


@dataclass(frozen=True)
class Asset:
    id: str
    platform: str
    label: str
    pattern: str


@dataclass(frozen=True)
class App:
    key: str
    name: str
    repo: str
    blurb: str
    fmt: str
    recommended: Tuple[str, ...] = ()
    assets: Tuple[Asset, ...] = ()

    @property
    def releases_url(self) -> str:
        return f'https://github.com/{self.repo}/releases/latest'

    @property
    def repo_url(self) -> str:
        return f'https://github.com/{self.repo}'


@dataclass(frozen=True)
class StoreApp:
    key: str
    name: str
    url: str
    price: str
    blurb: str
    fmt: str
    recommended: bool = False


V = r'[0-9]+(?:\.[0-9]+)*(?:-[0-9]+)?'

CATALOG: Tuple[App, ...] = (
    App('clash-verge-rev', 'Clash Verge Rev', 'clash-verge-rev/clash-verge-rev',
        '桌面端首选：Mihomo 内核，图形界面完整，支持 clash:// 一键导入与自动更新订阅。',
        'clash', recommended=('windows', 'macos', 'linux'), assets=(
            Asset('windows-x64', 'windows', 'x64 安装包', rf'^Clash\.Verge_{V}_x64-setup\.exe$'),
            Asset('windows-arm64', 'windows', 'ARM64 安装包', rf'^Clash\.Verge_{V}_arm64-setup\.exe$'),
            Asset('macos-arm64', 'macos', 'Apple 芯片 (M 系列)', rf'^Clash\.Verge_{V}_aarch64\.dmg$'),
            Asset('macos-x64', 'macos', 'Intel 芯片', rf'^Clash\.Verge_{V}_x64\.dmg$'),
            Asset('linux-amd64-deb', 'linux', 'x64 · deb', rf'^Clash\.Verge_{V}_amd64\.deb$'),
            Asset('linux-arm64-deb', 'linux', 'ARM64 · deb', rf'^Clash\.Verge_{V}_arm64\.deb$'),
            Asset('linux-x86_64-rpm', 'linux', 'x64 · rpm', rf'^Clash\.Verge-{V}\.x86_64\.rpm$'),
        )),
    App('flclash', 'FlClash', 'chen08209/FlClash',
        '全平台 Mihomo 客户端，界面简洁；Android 上的推荐选择，支持 clash:// 一键导入。',
        'clash', recommended=('android',), assets=(
            Asset('android-arm64', 'android', 'arm64-v8a（绝大多数手机）', rf'^FlClash-{V}-android-arm64-v8a\.apk$'),
            Asset('android-armv7', 'android', 'armeabi-v7a（老旧 32 位机型）', rf'^FlClash-{V}-android-armeabi-v7a\.apk$'),
            Asset('android-x86_64', 'android', 'x86_64（模拟器 / Chromebook）', rf'^FlClash-{V}-android-x86_64\.apk$'),
            Asset('windows-x64', 'windows', 'x64 安装包', rf'^FlClash-{V}-windows-amd64-setup\.exe$'),
            Asset('macos-arm64', 'macos', 'Apple 芯片 (M 系列)', rf'^FlClash-{V}-macos-arm64\.dmg$'),
            Asset('macos-x64', 'macos', 'Intel 芯片', rf'^FlClash-{V}-macos-amd64\.dmg$'),
            Asset('linux-amd64-deb', 'linux', 'x64 · deb', rf'^FlClash-{V}-linux-amd64\.deb$'),
        )),
    App('cmfa', 'Clash Meta for Android', 'MetaCubeX/ClashMetaForAndroid',
        'MetaCubeX 官方 Android 客户端，轻量稳定，支持 clash:// 一键导入。',
        'clash', assets=(
            Asset('android-arm64', 'android', 'arm64-v8a（绝大多数手机）', rf'^cmfa-{V}-meta-arm64-v8a-release\.apk$'),
            Asset('android-armv7', 'android', 'armeabi-v7a（老旧 32 位机型）', rf'^cmfa-{V}-meta-armeabi-v7a-release\.apk$'),
            Asset('android-universal', 'android', '通用包 universal（不确定架构选这个）', rf'^cmfa-{V}-meta-universal-release\.apk$'),
            Asset('android-x86_64', 'android', 'x86_64（模拟器 / Chromebook）', rf'^cmfa-{V}-meta-x86_64-release\.apk$'),
        )),
    App('sing-box', 'sing-box', 'SagerNet/sing-box',
        'sing-box 官方图形客户端（SFA / SFM / SFW / SFL），使用本站 Sing-Box JSON 订阅。',
        'singbox', assets=(
            Asset('android-arm64', 'android', 'SFA · arm64-v8a（Android 7+）', rf'^SFA-{V}-arm64-v8a\.apk$'),
            Asset('android-armv7', 'android', 'SFA · armeabi-v7a（Android 7+）', rf'^SFA-{V}-armeabi-v7a\.apk$'),
            Asset('android-universal', 'android', 'SFA · 通用包 universal（Android 7+）', rf'^SFA-{V}-universal\.apk$'),
            Asset('android-legacy-universal', 'android', 'SFA · 通用包（Android 5–6 旧系统）',
                  rf'^SFA-{V}-legacy-android-5-universal\.apk$'),
            Asset('windows-x64', 'windows', 'SFW · x64', rf'^SFW-{V}-x64\.exe$'),
            Asset('macos-arm64', 'macos', 'SFM · Apple 芯片', rf'^SFM-{V}-Apple\.pkg$'),
            Asset('macos-x64', 'macos', 'SFM · Intel 芯片', rf'^SFM-{V}-Intel\.pkg$'),
            Asset('linux-amd64-deb', 'linux', 'SFL · x64 · deb', rf'^SFL-{V}-amd64\.deb$'),
        )),
    App('v2rayn', 'v2rayN', '2dust/v2rayN',
        'Windows 老牌客户端，使用 URI 列表订阅（?fmt=uri）；中继链节点不支持。',
        'uri', assets=(
            Asset('windows-x64', 'windows', 'x64 · zip（解压即用）', r'^v2rayN-windows-64\.zip$'),
        )),
    App('v2rayng', 'v2rayNG', '2dust/v2rayNG',
        'Android 老牌客户端，使用 URI 列表订阅（?fmt=uri）；中继链节点不支持。',
        'uri', assets=(
            Asset('android-arm64', 'android', 'arm64-v8a', rf'^v2rayNG_{V}_arm64-v8a\.apk$'),
            Asset('android-armv7', 'android', 'armeabi-v7a', rf'^v2rayNG_{V}_armeabi-v7a\.apk$'),
            Asset('android-universal', 'android', '通用包 universal（不确定架构选这个）', rf'^v2rayNG_{V}_universal\.apk$'),
            Asset('android-x86_64', 'android', 'x86_64（模拟器 / Chromebook）', rf'^v2rayNG_{V}_x86_64\.apk$'),
        )),
)

STORE_APPS: Tuple[StoreApp, ...] = (
    StoreApp('shadowrocket', 'Shadowrocket', 'https://apps.apple.com/us/app/shadowrocket/id932747118',
             '付费', '小火箭：iOS 最常用，直接导入 Clash YAML。', 'clash', recommended=True),
    StoreApp('stash', 'Stash', 'https://apps.apple.com/us/app/stash-rule-based-proxy/id1596063349',
             '付费', 'Clash 规则体系原生客户端，策略组与规则完整生效。', 'clash'),
    StoreApp('surge', 'Surge', 'https://apps.apple.com/us/app/surge-6/id1442620678',
             '免费下载 · 功能订阅', '高级网络工具箱，使用本站 Surge CONF 托管配置。', 'surge'),
    StoreApp('quantumult-x', 'Quantumult X', 'https://apps.apple.com/us/app/quantumult-x/id1443988620',
             '付费', '使用本站 Quantumult X 格式（中继链与 reality 节点省略）。', 'qx'),
)

APPS_BY_KEY: Dict[str, App] = {a.key: a for a in CATALOG}


def pick_assets(app: App, release_assets: Sequence[Mapping[str, Any]]
                ) -> Tuple[Dict[str, Mapping[str, Any]], List[str]]:
    """Map catalog asset ids to GitHub release assets."""
    picked: Dict[str, Mapping[str, Any]] = {}
    problems: List[str] = []
    for spec in app.assets:
        rx = re.compile(spec.pattern)
        hits = [a for a in release_assets if rx.match(str(a.get('name') or ''))]
        if len(hits) != 1:
            problems.append(f'{app.key}/{spec.id}: {len(hits)} matches for {spec.pattern}')
            continue
        if not SAFE_NAME.match(str(hits[0].get('name'))):
            problems.append(f'{app.key}/{spec.id}: unsafe asset name')
            continue
        picked[spec.id] = hits[0]
    return picked, problems


_HEX64 = re.compile(r'^[0-9a-f]{64}$')


def _safe_asset_url(url: str, prefix: str) -> bool:
    if not url.startswith(prefix):
        return False
    if '\\' in url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    parts = urlsplit(url)
    expected = urlsplit(prefix)
    if parts.scheme != 'https' or parts.netloc != expected.netloc:
        return False
    if parts.query or parts.fragment:
        return False
    decoded_segs = unquote(parts.path).split('/')
    return '..' not in decoded_segs and not any('\\' in s for s in decoded_segs)


def sanitize_manifest(data: Any, base_url: str) -> Dict[str, Any]:
    """Keep only well-formed entries of known apps/assets."""
    out: Dict[str, Any] = {'generated': 0.0, 'apps': {}}
    if not isinstance(data, dict):
        return out
    base = base_url.rstrip('/') + '/'
    if not base.startswith('https://'):
        return out
    gen = data.get('generated')
    if isinstance(gen, (int, float)):
        out['generated'] = float(gen)
    apps = data.get('apps')
    if not isinstance(apps, dict):
        return out
    for key, entry in apps.items():
        app = APPS_BY_KEY.get(str(key))
        if app is None or not isinstance(entry, dict):
            continue
        tag = str(entry.get('tag') or '')
        if not SAFE_TAG.match(tag):
            continue
        known = {a.id for a in app.assets}
        gh_prefix = f'https://github.com/{app.repo}/releases/download/'
        assets: Dict[str, Dict[str, Any]] = {}
        for aid, a in (entry.get('assets') or {}).items():
            if aid not in known or not isinstance(a, dict):
                continue
            name = str(a.get('name') or '')
            url = str(a.get('url') or '')
            gh = str(a.get('github_url') or '')
            sha = str(a.get('sha256') or '')
            size = a.get('size')
            if not (SAFE_NAME.match(name)
                    and _safe_asset_url(url, base)
                    and _safe_asset_url(gh, gh_prefix)
                    and _HEX64.match(sha)
                    and isinstance(size, int) and size > 0):
                continue
            assets[aid] = {'name': name, 'url': url, 'github_url': gh,
                           'sha256': sha, 'size': size}
        published = str(entry.get('published') or '')[:10]
        out['apps'][app.key] = {
            'tag': tag,
            'version': tag.lstrip('vV'),
            'published': published if re.match(r'^\d{4}-\d{2}-\d{2}$', published) else '',
            'assets': assets,
        }
    return out


class ManifestCache:
    """Last good mirror manifest, refreshed off the request path."""

    MAX_BYTES = 512 * 1024

    def __init__(self, url: str, cache_path: Path, ttl: float = 600.0) -> None:
        self.url = (url or '').strip()
        self.base_url = self.url.rsplit('/', 1)[0] if self.url else ''
        self.cache_path = Path(cache_path)
        self.ttl = ttl
        self.lock = threading.Lock()
        self.data: Dict[str, Any] = {'generated': 0.0, 'apps': {}}
        self.fetched_at = 0.0
        self.last_error = ''
        if self.url:
            try:
                raw = json.loads(self.cache_path.read_text(encoding='utf-8'))
                self.data = sanitize_manifest(raw, self.base_url)
            except (OSError, ValueError):
                pass

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def get(self) -> Dict[str, Any]:
        with self.lock:
            return self.data

    def refresh(self, opener=urllib.request.urlopen) -> bool:
        if not self.url:
            return False
        try:
            req = urllib.request.Request(self.url, headers={'User-Agent': 'mango-share/1'})
            with opener(req, timeout=10) as resp:
                raw = resp.read(self.MAX_BYTES + 1)
            if len(raw) > self.MAX_BYTES:
                raise ValueError('manifest too large')
            parsed = json.loads(raw.decode('utf-8'))
            clean = sanitize_manifest(parsed, self.base_url)
            if not clean['apps']:
                raise ValueError('manifest has no usable apps')
        except Exception as e:  # noqa: BLE001 - keep serving the last good copy
            if isinstance(e, urllib.error.HTTPError):
                e.close()
            with self.lock:
                self.last_error = f'{type(e).__name__}: {e}'[:200]
            return False
        with self.lock:
            changed = clean != self.data
            self.data = clean
            self.fetched_at = time.time()
            self.last_error = ''
        if changed:
            try:
                store_io.atomic_write_text(
                    self.cache_path, json.dumps(clean, ensure_ascii=False) + '\n',
                    mode=0o640, preserve_owner=True, fsync=False, prefix='.clients-')
            except OSError:
                pass
        return True


def detect_platform(user_agent: str) -> str:
    ua = user_agent or ''
    if 'Android' in ua:
        return 'android'
    if any(t in ua for t in ('iPhone', 'iPad', 'iPod')):
        return 'ios'
    return ''


def fmt_size(n: int) -> str:
    if n >= 1 << 30:
        return f'{n / (1 << 30):.1f} GB'
    if n >= 1 << 20:
        return f'{n / (1 << 20):.0f} MB'
    return f'{max(1, n // 1024)} KB'


def platform_view(manifest: Mapping[str, Any]) -> List[Dict[str, Any]]:
    apps = manifest.get('apps') or {}
    out: List[Dict[str, Any]] = []
    for pkey, plabel in PLATFORMS:
        rows: List[Dict[str, Any]] = []
        if pkey == 'ios':
            for s in STORE_APPS:
                rows.append({'store': True, 'key': s.key, 'name': s.name, 'url': s.url,
                             'price': s.price, 'blurb': s.blurb, 'fmt': s.fmt,
                             'recommended': s.recommended})
        for app in CATALOG:
            specs = [a for a in app.assets if a.platform == pkey]
            if not specs:
                continue
            entry = apps.get(app.key) or {}
            files = []
            for spec in specs:
                m = (entry.get('assets') or {}).get(spec.id)
                files.append({'id': spec.id, 'label': spec.label, 'mirror': m})
            rows.append({'store': False, 'key': app.key, 'name': app.name,
                         'repo_url': app.repo_url, 'releases_url': app.releases_url,
                         'blurb': app.blurb, 'fmt': app.fmt,
                         'recommended': pkey in app.recommended,
                         'version': entry.get('version') or '',
                         'published': entry.get('published') or '',
                         'files': files})
        rows.sort(key=lambda r: not r['recommended'])
        out.append({'key': pkey, 'label': plabel, 'apps': rows})
    return out
