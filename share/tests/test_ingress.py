#!/usr/bin/env python3
"""Tests for backbone ingress (src/ingress.py), render injection, and the
entry_config CLI generator (scripts/backbone/entry_config.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src'))
import ingress  # noqa: E402
import render_public as rp  # noqa: E402
from users import _node_uuid  # noqa: E402


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace('+00:00', 'Z')


def _write_cache(path: Path, entries, fetched_epoch: float) -> None:
    payload = {
        'fetched_at': _iso(fetched_epoch),
        'entries': entries,
        'digest': ingress.manifest_digest(entries),
    }
    path.write_text(json.dumps(payload), encoding='utf-8')


class _FakeResponse:
    def __init__(self, payload, headers=None):
        self._payload = payload
        self.headers = headers or {}

    def read(self):
        if isinstance(self._payload, bytes):
            return self._payload
        return json.dumps(self._payload).encode('utf-8')


def _make_urlopen(payload, calls, response_headers=None):
    def _open(url, headers=None, timeout=None):
        calls.append({'url': url, 'headers': headers, 'timeout': timeout})
        if isinstance(payload, Exception):
            raise payload
        return _FakeResponse(payload, headers=response_headers)

    return _open


VLESS = {
    'entry_id': 'us-east-1', 'region': 'us', 'protocol': 'vless_reality',
    'server': 'a.example.com', 'port': 443, 'sni': 'a.example.com',
    'public_key': 'A' * 43, 'short_id': '01ab',
}
HY2 = {
    'entry_id': 'eu-hy-1', 'region': '', 'protocol': 'hysteria2',
    'server': 'b.example.com', 'port': 8443, 'sni': 'b.example.com',
    'short_id': '',
}


def _cfg(tmpdir, **kw):
    defaults = dict(
        share_backbone_ingress=True,
        share_backbone_api_base='http://api.test:9100',
        share_backbone_token='tok',
        share_backbone_pilot_users=[],
        share_backbone_state_dir=Path(tmpdir),
        share_backbone_ttl=300,
        share_backbone_timeout=5.0,
    )
    defaults.update(kw)
    return ingress.BackboneConfig(**defaults)


class FetchManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _path(self):
        return self.dir / 'backbone-ingress.json'

    def test_normal_parse_and_cache_write(self):
        cfg = _cfg(self.dir)
        calls = []
        entries, status, reason = ingress.fetch_manifest(
            cfg, now=1000.0, urlopen=_make_urlopen([VLESS, HY2], calls))
        self.assertEqual(status, 'fresh')
        self.assertEqual(len(entries), 2)
        self.assertTrue(self._path().exists())
        cached = json.loads(self._path().read_text())
        self.assertEqual(len(cached['entries']), 2)
        self.assertEqual(cached['digest'], ingress.manifest_digest(entries))
        self.assertEqual(len(calls), 1)
        self.assertIn('Bearer tok', calls[0]['headers']['Authorization'])
        self.assertEqual(calls[0]['timeout'], 5.0)
        self.assertIn('/v1/backbone/entries', calls[0]['url'])

    def test_contract_version_header_is_recorded_without_changing_payload(self):
        cfg = _cfg(self.dir)
        entries, status, _ = ingress.fetch_manifest(
            cfg, now=1000.0,
            urlopen=_make_urlopen([VLESS], [], response_headers={'X-Contract-Version': 'ingress-manifest.v1'}),
        )
        self.assertEqual(status, 'fresh')
        self.assertEqual(entries, [VLESS])
        self.assertEqual(cfg.last_contract_version, 'ingress-manifest.v1')

    def test_shared_region_aliases_are_used_for_entry_id_fallback(self):
        self.assertEqual(ingress.canonical_region('USA'), 'us')
        self.assertEqual(ingress.canonical_region('Hong_Kong'), 'hk')
        proxies = ingress.build_proxies([dict(HY2, region='', entry_id='Hong_Kong')], {'id': 'u-1'})
        self.assertIn('[入口] hk-Hong_Kong', proxies)

    def test_deployed_src_layout_imports_shared_region_module(self):
        """The guarded release layout must resolve the bundled shared package."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            staged_src = root / 'src'
            shutil.copytree(ROOT / 'src', staged_src)
            shutil.copytree(ROOT.parent / 'shared' / 'mango_shared',
                            staged_src / 'mango_shared')
            env = os.environ.copy()
            env['PYTHONPATH'] = str(staged_src)
            script = (
                'import ingress, mango_shared.region; '
                "assert ingress.canonical_region.__module__ == 'mango_shared.region'; "
                "assert ingress.canonical_region('Hong_Kong') == 'hk'"
            )
            proc = subprocess.run(
                [sys.executable, '-c', script], cwd=td, env=env,
                capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_missing_shared_region_logs_explicit_fallback(self):
        """Legacy layouts may fall back, but the missing package is visible."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            staged_src = root / 'src'
            shutil.copytree(ROOT / 'src', staged_src)
            env = os.environ.copy()
            env['PYTHONPATH'] = str(staged_src)
            script = (
                'import logging; logging.basicConfig(level=logging.WARNING); '
                "import ingress; assert ingress.canonical_region('Hong_Kong') == 'hong_kong'"
            )
            proc = subprocess.run(
                [sys.executable, '-c', script], cwd=td, env=env,
                capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn('shared region library unavailable', proc.stderr)

    def test_invalid_entries_dropped(self):
        bad = [
            dict(VLESS, entry_id='BAD-UPPER'),
            dict(VLESS, protocol='vmess'),
            dict(VLESS, port=True),
            dict(VLESS, server='scheme://evil'),
            dict(VLESS, server='1.2.3.4:443'),
            dict(VLESS, public_key='short'),
            dict(VLESS, short_id='abc'),  # odd length
            dict(VLESS, sni=''),
        ]
        cfg = _cfg(self.dir)
        entries, status, _ = ingress.fetch_manifest(
            cfg, now=1000.0, urlopen=_make_urlopen(bad + [VLESS, HY2], []))
        self.assertEqual(status, 'fresh')
        self.assertEqual(sorted(e['entry_id'] for e in entries),
                         ['eu-hy-1', 'us-east-1'])

    def test_invalid_cache_then_network_error_unavailable(self):
        self._path().write_text('not json', encoding='utf-8')
        cfg = _cfg(self.dir)
        entries, status, reason = ingress.fetch_manifest(
            cfg, now=1000.0, urlopen=_make_urlopen(OSError('boom'), []))
        self.assertEqual(status, 'unavailable')
        self.assertEqual(entries, [])

    def test_within_ttl_uses_cache_without_network(self):
        cfg = _cfg(self.dir, share_backbone_ttl=300)
        now = 1000.0
        _write_cache(self._path(), [VLESS], now - 10.0)
        calls = []

        def _raise(url, headers=None, timeout=None):
            calls.append(url)
            raise AssertionError('network must not be hit within TTL')

        entries, status, _ = ingress.fetch_manifest(cfg, now=now, urlopen=_raise)
        self.assertEqual(status, 'fresh')
        self.assertEqual(entries, [VLESS])
        self.assertEqual(calls, [])

    def test_close_to_ttl_minus_epsilon_still_fresh(self):
        cfg = _cfg(self.dir, share_backbone_ttl=300)
        now = 1000.0
        _write_cache(self._path(), [VLESS], now - 299.0)
        entries, status, _ = ingress.fetch_manifest(
            cfg, now=now, urlopen=_make_urlopen(OSError('nope'), []))
        self.assertEqual(status, 'fresh')
        self.assertEqual(entries, [VLESS])

    def test_stale_fallback_within_2ttl(self):
        cfg = _cfg(self.dir, share_backbone_ttl=300)
        now = 1000.0
        _write_cache(self._path(), [HY2], now - 350.0)  # over TTL, under 2*TTL
        entries, status, reason = ingress.fetch_manifest(
            cfg, now=now, urlopen=_make_urlopen(OSError('boom'), []))
        self.assertEqual(status, 'stale')
        self.assertEqual(entries, [HY2])
        self.assertIn('stale', reason)

    def test_beyond_2ttl_refresh_fail_unavailable(self):
        cfg = _cfg(self.dir, share_backbone_ttl=300)
        now = 1000.0
        _write_cache(self._path(), [HY2], now - 650.0)  # beyond 2*TTL
        entries, status, _ = ingress.fetch_manifest(
            cfg, now=now, urlopen=_make_urlopen(OSError('boom'), []))
        self.assertEqual(status, 'unavailable')
        self.assertEqual(entries, [])

    def test_timeout_exception_unavailable(self):
        cfg = _cfg(self.dir)
        entries, status, reason = ingress.fetch_manifest(
            cfg, now=1000.0, urlopen=_make_urlopen(TimeoutError('slow'), []))
        self.assertEqual(status, 'unavailable')
        self.assertEqual(entries, [])
        self.assertIn('TimeoutError', reason)

    def test_disabled_feature_is_zero_injection(self):
        cfg = _cfg(self.dir, share_backbone_ingress=False)
        entries, status, _ = ingress.fetch_manifest(
            cfg, now=1000.0, urlopen=_make_urlopen([VLESS], []))
        self.assertEqual(entries, [])
        self.assertEqual(status, 'unavailable')

    def test_digest_deterministic_and_key_order_insensitive(self):
        a = ingress.manifest_digest([VLESS, HY2])
        b = ingress.manifest_digest([dict(VLESS), dict(HY2)])
        reordered = {k: VLESS[k] for k in reversed(list(VLESS))}
        c = ingress.manifest_digest([reordered, HY2])
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertNotEqual(a, ingress.manifest_digest([HY2]))


class PilotTests(unittest.TestCase):
    def test_case_insensitive_and_empty(self):
        cfg = ingress.load_config({'SHARE_BACKBONE_PILOT_USERS': 'Alice,bob'})
        self.assertTrue(ingress.is_pilot({'username': 'ALICE'}, cfg))
        self.assertTrue(ingress.is_pilot({'username': 'Bob'}, cfg))
        self.assertFalse(ingress.is_pilot({'username': 'carol'}, cfg))
        empty = ingress.load_config({})
        self.assertFalse(ingress.is_pilot({'username': 'alice'}, empty))

    def test_enable_requires_exact_one(self):
        self.assertTrue(ingress.load_config(
            {'SHARE_BACKBONE_INGRESS': '1'}).share_backbone_ingress)
        self.assertFalse(ingress.load_config(
            {'SHARE_BACKBONE_INGRESS': 'true'}).share_backbone_ingress)
        self.assertFalse(ingress.load_config(
            {'SHARE_BACKBONE_INGRESS': '0'}).share_backbone_ingress)

    def test_malformed_numbers_never_raise(self):
        """A typo in TTL/TIMEOUT must not 500 every /sub (the pilot gate runs
        on the hot path even when the feature is off)."""
        for bad in ('abc', '', '  ', '10s', 'NaN'):
            cfg = ingress.load_config({
                'SHARE_BACKBONE_TTL': bad,
                'SHARE_BACKBONE_TIMEOUT': bad,
            })
            self.assertEqual(cfg.share_backbone_ttl, 300)
            self.assertEqual(cfg.share_backbone_timeout, 5.0)
        # out-of-range values are clamped, not trusted
        clamp = ingress.load_config({'SHARE_BACKBONE_TTL': '1',
                                     'SHARE_BACKBONE_TIMEOUT': '999'})
        self.assertEqual(clamp.share_backbone_ttl, 30)
        self.assertEqual(clamp.share_backbone_timeout, 30.0)


class BuildProxiesTests(unittest.TestCase):
    def test_vless_and_hy2_shapes(self):
        proxies = ingress.build_proxies([VLESS, HY2], {'id': 'u-1'})
        self.assertEqual(set(proxies), {'[入口] us-us-east-1', '[入口] eu-hy-1-eu-hy-1'})
        vless = proxies['[入口] us-us-east-1']
        self.assertEqual(vless['type'], 'vless')
        self.assertEqual(vless['uuid'], _node_uuid('u-1', 'us-east-1'))
        self.assertTrue(vless['tls'])
        self.assertEqual(vless['servername'], 'a.example.com')
        self.assertEqual(vless['reality-opts']['public-key'], 'A' * 43)
        self.assertEqual(vless['reality-opts']['short-id'], '01ab')
        self.assertEqual(vless['client-fingerprint'], 'chrome')
        self.assertNotIn('reality', vless)  # sing-box spelling would be dropped by mihomo
        self.assertNotIn('flow', vless)  # left to server negotiation
        self.assertEqual(vless['network'], 'tcp')
        self.assertTrue(vless['udp'])
        hy2 = proxies['[入口] eu-hy-1-eu-hy-1']
        self.assertEqual(hy2['type'], 'hysteria2')
        self.assertEqual(hy2['password'], _node_uuid('u-1', 'eu-hy-1'))
        self.assertEqual(hy2['sni'], 'b.example.com')
        self.assertFalse(hy2['skip-cert-verify'])

    def test_empty_short_id_omitted(self):
        entry = dict(VLESS, short_id='')
        proxies = ingress.build_proxies([entry], {'id': 'u-1'})
        reality = next(iter(proxies.values()))['reality-opts']
        self.assertNotIn('short-id', reality)

    def test_uuid_fn_injection(self):
        calls = []

        def fake(uid, node):
            calls.append((uid, node))
            return 'fixed-uuid'

        proxies = ingress.build_proxies([VLESS], {'id': 'u-1'}, uuid_fn=fake)
        self.assertEqual(next(iter(proxies.values()))['uuid'], 'fixed-uuid')
        self.assertEqual(calls, [('u-1', 'us-east-1')])


class BuildGroupTests(unittest.TestCase):
    def test_empty_none(self):
        self.assertIsNone(ingress.build_group([]))

    def test_non_empty_url_test(self):
        g = ingress.build_group(['a', 'b'])
        self.assertEqual(g['name'], 'mango-ingress')
        self.assertEqual(g['type'], 'url-test')
        self.assertEqual(g['proxies'], ['a', 'b'])
        self.assertEqual(g['url'], 'https://www.gstatic.com/generate_204')
        self.assertEqual(g['interval'], 300)
        self.assertEqual(g['tolerance'], 50)


class RenderInjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / 'mango-clash.yaml'
        self.wl = self.root / 'share-nodes.json'
        self.ex = self.root / 'exclude.json'
        self.out = self.root / 'out' / 'user.yaml'
        self.wl.write_text(json.dumps(['demo-node-a']), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        import yaml
        self.src.write_text(yaml.safe_dump({
            'proxies': [
                {'name': 'demo-node-a', 'type': 'vless', 'server': '1.2.3.4',
                 'port': 443, 'uuid': 'SECRET-A'},
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['demo-node-a']},
            ],
            'rules': ['MATCH,PROXY'],
        }, allow_unicode=True), encoding='utf-8')

    def tearDown(self):
        os.environ.pop('SHARE_SCOPE', None)
        self.tmp.cleanup()

    def _render(self, entries, scope):
        os.environ['SHARE_SCOPE'] = scope
        return rp.render_user(
            self.src, self.wl, self.ex, self.out, None,
            user={'id': 'u-1', 'username': 'alice', 'role': 'user',
                  'credentials': {}},
            cred_map=[], other_secrets=[], ingress_entries=entries)

    def _load(self):
        import yaml
        return yaml.safe_load(self.out.read_text(encoding='utf-8'))

    def test_none_and_empty_are_byte_identical_baseline(self):
        self._render(None, 'whitelist')
        baseline = self.out.read_bytes()
        self.assertNotIn('mango-ingress', baseline.decode())
        self.assertNotIn('[入口]', baseline.decode())
        self._render([], 'whitelist')
        self.assertEqual(self.out.read_bytes(), baseline)

    def test_whitelist_scope_injects(self):
        self._render([VLESS, HY2], 'whitelist')
        doc = self._load()
        names = [p['name'] for p in doc['proxies']]
        self.assertIn('[入口] us-us-east-1', names)
        self.assertIn('[入口] eu-hy-1-eu-hy-1', names)
        groups = {g['name']: g for g in doc['proxy-groups']}
        self.assertIn('mango-ingress', groups)
        self.assertEqual(groups['mango-ingress']['proxies'],
                         ['[入口] us-us-east-1', '[入口] eu-hy-1-eu-hy-1'])
        self.assertIn('mango-ingress', groups['PROXY']['proxies'])
        # AUTO (the rebuilt url-test) also carries the injected node names.
        self.assertIn('[入口] us-us-east-1', groups['AUTO']['proxies'])

    def test_full_scope_injects(self):
        self._render([VLESS, HY2], 'full')
        doc = self._load()
        names = [p['name'] for p in doc['proxies']]
        self.assertIn('[入口] us-us-east-1', names)
        groups = {g['name']: g for g in doc['proxy-groups']}
        self.assertIn('mango-ingress', groups)
        self.assertIn('mango-ingress', groups['PROXY']['proxies'])
        # server-direct rule added for the ingress node servers.
        self.assertTrue(any('a.example.com' in str(r) for r in doc['rules']))

    def test_idempotent_group_no_duplicate(self):
        import yaml
        d = yaml.safe_load(self.src.read_text(encoding='utf-8'))
        d['proxy-groups'].append({'name': 'mango-ingress', 'type': 'select',
                                  'proxies': ['demo-node-a']})
        self.src.write_text(yaml.safe_dump(d, allow_unicode=True), encoding='utf-8')
        self._render([VLESS], 'full')
        doc = self._load()
        matches = [g for g in doc['proxy-groups'] if g.get('name') == 'mango-ingress']
        self.assertEqual(len(matches), 1)
        # source group name is not duplicated in PROXY either.
        proxy = next(g for g in doc['proxy-groups'] if g.get('name') == 'PROXY')
        self.assertEqual(proxy['proxies'].count('mango-ingress'), 1)


def _load_entry_config():
    path = ROOT / 'scripts' / 'backbone' / 'entry_config.py'
    spec = importlib.util.spec_from_file_location('entry_config_under_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EntryConfigTests(unittest.TestCase):
    def setUp(self):
        self.ec = _load_entry_config()
        self.users = [
            {'id': 'id-1', 'username': 'alice', 'status': 'active'},
            {'id': 'id-2', 'username': 'bob', 'status': 'disabled'},
            {'id': 'id-3', 'username': 'carol', 'status': 'active'},
        ]

    def _args(self, **kw):
        base = dict(
            entry_id='us-east-1', protocol='vless_reality', server='a.example.com',
            port=443, sni='a.example.com', reality_public_key='A' * 43,
            reality_private_key='PRIVKEY-ABCDEF', reality_short_id='01ab',
            only_users='', listen_addr='0.0.0.0:443',
        )
        base.update(kw)
        return SimpleNamespace(**base)

    def test_vless_active_users_and_uuid(self):
        cfg = self.ec.generate(self.users, self._args())
        inbound = cfg['inbounds'][0]
        self.assertEqual(inbound['type'], 'vless')
        self.assertEqual(inbound['listen'], '0.0.0.0')
        self.assertEqual(inbound['listen_port'], 443)
        users = {u['name']: u['uuid'] for u in inbound['users']}
        self.assertEqual(set(users), {'alice', 'carol'})
        self.assertEqual(users['alice'], _node_uuid('id-1', 'us-east-1'))
        self.assertEqual(users['carol'], _node_uuid('id-3', 'us-east-1'))
        self.assertTrue(inbound['tls']['reality']['enabled'])
        self.assertEqual(inbound['tls']['reality']['handshake']['server'],
                         'a.example.com')
        self.assertEqual(cfg['experimental']['v2ray_api'], {
            'listen': '127.0.0.1:10085',
            'stats': {
                'enabled': True,
                'inbounds': ['ingress-us-east-1'],
                'users': ['alice', 'carol'],
            },
        })

    def test_only_users_filter(self):
        cfg = self.ec.generate(self.users, self._args(only_users='carol'))
        users = [u['name'] for u in cfg['inbounds'][0]['users']]
        self.assertEqual(users, ['carol'])

    def test_hysteria2_password_equals_uuid(self):
        cfg = self.ec.generate(
            self.users, self._args(protocol='hysteria2', reality_private_key=''))
        inbound = cfg['inbounds'][0]
        self.assertEqual(inbound['type'], 'hysteria2')
        self.assertEqual(inbound['tls']['server_name'], 'a.example.com')
        users = {u['name']: u['password'] for u in inbound['users']}
        self.assertEqual(users['alice'], _node_uuid('id-1', 'us-east-1'))

    def test_vless_requires_private_key(self):
        with self.assertRaises(ValueError):
            self.ec.generate(self.users, self._args(reality_private_key=''))

    def test_listen_addr_parse(self):
        self.assertEqual(self.ec.parse_listen_addr(':8443'), ('0.0.0.0', 8443))
        self.assertEqual(self.ec.parse_listen_addr('127.0.0.1:443'),
                         ('127.0.0.1', 443))


if __name__ == '__main__':
    unittest.main()
