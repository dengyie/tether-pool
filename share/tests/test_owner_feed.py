#!/usr/bin/env python3
"""Tests for owner-only remote feed (src/owner_feed.py), fail-closed isolation,
direct-mode DNS/rules wiring, and end-to-end AccountHarness delivery."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import URLError

import yaml

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(ROOT / 'src'))

import owner_feed  # noqa: E402
import render_public as rp  # noqa: E402
import share_state as ss  # noqa: E402
from test_share import AccountHarness  # noqa: E402


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self, n: int = -1):
        data = self._payload.encode('utf-8') if isinstance(self._payload, str) else self._payload
        return data if n is None or n < 0 else data[:n]

    def close(self):
        return None


def _make_urlopen(mapping, calls):
    def _open(url, headers=None, timeout=None):
        calls.append({'url': url, 'headers': headers, 'timeout': timeout})
        val = mapping.get(url)
        if isinstance(val, Exception):
            raise val
        return _FakeResponse(val)

    return _open


SINGLE_PROXY_YAML = yaml.safe_dump({
    'mixed-port': 7890,
    'proxies': [{
        'name': 'Remote-Res-01',
        'type': 'http',
        'server': 'edge1.res.example.net',
        'port': 7131,
        'tls': True,
        'skip-cert-verify': False,
        'username': 'u-res',
        'password': 'p-res-secret',
        'udp': False,
        'dialer-proxy': 'evil-chain',
    }],
    'proxy-groups': [{'name': 'UR-Residential', 'type': 'select', 'proxies': ['Remote-Res-01']}],
    'rules': ['MATCH,UR-Residential'],
}, allow_unicode=True)

MULTI_PROXY_YAML = yaml.safe_dump({
    'proxies': [
        {
            'name': 'Res-Alpha',
            'type': 'http',
            'server': 'edge1.res.example.net',
            'port': 7131,
            'tls': True,
            'skip-cert-verify': False,
        },
        {
            'name': 'Res-Beta',
            'type': 'http',
            'server': 'edge2.res.example.net',
            'port': 7132,
            'tls': True,
            'skip-cert-verify': False,
        },
    ],
}, allow_unicode=True)


class OwnerFeedConfigAndParseTests(unittest.TestCase):
    def test_load_config_defaults_and_prefix_normalization(self):
        empty = owner_feed.load_config({})
        self.assertEqual(empty.urls, [])
        self.assertEqual(empty.exposed_name, '[owner] UR-Residential')
        self.assertEqual(empty.ttl, 1800)
        self.assertEqual(empty.stale_max, 86400)
        self.assertFalse(empty.direct)

        cfg = owner_feed.load_config({
            'SHARE_OWNER_FEED_URLS': 'https://feed.example.test/a.yaml,\n  ftp://skip.example.test/b, http://feed2.example.test/c.yaml ',
            'SHARE_OWNER_FEED_NAME': '🏠UR-家宽',
            'SHARE_OWNER_FEED_TTL': '12',
            'SHARE_OWNER_FEED_STALE_MAX': '9999999',
            'SHARE_OWNER_FEED_TIMEOUT': '0.1',
            'SHARE_OWNER_FEED_DIRECT': '1',
        })
        self.assertEqual(cfg.urls, [
            'https://feed.example.test/a.yaml',
            'http://feed2.example.test/c.yaml',
        ])
        self.assertEqual(cfg.exposed_name, '[owner] 🏠UR-家宽')
        self.assertEqual(cfg.ttl, 60)
        self.assertEqual(cfg.stale_max, 7 * 86400)
        self.assertEqual(cfg.timeout, 1.0)
        self.assertTrue(cfg.direct)
        self.assertNotIn('urls', cfg.fingerprint())
        self.assertNotIn('feed.example.test', json.dumps(cfg.fingerprint()))

        prefixed = owner_feed.load_config({'SHARE_OWNER_FEED_NAME': '[owner]tight'})
        self.assertEqual(prefixed.exposed_name, '[owner] tight')

    def test_parent_domain_handles_multi_label_suffixes(self):
        self.assertEqual(owner_feed.parent_domain('a.b.co.uk'), 'b.co.uk')
        self.assertEqual(owner_feed.parent_domain('x.y.com.cn'), 'y.com.cn')
        self.assertEqual(owner_feed.parent_domain('sub.example.net'), 'example.net')
        self.assertIsNone(owner_feed.parent_domain('1.2.3.4'))

    def test_multi_node_build_overlay_skips_if_target_exists(self):
        feed = owner_feed.parse_feed_yaml(MULTI_PROXY_YAML)
        cfg = owner_feed.load_config({'SHARE_OWNER_FEED_NAME': '[owner] 🏠UR-家宽'})
        proxies, grp, target = owner_feed.build_overlay(
            feed, cfg, existing_names={'[owner] 🏠UR-家宽'},
        )
        self.assertEqual(proxies, [])
        self.assertIsNone(grp)
        self.assertEqual(target, '[owner] 🏠UR-家宽')

    def test_malformed_numbers_fall_back_safely(self):
        for bad in ('abc', '', 'NaN', 'inf', '-inf'):
            cfg = owner_feed.load_config({
                'SHARE_OWNER_FEED_TTL': bad,
                'SHARE_OWNER_FEED_STALE_MAX': bad,
                'SHARE_OWNER_FEED_TIMEOUT': bad,
            })
            self.assertEqual(cfg.ttl, 1800)
            self.assertEqual(cfg.stale_max, 86400)
            self.assertEqual(cfg.timeout, 6.0)

    def test_parse_sanitizes_preserves_tls_and_rejects_bad_targets(self):
        bad_payload = yaml.safe_dump({
            'proxies': [
                {'name': 'ok', 'type': 'HTTP', 'server': 'edge1.res.example.net', 'port': '7131',
                 'tls': True, 'skip-cert-verify': False, 'dialer-proxy': 'evil', 'sni': 'edge1.res.example.net'},
                {'name': 'dup', 'type': 'http', 'server': 'edge1.res.example.net', 'port': 7131},
                {'name': 'priv', 'type': 'http', 'server': '10.144.144.1', 'port': 8080},
                {'name': 'imds', 'type': 'http', 'server': '169.254.169.254', 'port': 80},
                {'name': 'lo', 'type': 'http', 'server': '127.0.0.1', 'port': 8080},
                {'name': 'lo6', 'type': 'http', 'server': '::1', 'port': 8080},
                {'name': 'lh', 'type': 'http', 'server': 'localhost', 'port': 8080},
                {'name': 'local', 'type': 'http', 'server': 'box.local', 'port': 8080},
                {'name': 'unspec', 'type': 'http', 'server': '0.0.0.0', 'port': 8080},
                {'name': 'badport', 'type': 'http', 'server': '8.8.8.8', 'port': True},
                {'name': 'badtype', 'type': 'wireguard', 'server': '8.8.8.8', 'port': 51820},
                {'name': 'badhost', 'type': 'http', 'server': '1.2.3.4:8080', 'port': 8080},
            ],
        })
        parsed = owner_feed.parse_feed_yaml(bad_payload)
        self.assertEqual(len(parsed), 1)
        p = parsed[0]
        self.assertEqual(p['type'], 'http')
        self.assertEqual(p['port'], 7131)
        self.assertTrue(p['tls'])
        self.assertIs(p['skip-cert-verify'], False)
        self.assertNotIn('dialer-proxy', p)

        with self.assertRaises(ValueError):
            owner_feed.parse_feed_yaml('x' * (owner_feed._MAX_FEED_BYTES + 1))

        with self.assertRaises(ValueError):
            owner_feed.parse_feed_yaml('- just-a-list')


class FetchFeedCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _cfg(self, urls=None, **kw):
        return owner_feed.OwnerFeedConfig(
            urls=urls if urls is not None else ['https://feed.example.test/secret-token-xyz/sub.yaml'],
            exposed_name='[owner] 🏠UR-家宽',
            state_dir=self.dir / 'owner-feed',
            ttl=1800,
            stale_max=86400,
            timeout=6.0,
            direct=False,
            **kw,
        ) if not kw else owner_feed.OwnerFeedConfig(**{
            'urls': urls if urls is not None else ['https://feed.example.test/secret-token-xyz/sub.yaml'],
            'exposed_name': '[owner] 🏠UR-家宽',
            'state_dir': self.dir / 'owner-feed',
            'ttl': 1800,
            'stale_max': 86400,
            'timeout': 6.0,
            'direct': False,
            **kw,
        })

    def test_fresh_fetch_cache_permissions_and_no_url_leak(self):
        cfg = self._cfg()
        calls = []
        url = cfg.urls[0]
        proxies, status, reason = owner_feed.fetch_feed(
            cfg, now=1000.0, urlopen=_make_urlopen({url: SINGLE_PROXY_YAML}, calls))
        self.assertEqual(status, 'fresh')
        self.assertEqual(reason, 'fetched')
        self.assertEqual(len(proxies), 1)
        self.assertEqual(len(calls), 1)

        cache_path = cfg.state_dir / 'owner-feed.json'
        self.assertTrue(cache_path.exists())
        mode = stat.S_IMODE(cache_path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        raw_cache = cache_path.read_text(encoding='utf-8')
        self.assertNotIn('secret-token-xyz', raw_cache)
        self.assertNotIn('feed.example.test', raw_cache)

        # Within TTL -> cache hit without network
        proxies2, status2, reason2 = owner_feed.fetch_feed(
            cfg, now=1500.0, urlopen=_make_urlopen({url: RuntimeError('should not fetch')}, []))
        self.assertEqual(status2, 'fresh')
        self.assertEqual(reason2, 'cache_hit')
        self.assertEqual(proxies2, proxies)

    def test_stale_fallback_then_expire_and_url_redacted_errors(self):
        cfg = self._cfg()
        url = cfg.urls[0]
        cache_path = cfg.state_dir / 'owner-feed.json'
        owner_feed._write_cache(
            cache_path,
            owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML),
            1000.0,
            urls_sha256=owner_feed.urls_digest(cfg.urls),
        )

        err = URLError(f'failed fetching {url}')
        # Expired TTL (1800), still within stale_max (86400)
        proxies, status, reason = owner_feed.fetch_feed(
            cfg, now=3000.0, urlopen=_make_urlopen({url: err}, []))
        self.assertEqual(status, 'stale')
        self.assertEqual(reason, 'stale:error:URLError')
        self.assertEqual(len(proxies), 1)
        self.assertNotIn('secret-token-xyz', reason)

        # Beyond stale_max -> unavailable, reason stays class-name only
        proxies2, status2, reason2 = owner_feed.fetch_feed(
            cfg, now=100000.0, urlopen=_make_urlopen({url: err}, []))
        self.assertEqual(status2, 'unavailable')
        self.assertEqual(proxies2, [])
        self.assertEqual(reason2, 'error:URLError')
        self.assertNotIn('secret-token-xyz', reason2)

    def test_url_rotation_invalidates_disk_cache_for_fresh_and_stale(self):
        url_a = 'https://feed.example.test/secret-a/sub.yaml'
        url_b = 'https://feed.example.test/secret-b/sub.yaml'
        url_c = 'https://feed.example.test/secret-c/sub.yaml'
        calls = []

        cfg_a = self._cfg(urls=[url_a])
        proxies_a, status_a, reason_a = owner_feed.fetch_feed(
            cfg_a, now=1000.0, urlopen=_make_urlopen({url_a: SINGLE_PROXY_YAML}, calls),
        )
        self.assertEqual((status_a, reason_a), ('fresh', 'fetched'))
        self.assertEqual(proxies_a[0]['server'], 'edge1.res.example.net')

        # Rotating to URL B within TTL must miss URL A's cache and fetch URL B
        yaml_b = yaml.safe_dump({
            'proxies': [{
                'name': 'Res-B', 'type': 'http', 'server': 'edge2.res.example.net',
                'port': 7132, 'tls': True, 'skip-cert-verify': False,
            }],
        })
        cfg_b = self._cfg(urls=[url_b])
        proxies_b, status_b, reason_b = owner_feed.fetch_feed(
            cfg_b, now=1100.0, urlopen=_make_urlopen({url_b: yaml_b}, calls),
        )
        self.assertEqual((status_b, reason_b), ('fresh', 'fetched'))
        self.assertEqual(proxies_b[0]['server'], 'edge2.res.example.net')
        self.assertEqual([c['url'] for c in calls], [url_a, url_b])

        raw_cache = (cfg_b.state_dir / 'owner-feed.json').read_text(encoding='utf-8')
        self.assertNotIn('secret-b', raw_cache)
        self.assertEqual(json.loads(raw_cache)['urls_sha256'], owner_feed.urls_digest([url_b]))

        # Rotating to failing URL C must NOT stale-fallback onto URL B's cache
        cfg_c = self._cfg(urls=[url_c])
        proxies_c, status_c, reason_c = owner_feed.fetch_feed(
            cfg_c, now=1200.0, urlopen=_make_urlopen({url_c: URLError(f'down {url_c}')}, calls),
        )
        self.assertEqual(status_c, 'unavailable')
        self.assertEqual(proxies_c, [])
        self.assertEqual(reason_c, 'error:URLError')

    def test_multi_url_partial_failure_returns_healthy_source(self):
        url_bad = 'https://feed.example.test/down/sub.yaml'
        url_ok = 'https://feed.example.test/up/sub.yaml'
        cfg = self._cfg(urls=[url_bad, url_ok])
        calls = []
        proxies, status, reason = owner_feed.fetch_feed(
            cfg, now=2000.0,
            urlopen=_make_urlopen({url_bad: URLError('timeout'), url_ok: SINGLE_PROXY_YAML}, calls),
        )
        self.assertEqual((status, reason), ('fresh', 'fetched'))
        self.assertEqual(len(proxies), 1)
        self.assertEqual(proxies[0]['server'], 'edge1.res.example.net')


class RenderIsolationAndWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / 'mango-clash.yaml'
        self.wl = self.root / 'share-nodes.json'
        self.ex = self.root / 'exclude.json'
        self.wl.write_text(json.dumps(['[自建] demo-vless']), encoding='utf-8')
        self.ex.write_text('[]', encoding='utf-8')

        self.base_doc = {
            'proxies': [
                {'name': '[自建] demo-vless', 'type': 'vless', 'server': '4.4.4.4',
                 'port': 443, 'uuid': 'UUID-DEMO'},
                {'name': '[x052131] third-us', 'type': 'vless', 'server': '5.5.5.5',
                 'port': 443, 'uuid': 'UUID-THIRD'},
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['AUTO', '[自建] demo-vless', '[x052131] third-us', 'DIRECT']},
                {'name': 'AUTO', 'type': 'url-test', 'proxies': ['[自建] demo-vless', '[x052131] third-us']},
                {'name': '🎯Google', 'type': 'fallback', 'proxies': ['[自建] demo-vless']},
                {'name': 'gpt', 'type': 'fallback', 'proxies': ['[自建] demo-vless']},
            ],
            'rules': ['MATCH,PROXY'],
        }
        self.src.write_text(yaml.safe_dump(self.base_doc, allow_unicode=True), encoding='utf-8')
        self._old_env = {k: os.environ.get(k) for k in ('SHARE_SCOPE', 'SHARE_SUBSCRIBER_RELAY', 'SHARE_RELAY_HOST')}

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _cfg(self, **kw):
        defaults = dict(
            urls=['https://feed.example.test/sub.yaml'],
            exposed_name='[owner] 🏠UR-家宽',
            state_dir=self.root / 'owner-feed',
            ttl=1800,
            stale_max=86400,
            timeout=6.0,
            direct=False,
        )
        defaults.update(kw)
        return owner_feed.OwnerFeedConfig(**defaults)

    def _render_user(self, role: str, scope: str = 'full', relay: bool = True,
                     feed_proxies=None, feed_cfg=None, out_name: str = 'u.yaml'):
        os.environ['SHARE_SCOPE'] = scope
        creds = {'MANGO-RELAY': {'uuid': 'relay-secret-uuid'}} if relay else {}
        cfg = rp.RenderConfig(scope=scope, subscriber_relay=relay, relay_host='8.8.4.4')
        out = self.root / out_name
        rp.render_user(
            self.src, self.wl, self.ex, out, None,
            user={'id': f'id-{role}', 'username': f'user_{role}', 'role': role, 'credentials': creds},
            cred_map=[], other_secrets=[],
            owner_feed_proxies=feed_proxies,
            owner_feed_config=feed_cfg,
            config=cfg,
        )
        raw = out.read_bytes()
        return raw, yaml.safe_load(raw)

    def test_feature_off_is_byte_identical(self):
        raw_none, _ = self._render_user('admin', feed_proxies=None, out_name='none.yaml')
        raw_empty, _ = self._render_user('admin', feed_proxies=[], out_name='empty.yaml')
        self.assertEqual(raw_none, raw_empty)

    def test_single_proxy_relayed_and_isolated_to_proxy_group_only(self):
        feed = owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML)
        for scope in ('full', 'whitelist'):
            _, doc = self._render_user(
                'admin', scope=scope, relay=True,
                feed_proxies=feed, feed_cfg=self._cfg(), out_name=f'admin-{scope}.yaml',
            )
            by_name = {p['name']: p for p in doc['proxies']}
            self.assertIn('[owner] 🏠UR-家宽', by_name)
            p = by_name['[owner] 🏠UR-家宽']
            self.assertEqual(p['type'], 'http')
            self.assertIs(p['tls'], True)
            self.assertIs(p['skip-cert-verify'], False)
            self.assertEqual(p['dialer-proxy'], 'mango-relay-pool')

            groups = {g['name']: g for g in doc['proxy-groups']}
            self.assertNotIn('[owner] 🏠UR-家宽', groups)
            self.assertEqual(groups['PROXY']['proxies'].count('[owner] 🏠UR-家宽'), 1)
            for other in ('AUTO', '🎯Google', 'gpt'):
                if other in groups:
                    self.assertNotIn('[owner] 🏠UR-家宽', groups[other]['proxies'])
            self.assertNotIn('proxy-server-nameserver-policy', doc['dns'])

    def test_multi_proxy_uses_hidden_fallback_with_single_proxy_entry(self):
        feed = owner_feed.parse_feed_yaml(MULTI_PROXY_YAML)
        _, doc = self._render_user(
            'admin', scope='full', relay=True,
            feed_proxies=feed, feed_cfg=self._cfg(), out_name='multi.yaml',
        )
        groups = {g['name']: g for g in doc['proxy-groups']}
        self.assertIn('[owner] 🏠UR-家宽', groups)
        grp = groups['[owner] 🏠UR-家宽']
        self.assertEqual(grp['type'], 'fallback')
        self.assertIs(grp['hidden'], True)
        self.assertEqual(grp['proxies'], ['[owner] Res-Alpha', '[owner] Res-Beta'])
        self.assertEqual(groups['PROXY']['proxies'].count('[owner] 🏠UR-家宽'), 1)
        self.assertNotIn('[owner] Res-Alpha', groups['PROXY']['proxies'])
        self.assertNotIn('[owner] Res-Beta', groups['PROXY']['proxies'])

    def test_direct_mode_wires_direct_rule_and_parent_domain_dns_only(self):
        feed = owner_feed.parse_feed_yaml(yaml.safe_dump({
            'proxies': [{
                'name': 'DirectNode',
                'type': 'http',
                'server': 'secret-sub.example.net',
                'port': 7131,
                'tls': True,
                'skip-cert-verify': False,
            }],
        }))
        _, doc = self._render_user(
            'admin', scope='full', relay=True,
            feed_proxies=feed, feed_cfg=self._cfg(direct=True), out_name='direct.yaml',
        )
        by_name = {p['name']: p for p in doc['proxies']}
        p = by_name['[owner] 🏠UR-家宽']
        self.assertNotIn('dialer-proxy', p)
        self.assertIn('DOMAIN,secret-sub.example.net,DIRECT', doc['rules'])
        dns = doc['dns']
        self.assertIn('+.example.net', dns['fake-ip-filter'])
        self.assertEqual(
            dns['proxy-server-nameserver-policy'],
            {'+.example.net': ['https://223.5.5.5/dns-query', 'https://223.6.6.6/dns-query']},
        )
        dns_text = json.dumps(dns)
        self.assertNotIn('secret-sub', dns_text)

    def test_fail_closed_non_admin_and_global_never_carry_owner_feed(self):
        feed = owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML)
        raw_user, _ = self._render_user(
            'user', scope='full', relay=True,
            feed_proxies=feed, feed_cfg=self._cfg(), out_name='member.yaml',
        )
        text = raw_user.decode('utf-8')
        self.assertNotIn('[owner]', text)
        self.assertNotIn('edge1.res.example.net', text)
        self.assertNotIn('p-res-secret', text)

        out_pub = self.root / 'pub.yaml'
        meta_pub = self.root / 'pub.meta.json'
        rp.render(self.src, self.wl, self.ex, out_pub, meta_pub,
                  config=rp.RenderConfig(scope='full'))
        pub_text = out_pub.read_text(encoding='utf-8')
        self.assertNotIn('[owner]', pub_text)
        self.assertNotIn('edge1.res.example.net', pub_text)

        # Direct internal stage check: non-admin with leftover [owner] fails closed
        with self.assertRaises(ValueError):
            rp._apply_user_overlays_stage(
                [{'name': '[owner] leak', 'type': 'http', 'server': 'edge1.res.example.net', 'port': 7131}],
                None, None,
                user_credentials={}, cred_map=[], user_name='bob', user_id='id-2',
                include_owner_only=False, ingress_entries=None,
                owner_feed_proxies=feed, owner_feed_config=self._cfg(),
                config=rp.RenderConfig(scope='whitelist'),
            )

    def test_unified_owner_prefix_stripped_across_mirror_and_non_admin_even_with_default_prefixes(self):
        doc = dict(self.base_doc)
        doc['proxies'] = list(self.base_doc['proxies']) + [{
            'name': '[owner] legacy-ur', 'type': 'http', 'server': 'legacy.res.example.net',
            'port': 7125, 'tls': True,
        }]
        doc['proxy-groups'] = [dict(g, proxies=list(g['proxies'])) for g in self.base_doc['proxy-groups']]
        doc['proxy-groups'][0]['proxies'].append('[owner] legacy-ur')
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')

        default_full = rp.RenderConfig(scope='full', owner_only_prefixes=('[hutao]', '[pokemon]'))
        out_pub = self.root / 'pub-default.yaml'
        meta_pub = self.root / 'pub-default.meta.json'
        rp.render(self.src, self.wl, self.ex, out_pub, meta_pub, config=default_full)
        self.assertNotIn('[owner]', out_pub.read_text(encoding='utf-8'))

        out_user = self.root / 'user-default.yaml'
        rp.render_user(
            self.src, self.wl, self.ex, out_user, None,
            user={'id': 'u-nonadm', 'username': 'member1', 'role': 'user', 'credentials': {}},
            cred_map=[], other_secrets=[], config=default_full,
        )
        self.assertNotIn('[owner]', out_user.read_text(encoding='utf-8'))

        out_adm = self.root / 'adm-default.yaml'
        rp.render_user(
            self.src, self.wl, self.ex, out_adm, None,
            user={'id': 'u-adm', 'username': 'adm1', 'role': 'admin', 'credentials': {}},
            cred_map=[], other_secrets=[], config=default_full,
        )
        self.assertIn('[owner] legacy-ur', out_adm.read_text(encoding='utf-8'))


class ShareStateRotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        clash = self.root / 'airports'
        clash.mkdir()
        (clash / 'mango-clash.yaml').write_text(yaml.safe_dump({
            'proxies': [{'name': '[自建] demo', 'type': 'vless', 'server': '4.4.4.4', 'port': 443, 'uuid': 'u1'}],
            'proxy-groups': [{'name': 'PROXY', 'type': 'select', 'proxies': ['[自建] demo', 'DIRECT']}],
            'rules': ['MATCH,PROXY'],
        }), encoding='utf-8')
        (self.root / 'share-nodes.json').write_text(json.dumps(['[自建] demo']), encoding='utf-8')
        (self.root / 'exclude.json').write_text('[]', encoding='utf-8')
        (self.root / 'users.json').write_text('[]', encoding='utf-8')
        (self.root / 'public').mkdir()
        (self.root / 'public' / 'users').mkdir()
        self._old_env = {k: os.environ.get(k) for k in (
            'SHARE_STATE_DIR', 'SHARE_CLASH_DIR',
            'SHARE_OWNER_FEED_URLS', 'SHARE_OWNER_FEED_NAME', 'SHARE_OWNER_FEED_TTL',
        )}
        os.environ['SHARE_STATE_DIR'] = str(self.root)
        os.environ['SHARE_CLASH_DIR'] = str(self.root)
        os.environ['SHARE_OWNER_FEED_URLS'] = 'https://feed.example.test/sub.yaml'
        os.environ['SHARE_OWNER_FEED_NAME'] = '[owner] 🏠UR-家宽'
        os.environ['SHARE_OWNER_FEED_TTL'] = '1800'

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_rotation_changes_digest_and_rerenders_with_stable_exposed_name(self):
        feeds = [SINGLE_PROXY_YAML, yaml.safe_dump({
            'proxies': [{
                'name': 'Remote-Res-02-Rotated',
                'type': 'http',
                'server': 'edge2.res.example.net',
                'port': 7199,
                'tls': True,
                'skip-cert-verify': False,
            }],
        })]
        orig_fetch = owner_feed.fetch_feed
        owner_feed.fetch_feed = lambda cfg, **kw: (owner_feed.parse_feed_yaml(feeds[0]), 'fresh', 'test')
        self.addCleanup(setattr, owner_feed, 'fetch_feed', orig_fetch)

        state = ss.ShareState()
        admin = {'id': 'adm-1', 'username': 'mango', 'role': 'admin', 'credentials': {}}
        p1, sha1 = state.ensure_user_fresh(admin)
        d1 = yaml.safe_load(p1.read_text(encoding='utf-8'))
        n1 = next(x for x in d1['proxies'] if x['name'] == '[owner] 🏠UR-家宽')
        self.assertEqual(n1['server'], 'edge1.res.example.net')
        self.assertEqual(n1['port'], 7131)

        # Simulate upstream node rotation & cache expiry
        owner_feed.fetch_feed = lambda cfg, **kw: (owner_feed.parse_feed_yaml(feeds[1]), 'fresh', 'test')
        state._owner_feed_memo = (0.0, None)
        p2, sha2 = state.ensure_user_fresh(admin)
        self.assertNotEqual(sha1, sha2)
        d2 = yaml.safe_load(p2.read_text(encoding='utf-8'))
        n2 = next(x for x in d2['proxies'] if x['name'] == '[owner] 🏠UR-家宽')
        self.assertEqual(n2['server'], 'edge2.res.example.net')
        self.assertEqual(n2['port'], 7199)

    def test_single_flight_waiter_timeout_does_not_reenter_leader_or_corrupt_inflight(self):
        orig_fetch = owner_feed.fetch_feed
        orig_load = owner_feed.load_config
        entered = threading.Event()
        release = threading.Event()
        fetch_calls = []

        def _slow_fetch(cfg, **kw):
            fetch_calls.append(cfg.urls)
            entered.set()
            release.wait(timeout=5.0)
            return owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML), 'fresh', 'fetched'

        def _fast_cfg(env=None):
            c = orig_load(env)
            c.timeout = 0.05
            return c

        owner_feed.fetch_feed = _slow_fetch
        owner_feed.load_config = _fast_cfg
        self.addCleanup(setattr, owner_feed, 'fetch_feed', orig_fetch)
        self.addCleanup(setattr, owner_feed, 'load_config', orig_load)

        state = ss.ShareState()
        admin = {'id': 'adm-1', 'username': 'mango', 'role': 'admin', 'credentials': {}}
        leader_out = []
        waiter_out = []

        t_leader = threading.Thread(target=lambda: leader_out.append(state._owner_feed_proxies(admin)))
        t_leader.start()
        self.assertTrue(entered.wait(2.0))
        leader_evt = state._owner_feed_inflight
        self.assertIsNotNone(leader_evt)

        t_waiter = threading.Thread(target=lambda: waiter_out.append(state._owner_feed_proxies(admin)))
        t_waiter.start()
        t_waiter.join(timeout=3.0)
        self.assertFalse(t_waiter.is_alive())
        self.assertIsNone(waiter_out[0][0])
        self.assertEqual(len(fetch_calls), 1)
        self.assertIs(state._owner_feed_inflight, leader_evt)
        self.assertFalse(leader_evt.is_set())

        release.set()
        t_leader.join(timeout=3.0)
        self.assertFalse(t_leader.is_alive())
        self.assertEqual(len(fetch_calls), 1)
        self.assertIsNotNone(leader_out[0][0])
        self.assertEqual(leader_out[0][0][0]['server'], 'edge1.res.example.net')

    def test_stale_status_logs_sanitized_reason_and_honors_state_dir(self):
        custom_dir = self.root / 'custom-feed-dir'
        old_sdir = os.environ.get('SHARE_OWNER_FEED_STATE_DIR')
        os.environ['SHARE_OWNER_FEED_STATE_DIR'] = str(custom_dir)
        self.addCleanup(
            lambda: os.environ.pop('SHARE_OWNER_FEED_STATE_DIR', None)
            if old_sdir is None else os.environ.__setitem__('SHARE_OWNER_FEED_STATE_DIR', old_sdir)
        )

        seen_dirs = []
        orig_fetch = owner_feed.fetch_feed

        def _stale_fetch(cfg, **kw):
            seen_dirs.append(cfg.state_dir)
            return owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML), 'stale', 'stale:error:URLError'

        owner_feed.fetch_feed = _stale_fetch
        self.addCleanup(setattr, owner_feed, 'fetch_feed', orig_fetch)

        state = ss.ShareState()
        admin = {'id': 'adm-1', 'username': 'mango', 'role': 'admin', 'credentials': {}}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            proxies, cfg = state._owner_feed_proxies(admin)
        self.assertEqual(seen_dirs, [custom_dir])
        self.assertIsNotNone(proxies)
        self.assertEqual(cfg.state_dir, custom_dir)
        out = buf.getvalue()
        self.assertIn('owner feed: serving stale cache (stale:error:URLError)', out)
        self.assertNotIn('feed.example.test', out)


class OwnerFeedHttpHarnessTests(AccountHarness):
    def setUp(self):
        super().setUp()
        self._old_feed_env = {k: os.environ.get(k) for k in (
            'SHARE_OWNER_FEED_URLS', 'SHARE_OWNER_FEED_NAME',
        )}
        os.environ['SHARE_OWNER_FEED_URLS'] = 'https://feed.example.test/sub.yaml'
        os.environ['SHARE_OWNER_FEED_NAME'] = '[owner] 🏠UR-家宽'
        self._orig_fetch = owner_feed.fetch_feed
        owner_feed.fetch_feed = lambda cfg, **kw: (owner_feed.parse_feed_yaml(SINGLE_PROXY_YAML), 'fresh', 'test')

    def tearDown(self):
        owner_feed.fetch_feed = self._orig_fetch
        for k, v in self._old_feed_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_admin_gets_owner_feed_and_converters_while_user_sees_zero(self):
        ck, csrf = self._login()
        status, _, rev_body = self._req(
            '/dashboard/regen-token',
            data=f'csrf={csrf}'.encode(),
            headers=self._auth(ck),
        )
        self.assertEqual(status, 200)
        admin_tok = re.search(rb'/sub/([A-Za-z0-9_-]+)', rev_body).group(1).decode()
        user_tok = self._create_demo_user(ck, csrf, quota_gb='5')

        st_a, _, body_a = self._req(f'/sub/{admin_tok}')
        self.assertEqual(st_a, 200)
        doc_a = yaml.safe_load(body_a.decode('utf-8'))
        proxy_grp = next(g for g in doc_a['proxy-groups'] if g['name'] == 'PROXY')
        self.assertIn('[owner] 🏠UR-家宽', proxy_grp['proxies'])
        self.assertIn('edge1.res.example.net', body_a.decode('utf-8'))

        st_sb, _, body_sb = self._req(f'/sub/{admin_tok}?fmt=singbox')
        self.assertEqual(st_sb, 200)
        sb_tags = {ob.get('tag') for ob in json.loads(body_sb.decode('utf-8')).get('outbounds', [])}
        self.assertIn('[owner] 🏠UR-家宽', sb_tags)

        st_sg, _, body_sg = self._req(f'/sub/{admin_tok}?fmt=surge')
        self.assertEqual(st_sg, 200)
        self.assertIn('[owner] 🏠UR-家宽 = https,', body_sg.decode('utf-8'))

        st_u, _, body_u = self._req(f'/sub/{user_tok}')
        self.assertEqual(st_u, 200)
        text_u = body_u.decode('utf-8')
        self.assertNotIn('[owner]', text_u)
        self.assertNotIn('edge1.res.example.net', text_u)
        self.assertNotIn('p-res-secret', text_u)

    def test_production_parity_full_scope_relay_and_etag_rotation(self):
        import server as srv_mod
        import yaml as _yaml

        old_scope = os.environ.get('SHARE_SCOPE')
        old_relay_host = os.environ.get('SHARE_RELAY_HOST')
        old_mod_relay = rp.SUBSCRIBER_RELAY
        os.environ['SHARE_SCOPE'] = 'full'
        os.environ['SHARE_RELAY_HOST'] = '8.8.4.4'
        rp.SUBSCRIBER_RELAY = True
        self.addCleanup(setattr, rp, 'SUBSCRIBER_RELAY', old_mod_relay)
        self.addCleanup(
            lambda: os.environ.pop('SHARE_SCOPE', None)
            if old_scope is None else os.environ.__setitem__('SHARE_SCOPE', old_scope)
        )
        self.addCleanup(
            lambda: os.environ.pop('SHARE_RELAY_HOST', None)
            if old_relay_host is None else os.environ.__setitem__('SHARE_RELAY_HOST', old_relay_host)
        )

        clash_yaml = Path(self.tmp.name) / 'airports' / 'mango-clash.yaml'
        clash_yaml.write_text(_yaml.safe_dump({
            'proxies': [
                {'name': '[自建] demo-reality', 'type': 'vless', 'server': '1.2.3.4',
                 'port': 443, 'uuid': 'DEMO-UUID-1234', 'tls': True},
                {'name': '[x052131] third-us', 'type': 'vless', 'server': '5.5.5.5',
                 'port': 443, 'uuid': 'THIRD-UUID'},
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['AUTO', '[自建] demo-reality', '[x052131] third-us', 'DIRECT']},
                {'name': 'AUTO', 'type': 'url-test', 'proxies': ['[自建] demo-reality', '[x052131] third-us']},
                {'name': '🎯Google', 'type': 'fallback', 'proxies': ['[自建] demo-reality']},
                {'name': 'gpt', 'type': 'fallback', 'proxies': ['[自建] demo-reality']},
            ],
            'rules': ['MATCH,PROXY'],
        }, allow_unicode=True), encoding='utf-8')

        ck, csrf = self._login()
        status, _, rev_body = self._req(
            '/dashboard/regen-token', data=f'csrf={csrf}'.encode(), headers=self._auth(ck),
        )
        self.assertEqual(status, 200)
        admin_tok = re.search(rb'/sub/([A-Za-z0-9_-]+)', rev_body).group(1).decode()
        user_tok = self._create_demo_user(ck, csrf, quota_gb='5')

        for uname, ruuid in (('admin1', 'relay-adm-uuid'), ('demo1', 'relay-usr-uuid')):
            rec = self.us.find_by_username(self.us.load(self.us.users_file()), uname)
            self.us.update_user(
                self.us.users_file(), rec['id'],
                lambda r, val=ruuid: r.setdefault('credentials', {}).__setitem__('MANGO-RELAY', {'uuid': val}),
            )

        st_a, h_a, body_a = self._req(f'/sub/{admin_tok}')
        self.assertEqual(st_a, 200)
        etag1 = h_a.get('ETag')
        doc_a = yaml.safe_load(body_a.decode('utf-8'))
        by_name = {p['name']: p for p in doc_a['proxies']}
        self.assertEqual(by_name['[owner] 🏠UR-家宽']['dialer-proxy'], 'mango-relay-pool')
        self.assertEqual(by_name['[owner] 🏠UR-家宽']['server'], 'edge1.res.example.net')
        groups = {g['name']: g for g in doc_a['proxy-groups']}
        self.assertEqual(groups['PROXY']['proxies'].count('[owner] 🏠UR-家宽'), 1)
        for grp_name in ('AUTO', '🎯Google', 'gpt'):
            self.assertNotIn('[owner] 🏠UR-家宽', groups[grp_name]['proxies'])

        st_304, _, _ = self._req(f'/sub/{admin_tok}', headers={'If-None-Match': etag1})
        self.assertEqual(st_304, 304)

        rotated_yaml = yaml.safe_dump({
            'proxies': [{
                'name': 'Remote-Res-Rotated', 'type': 'http', 'server': 'edge2.res.example.net',
                'port': 7199, 'tls': True, 'skip-cert-verify': False,
            }],
        })
        owner_feed.fetch_feed = lambda cfg, **kw: (owner_feed.parse_feed_yaml(rotated_yaml), 'fresh', 'test')
        srv_mod.STATE._owner_feed_memo = (0.0, None)
        st_a2, h_a2, body_a2 = self._req(f'/sub/{admin_tok}', headers={'If-None-Match': etag1})
        self.assertEqual(st_a2, 200)
        self.assertNotEqual(h_a2.get('ETag'), etag1)
        doc_a2 = yaml.safe_load(body_a2.decode('utf-8'))
        n2 = next(p for p in doc_a2['proxies'] if p['name'] == '[owner] 🏠UR-家宽')
        self.assertEqual(n2['server'], 'edge2.res.example.net')

        st_u, _, body_u = self._req(f'/sub/{user_tok}')
        self.assertEqual(st_u, 200)
        text_u = body_u.decode('utf-8')
        self.assertNotIn('[owner]', text_u)
        self.assertNotIn('edge1.res.example.net', text_u)
        self.assertNotIn('edge2.res.example.net', text_u)


if __name__ == '__main__':
    unittest.main()
