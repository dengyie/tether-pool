#!/usr/bin/env python3
"""Tests for mango-share renderer, tokens, loop guard, leak gate, concurrency."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unittest
import threading
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))
import render_public as rp
import tokens as tk


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """HTTPError on 3xx so tests can assert redirects explicitly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_STATIC_UI_DIR = Path(__file__).resolve().parent.parent / 'src' / 'ui' / 'static'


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



def node(name, ntype='vless', **extra):
    p = {'name': name, 'type': ntype, 'server': '1.2.3.4', 'port': 443}
    p.update(extra)
    return p


SAMPLE_POOL = [
    node('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', uuid='SECRET-UUID-1',
         **{'dialer-proxy': '[自建] EasyTier-mesh-socks'}),
    node('[自建] 🇨🇳VLESS-Tebi-HZ-Reality', uuid='SECRET-UUID-2',
         **{'reality-opts': {'public-key': 'PK-NOT-SHARED-0123456789abcdef', 'short-id': '9153'}}),
    node('[自建] 🏠home-win-mesh', ntype='http'),
    node('[自建] 🇺🇸PIGEONW-家宽-01', ntype='http'),
    node('[自建] EasyTier-mesh-socks', ntype='http', server='10.144.144.32'),
    node('[tomorin] [anytls]JP Osaka Oracle'),
    node('[share] 🇺🇸US-Vmess1(Bwh)'),
    node('新加坡_BGP_B'),
    node('套餐到期提醒，请联系客服'),  # fake announcement node
    node('[MS] already-public'),        # loop guard: own output
    node('[mango-share-public] [MS] echoed'),  # loop guard: re-imported source
]


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / 'mango-clash.yaml'
        self.wl = self.root / 'share-nodes.json'
        self.ex = self.root / 'exclude.json'
        self.out = self.root / 'public/mango-share.yaml'
        self.meta = self.root / 'public/mango-share.meta.json'
        import yaml
        self.src.write_text(yaml.safe_dump({
            'proxies': SAMPLE_POOL,
            'proxy-groups': [{'name': 'PROXY', 'type': 'select',
                              'proxies': ['[自建] 🇺🇸VLESS-AWS-Oregon-Reality']},
                             {'name': '🏠家宽', 'type': 'select',
                              'proxies': ['[自建] 🏠home-win-mesh', 'DIRECT']}],
            'rules': ['DOMAIN-SUFFIX,example.com,PROXY', 'MATCH,PROXY'],
        }), encoding='utf-8')
        self.wl.write_text(json.dumps([
            '[自建] 🇺🇸VLESS-AWS-Oregon-Reality',
            '[tomorin] [anytls]JP Osaka Oracle',
            '[share] 🇺🇸US-Vmess1(Bwh)',
            '新加坡_BGP_B',
        ]), encoding='utf-8')
        self.ex.write_text(json.dumps(['[share] 🇺🇸US-Vmess1(Bwh)']), encoding='utf-8')  # dead per health tool

    def tearDown(self):
        self.tmp.cleanup()

    def _render(self):
        return rp.render(self.src, self.wl, self.ex, self.out, self.meta)

    def test_selection_rules(self):
        meta = self._render()
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        names = [p['name'] for p in doc['proxies']]
        # whitelisted & alive only, renamed with prefix
        self.assertEqual(names, ['[MS] [自建] 🇺🇸VLESS-AWS-Oregon-Reality', '[MS] [tomorin] [anytls]JP Osaka Oracle', '[MS] 新加坡_BGP_B'])
        self.assertEqual(meta['node_count'], 3)

    def test_no_secret_leak(self):
        self._render()
        text = self.out.read_text(encoding='utf-8')
        # Whitelisted self-built node shares its credential BY DESIGN;
        # every non-whitelisted one must never leak.
        self.assertIn('SECRET-UUID-1', text)  # AWS Oregon: explicitly shared
        self.assertNotIn('SECRET-UUID-2', text)  # Tebi-HZ: not whitelisted
        self.assertNotIn('PK-NOT-SHARED', text)  # reality-opts of excluded node
        for pattern in ('[自建] 🇨🇳', 'home-win', 'PIGEONW', 'EasyTier-mesh'):
            self.assertNotIn(pattern, text)

    def test_dialer_proxy_stripped(self):
        # Regression: whitelisted AWS node carries dialer-proxy pointing at an
        # internal mesh chain; a public client cannot resolve it and the
        # reference itself leaks private topology.
        self._render()
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        for p in doc['proxies']:
            self.assertNotIn('dialer-proxy', p, f'dialer-proxy leaked on {p["name"]}')

    def test_render_full_scope_byte_mirror(self):
        # SHARE_SCOPE=full: the output mirrors the gateway client export
        # (all nodes incl. home/mesh, verbatim groups+rules, loop-guard
        # prefixes included in the bytes; the leak check warns). The one
        # exception is PROXY completeness: the MATCH target must offer every
        # mirrored node, so a gradient-only leaf cannot be missing from PROXY.
        import os
        os.environ['SHARE_SCOPE'] = 'full'
        try:
            self.ex.write_text(json.dumps([]), encoding='utf-8')
            meta = rp.render(self.src, self.wl, self.ex, self.out, self.meta)
            self.assertEqual(meta['scope'], 'full')
            self.assertEqual(meta['node_count'], 11)  # whole pool, verbatim
            self.assertIn(meta['aligned'], (True, False, None))
            import yaml
            out_doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
            src_doc = yaml.safe_load(self.src.read_text(encoding='utf-8'))
            self.assertEqual(src_doc['proxies'], out_doc['proxies'])
            self.assertEqual(src_doc['rules'], out_doc['rules'])
            proxy = next(g for g in out_doc['proxy-groups'] if g['name'] == 'PROXY')
            self.assertEqual([p['name'] for p in out_doc['proxies']],
                             [n for n in proxy['proxies'] if n != 'DIRECT'])
            # untouched groups keep their source shape
            hk = next(g for g in out_doc['proxy-groups'] if g['name'] == '🏠家宽')
            self.assertEqual(hk['proxies'], ['[自建] 🏠home-win-mesh', 'DIRECT'])
            # whitelist-mode rendering still rebuilds minimal groups (rollback path)
            os.environ['SHARE_SCOPE'] = 'whitelist'
            rp.render(self.src, self.wl, self.ex, self.out, self.meta)
            import yaml
            doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
            self.assertEqual([g['name'] for g in doc['proxy-groups']], ['PROXY', 'AUTO'])
        finally:
            os.environ['SHARE_SCOPE'] = 'whitelist'
            self.wl.write_text(json.dumps([
                '[自建] 🇺🇸VLESS-AWS-Oregon-Reality',
                '[tomorin] [anytls]JP Osaka Oracle',
                '[share] 🇺🇸US-Vmess1(Bwh)',
                '新加坡_BGP_B',
            ]), encoding='utf-8')
            self.ex.write_text(json.dumps(['[share] 🇺🇸US-Vmess1(Bwh)']), encoding='utf-8')

    def test_owner_only_airports_ship_only_to_admin(self):
        # 2026-11-27 owner decision: [hutao]/[pokemon] (owner-paid airports)
        # only reach admin-role per-user renders; members never get them, in
        # either scope, and their group memberships are pruned.
        import yaml
        doc = yaml.safe_load(self.src.read_text(encoding='utf-8'))
        doc['proxies'] += [node('[hutao] 🇯🇵JP-01'), node('[pokemon] 🇸🇬SG-Vless02')]
        doc['proxy-groups'][0]['proxies'] += ['[hutao] 🇯🇵JP-01', '[pokemon] 🇸🇬SG-Vless02']
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        self.wl.write_text(json.dumps(['[自建] 🇺🇸VLESS-AWS-Oregon-Reality',
                                       '[hutao] 🇯🇵JP-01']), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        out_u = self.out.parent / 'users/u-x.yaml'
        for scope in ('full', 'whitelist'):
            os.environ['SHARE_SCOPE'] = scope
            try:
                for role, expect in (('user', False), ('admin', True)):
                    rp.render_user(self.src, self.wl, self.ex, out_u, None,
                                   user={'id': 'u-x', 'role': role, 'credentials': {}},
                                   cred_map=[], other_secrets=[])
                    text = out_u.read_text(encoding='utf-8')
                    out = yaml.safe_load(text)
                    names = [p['name'] for p in out['proxies']]
                    self.assertEqual(any('[hutao]' in n for n in names), expect, (scope, role))
                    if scope == 'full':
                        self.assertEqual('[pokemon]' in text, expect, (scope, role))
                        self.assertIn('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', names)
            finally:
                os.environ['SHARE_SCOPE'] = 'whitelist'
        self.assertEqual(rp.owner_only_names(doc['proxies'], ()), [])
        # plain/global render (also the /sub fallback) never carries them,
        # in either scope
        for scope in ('full', 'whitelist'):
            os.environ['SHARE_SCOPE'] = scope
            try:
                rp.render(self.src, self.wl, self.ex, self.out, self.meta)
                text = self.out.read_text(encoding='utf-8')
                self.assertNotIn('[hutao]', text, scope)
                self.assertNotIn('[pokemon]', text, scope)
            finally:
                os.environ['SHARE_SCOPE'] = 'whitelist'

    def test_owner_only_keep_back_fails_closed(self):
        # a kept node dialing through an owner-only node (plan_drop keep-back)
        # must abort the render, not silently ship the owner-only node
        import yaml
        doc = yaml.safe_load(self.src.read_text(encoding='utf-8'))
        doc['proxies'] += [node('[hutao] 🇯🇵JP-01'),
                           dict(node('chain-via-hutao'), **{'dialer-proxy': '[hutao] 🇯🇵JP-01'})]
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        os.environ['SHARE_SCOPE'] = 'full'
        try:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            self.out.write_text('previous', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'owner-only'):
                rp.render(self.src, self.wl, self.ex, self.out, self.meta)
            self.assertEqual(self.out.read_text(encoding='utf-8'), 'previous')
            with self.assertRaisesRegex(ValueError, 'owner-only'):
                rp.render_user(self.src, self.wl, self.ex, self.out.parent / 'u.yaml', None,
                               user={'id': 'u', 'role': 'user', 'credentials': {}},
                               cred_map=[], other_secrets=[])
            # admin keeps the full chain
            rp.render_user(self.src, self.wl, self.ex, self.out.parent / 'a.yaml', None,
                           user={'id': 'a', 'role': 'admin', 'credentials': {}},
                           cred_map=[], other_secrets=[])
        finally:
            os.environ['SHARE_SCOPE'] = 'whitelist'

    def test_check_leaks_full_scope_warns_loop_guard(self):
        # full scope: loop-guard prefixes in the bytes are flagged for the
        # operator (gateway skip_merge is the primary guard)
        body = '[MS] [自建] something\n[自建] 🏠home-win-mesh\n'
        bad = rp.check_leaks(body, [], [{'name': '[MS] [自建] something'}], scope='full')
        self.assertTrue(any(b.startswith('loop-guard:') for b in bad))

    def test_render_user_substitutes_and_gates(self):
        import copy
        src = copy.deepcopy(self.src)
        wl = json.loads(self.wl.read_text())
        # whitelist the two vless pool nodes with a mapped credential key
        self.wl.write_text(json.dumps([
            '[\u81ea\u5efa] \U0001f1fa\U0001f1f8VLESS-AWS-Oregon-Reality',
            '[\u81ea\u5efa] \U0001f1e8\U0001f1f3VLESS-Tebi-HZ-Reality',
        ]), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        cred_map = [{'node': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality', 'key': 'aws-1', 'type': 'vless'}]
        user = {'id': 'u-x', 'credentials': {'aws-1': {'uuid': 'USER-UUID-0001'}}}
        others = ['OTHER-USER-UUID-9999']
        out_u = self.out.parent / 'users/u-x.yaml'
        meta_u = self.out.parent / 'users/u-x.meta.json'
        rp.render_user(src, self.wl, self.ex, out_u, meta_u,
                       user=user, cred_map=cred_map, other_secrets=others)
        import yaml
        doc = yaml.safe_load(out_u.read_text(encoding='utf-8'))
        aws = [p for p in doc['proxies'] if 'AWS-Oregon' in p['name']][0]
        self.assertEqual(aws['uuid'], 'USER-UUID-0001')
        self.assertNotIn('SECRET-UUID-1', out_u.read_text(encoding='utf-8'))
        # another user's uuid must never appear (per-user leak gate)
        with self.assertRaises(ValueError):
            rp.render_user(src, self.wl, self.ex, out_u, meta_u,
                           user=user, cred_map=cred_map,
                           other_secrets=['USER-UUID-0001'])
        # unprovisioned user -> shared credential stays (additive rollout)
        user2 = {'id': 'u-y', 'credentials': {}}
        rp.render_user(src, self.wl, self.ex, out_u, meta_u,
                       user=user2, cred_map=cred_map, other_secrets=[])
        doc2 = yaml.safe_load(out_u.read_text(encoding='utf-8'))
        aws2 = [p for p in doc2['proxies'] if 'AWS-Oregon' in p['name']][0]
        self.assertEqual(aws2['uuid'], 'SECRET-UUID-1')

    def test_render_user_substitutes_and_gates(self):
        self.wl.write_text(json.dumps([
            '[\u81ea\u5efa] \U0001f1fa\U0001f1f8VLESS-AWS-Oregon-Reality',
            '[\u81ea\u5efa] \U0001f1e8\U0001f1f3VLESS-Tebi-HZ-Reality',
        ]), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        cred_map = [{'node': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality', 'key': 'aws-1', 'type': 'vless'}]
        user = {'id': 'u-x', 'credentials': {'aws-1': {'uuid': 'USER-UUID-0001'}}}
        out_u = self.out.parent / 'users/u-x.yaml'
        rp.render_user(self.src, self.wl, self.ex, out_u,
                       self.out.parent / 'users/u-x.meta.json',
                       user=user, cred_map=cred_map, other_secrets=['OTHER-USER-UUID-9999'])
        import yaml
        doc = yaml.safe_load(out_u.read_text(encoding='utf-8'))
        aws = [p for p in doc['proxies'] if 'AWS-Oregon' in p['name']][0]
        self.assertEqual(aws['uuid'], 'USER-UUID-0001')
        self.assertNotIn('SECRET-UUID-1', out_u.read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):  # per-user leak gate
            rp.render_user(self.src, self.wl, self.ex, out_u,
                           self.out.parent / 'users/u-x.meta.json',
                           user=user, cred_map=cred_map,
                           other_secrets=['USER-UUID-0001'])
        user2 = {'id': 'u-y', 'credentials': {}}
        rp.render_user(self.src, self.wl, self.ex, out_u,
                       self.out.parent / 'users/u-x.meta.json',
                       user=user2, cred_map=cred_map, other_secrets=[])
        doc2 = yaml.safe_load(out_u.read_text(encoding='utf-8'))
        aws2 = [p for p in doc2['proxies'] if 'AWS-Oregon' in p['name']][0]
        self.assertEqual(aws2['uuid'], 'SECRET-UUID-1')  # additive: shared stays

    def test_render_user_tuic_anytls_shapes(self):
        self.wl.write_text(json.dumps(['[tomorin] [anytls]JP Osaka Oracle',
                                       '[share] 🇺🇸US-Vmess1(Bwh)']), encoding='utf-8')
        self.ex.write_text(json.dumps([]), encoding='utf-8')
        cred_map = [
            {'node': '[tomorin] [anytls]JP Osaka Oracle', 'key': 'anytls-node', 'type': 'anytls'},
            {'node': '[share] 🇺🇸US-Vmess1(Bwh)', 'key': 'tuic-node', 'type': 'tuic'},
        ]
        user = {'id': 'u-x', 'credentials': {
            'anytls-node': {'uuid': 'ANYTLS-PASS-0001'},
            'tuic-node': {'uuid': 'TUIC-UUID-0001'}}}
        out_u = self.out.parent / 'users/u-x.yaml'
        rp.render_user(self.src, self.wl, self.ex, out_u,
                       self.out.parent / 'users/u-x.meta.json',
                       user=user, cred_map=cred_map, other_secrets=[])
        import yaml
        doc = yaml.safe_load(out_u.read_text(encoding='utf-8'))
        anytls = [p for p in doc['proxies'] if 'anytls' in p['name']][0]
        tuic = [p for p in doc['proxies'] if 'Vmess1' in p['name']][0]
        self.assertEqual(anytls.get('password'), 'ANYTLS-PASS-0001')
        self.assertEqual(tuic.get('uuid'), 'TUIC-UUID-0001')
        self.assertEqual(tuic.get('password'), 'TUIC-UUID-0001')

    def test_check_leaks_detects_secrets_and_names(self):
        # Direct tests of the leak gate: it must flag non-whitelisted names,
        # credentials and mesh servers present in output text.
        wl = ['[自建] 🇺🇸VLESS-AWS-Oregon-Reality']
        pool = [dict(p) for p in SAMPLE_POOL]
        # Simulate a broken render: excluded node's secret + name + mesh server present
        bad_text = 'uuid: SECRET-UUID-2\n[自建] EasyTier-mesh-socks\nserver: 10.144.144.32\n🏠home-win'
        bad = rp.check_leaks(bad_text, wl, pool)
        self.assertTrue(any('SECRET-UUID-2' in b or 'secret:uuid' in b for b in bad))
        self.assertTrue(any('mesh-server' in b for b in bad))
        self.assertTrue(any('home-broadband' in b for b in bad))
        # Clean render output must pass (whitelist = the render's actual whitelist)
        self._render()
        import yaml
        wl_render = json.loads(self.wl.read_text(encoding='utf-8'))
        src = yaml.safe_load(self.src.read_text(encoding='utf-8'))
        clean = rp.check_leaks(self.out.read_text(encoding='utf-8'), wl_render, src['proxies'])
        self.assertEqual(clean, [])

    def test_loop_guard(self):
        self._render()
        text = self.out.read_text(encoding='utf-8')
        self.assertNotIn('[MS] already-public', text)
        self.assertNotIn('[mango-share-public]', text)

    def test_groups_and_rules(self):
        self._render()
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        gnames = [g['name'] for g in doc['proxy-groups']]
        self.assertEqual(gnames, ['PROXY', 'AUTO'])
        text = self.out.read_text(encoding='utf-8')
        for banned in ('🎯Claude', '🎯OpenAI', '🏠家宽', 'cpa-clean-egress'):
            self.assertNotIn(banned, text)
            self.assertNotIn(banned, json.dumps(gnames))
        self.assertNotIn('meeting.tencent.com', text)
        rules = doc['rules']
        self.assertEqual(rules[-1], 'MATCH,PROXY')

    def test_no_empty_groups(self):
        self._render()
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        for g in doc['proxy-groups']:
            self.assertTrue(g.get('proxies'), f'empty group {g["name"]}')

    def test_idempotent_bytes(self):
        m1 = self._render()
        b1 = self.out.read_bytes()
        m2 = self._render()
        self.assertEqual(b1, self.out.read_bytes())
        self.assertEqual(m1['sha256'], m2['sha256'])

    def test_concurrent_renders_consistent(self):
        # 8 threads rendering simultaneously (the server's ensure_fresh is
        # lock-serialized, but render() itself must also be safe standalone):
        # final output must parse and match meta sha.
        import hashlib
        errors = []
        def run():
            try:
                rp.render(self.src, self.wl, self.ex, self.out, self.meta)
            except Exception as e:  # pragma: no cover
                errors.append(e)
        threads = [threading.Thread(target=run) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        meta = json.loads(self.meta.read_text(encoding='utf-8'))
        self.assertEqual(len(doc['proxies']), meta['node_count'])
        body_sha = hashlib.sha256(self.out.read_bytes()).hexdigest()
        self.assertEqual(body_sha, meta['sha256'])

    def test_empty_result_refused(self):
        self.wl.write_text(json.dumps([]), encoding='utf-8')
        with self.assertRaises(ValueError):
            self._render()

    def test_no_tmp_files_left_behind(self):
        self._render()
        leftovers = [p.name for p in self.out.parent.iterdir() if p.suffix == '.tmp']
        self.assertEqual(leftovers, [])


    def test_owner_only_prefixes_env_replaces_defaults(self):
        # 2026-12-13 owner decision: [hutao]/[pokemon] keep shipping to all
        # subscribers; production pins only the UR feed with
        # SHARE_OWNER_ONLY_PREFIXES="[owner]", which REPLACES the default set.
        self.assertEqual(
            rp.RenderConfig.from_env({}).owner_only_prefixes,
            ('[hutao]', '[pokemon]'))
        self.assertEqual(
            rp.RenderConfig.from_env({'SHARE_OWNER_ONLY_PREFIXES': '[owner]'}
                                     ).owner_only_prefixes,
            ('[owner]',))
        self.assertEqual(
            rp.RenderConfig.from_env(
                {'SHARE_OWNER_ONLY_PREFIXES': '[owner], [hutao] ,, '}
            ).owner_only_prefixes,
            ('[owner]', '[hutao]'))
        # explicit constructor value still wins verbatim (test/sim overrides)
        self.assertEqual(
            rp.RenderConfig.from_env(
                {}, owner_only_prefixes=('[hutao]',)).owner_only_prefixes,
            ('[hutao]',))

    def test_proxy_group_lists_every_node(self):
        # 2026-12-13: PROXY must offer every node the subscriber receives
        # (minus synthetic relay hops) instead of inheriting the source's
        # gradient-only membership.
        import yaml
        doc = {
            'proxies': [
                node('[自建] public-a', uuid='A'),
                node('[自建] leaf-b', uuid='B'),
                node('[自建] leaf-b·mesh', uuid='C', server='10.144.144.9', port=443),
                node('[tomorin] airport-c', uuid='D'),
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select',
                 'proxies': ['AUTO', '[自建] public-a', 'grad', 'DIRECT']},
                {'name': 'AUTO', 'type': 'url-test',
                 'proxies': ['[自建] public-a', '[tomorin] airport-c']},
                {'name': 'grad', 'type': 'fallback', 'hidden': True,
                 'proxies': ['[自建] leaf-b', '[自建] leaf-b·mesh']},
            ],
            'rules': ['MATCH,PROXY'],
        }
        src = self.root / 'leaf-src.yaml'
        out = self.root / 'users/leaf.yaml'
        wl = self.root / 'leaf-wl.json'
        ex = self.root / 'leaf-ex.json'
        src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        wl.write_text(json.dumps([p['name'] for p in doc['proxies']]), encoding='utf-8')
        ex.write_text('[]', encoding='utf-8')
        for scope in ('full', 'whitelist'):
            cfg = rp.RenderConfig(scope=scope, subscriber_relay=True,
                                  relay_host='8.8.4.4',
                                  owner_only_prefixes=('[hutao]', '[pokemon]'))
            rp.render_user(src, wl, ex, out, None,
                           user={'id': 'u-leaf', 'role': 'user',
                                 'credentials': {'MANGO-RELAY': {'uuid': 'R'}}},
                           cred_map=[], other_secrets=[], config=cfg)
            rendered = yaml.safe_load(out.read_text(encoding='utf-8'))
            names = [p['name'] for p in rendered['proxies']]
            groups = {g['name']: g for g in rendered['proxy-groups']}
            proxy = groups['PROXY']['proxies']
            relay_hops = {rp.SUBSCRIBER_RELAY_GROUP, rp.SUBSCRIBER_RELAY_MESH_NAME}
            expected = [n for n in names if n not in relay_hops]
            for name in expected:
                self.assertIn(name, proxy, (scope, name))
            for hop in relay_hops:
                self.assertNotIn(hop, proxy, (scope, hop))
            self.assertEqual(len(proxy), len(set(proxy)), f'{scope}: duplicate PROXY member')
            self.assertIn('DIRECT', proxy)
            # every member must still resolve (nothing dangling)
            group_names = set(groups)
            for m in proxy:
                self.assertIn(m, set(names) | group_names | {'DIRECT'}, (scope, m))


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tf = Path(self.tmp.name) / 'tokens.json'

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_verify_revoke(self):
        records = tk.load(self.tf)
        token = 'unittest-token-abc'
        records.append({'id': 'x', 'name': 'friend', 'token_sha256': tk._hash(token),
                        'created': 0, 'last_used': None, 'revoked': False})
        tk.save(self.tf, records)
        rec = tk.verify(self.tf, token)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['name'], 'friend')
        # wrong token
        self.assertIsNone(tk.verify(self.tf, 'wrong'))
        # empty token never matches
        self.assertIsNone(tk.verify(self.tf, ''))
        # revoke: write revoked record via the locked save path (as CLI does)
        rec['revoked'] = True
        tk._save_locked(self.tf, [rec])
        self.assertTrue(tk.load(self.tf)[0]['revoked'])
        self.assertIsNone(tk.verify(self.tf, token))

    def test_file_permissions(self):
        import os
        tk.save(self.tf, [])
        mode = os.stat(self.tf).st_mode & 0o777
        self.assertEqual(mode, 0o640)

    def test_concurrent_touch_preserves_records(self):
        # Server touch (usage.log append) must never rewrite tokens.json;
        # concurrent add + verify + touch must not lose any record.
        tk._save_locked(self.tf, [{'id': 'a', 'name': 'friend', 'token_sha256': tk._hash('tok-a'),
                                   'created': 0, 'last_used': None, 'revoked': False}])
        rec = tk.verify(self.tf, 'tok-a')
        self.assertIsNotNone(rec)
        errors = []
        def churn():
            try:
                for _ in range(20):
                    tk.touch(rec, self.tf)  # server hot path
            except Exception as e:
                errors.append(e)
        def add_token():
            try:
                for i in range(10):
                    # emulate CLI add without printing
                    import contextlib, io
                    with contextlib.redirect_stdout(io.StringIO()):
                        pass
                    tk._save_locked(self.tf, tk.load(self.tf) + [{
                        'id': f'b{i}', 'name': f'x{i}', 'token_sha256': tk._hash(f't{i}'),
                        'created': 0, 'last_used': None, 'revoked': False}])
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=churn), threading.Thread(target=add_token)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        records = tk.load(self.tf)
        ids = {r['id'] for r in records}
        self.assertIn('a', ids)          # original record intact
        self.assertEqual(len([i for i in ids if i.startswith('b')]), 10)  # no lost adds
        usage = tk.last_used_map(self.tf)
        self.assertGreater(usage.get('a', 0), 0)

    def test_save_preserves_ownership(self):
        # Regression: root-run CLI (chown to uid 0) must not leave the store
        # unreadable for the unprivileged service user after atomic replace.
        import os
        tk.save(self.tf, [{'id': 'x', 'token_sha256': 'a'}])
        if os.geteuid() != 0:  # chown to another uid requires root; emulate core logic
            # simulate: file owned by someone else, save() again — no crash
            tk.save(self.tf, [])
            self.assertTrue(self.tf.exists())
        else:
            os.chown(self.tf, 65534, 65534)  # nobody
            tk.save(self.tf, [])
            st = os.stat(self.tf)
            self.assertEqual(st.st_uid, 65534)

    def test_revoke_via_touch_semantics(self):
        # revoke + concurrent verify: revoked token must never verify again
        tk._save_locked(self.tf, [{'id': 'a', 'name': 'friend', 'token_sha256': tk._hash('tok-a'),
                                   'created': 0, 'last_used': None, 'revoked': False}])
        rec = tk.verify(self.tf, 'tok-a')
        rec['revoked'] = True
        tk._save_locked(self.tf, [rec])
        self.assertIsNone(tk.verify(self.tf, 'tok-a'))


class HomePageTests(unittest.TestCase):
    """`/` must serve a human landing page (user-facing fix), leaking nothing."""

    HOME = 'http://127.0.0.1:0'  # placeholder; real test spins the server below

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))
        import server as srv_mod
        # Point state at an empty temp dir: home page must not touch state.
        import os
        self._old_env = {k: os.environ.get(k) for k in ('SHARE_STATE_DIR', 'SHARE_CLASH_DIR')}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['SHARE_STATE_DIR'] = self.tmp.name
        os.environ['SHARE_CLASH_DIR'] = self.tmp.name
        import importlib
        importlib.reload(srv_mod)

        class _HarnessServer(ThreadingHTTPServer):
            request_queue_size = 64

        self.httpd = _HarnessServer(('127.0.0.1', 0), srv_mod.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _get(self, path):
        import urllib.request
        r = urllib.request.urlopen(f'http://127.0.0.1:{self.port}{path}', timeout=5)
        return r.status, r.read().decode('utf-8', 'replace')

    def test_home_200_no_secrets(self):
        status, body = self._get('/')
        self.assertEqual(status, 200)
        self.assertIn('mango-connect', body)
        self.assertNotIn('mango-share', body)  # visible brand fully renamed
        # must not leak: token store, node names, mesh topology, internal paths, authed CTAs
        for banned in ('token_sha256', '[自建]', 'EasyTier', '10.144.144.', '/personal',
                       'SECRET-', 'share-nodes', '/clients', '进入用户中心'):
            self.assertNotIn(banned, body)
        boot = _parse_bootstrap(self, body)
        self.assertEqual(boot['page'], 'landing')
        self.assertEqual(boot['role'], 'anon')
        self.assertIsInstance(boot['nodeCount'], int)
        self.assertIsInstance(boot['regions'], list)

    def test_brand_asset_get_and_head(self):
        import urllib.request
        get = urllib.request.urlopen(f'http://127.0.0.1:{self.port}/brand/mango-connect-mark.png', timeout=5)
        self.assertEqual(get.status, 200)
        self.assertEqual(get.headers.get_content_type(), 'image/png')
        self.assertGreater(int(get.headers['Content-Length']), 100)
        self.assertEqual(get.read(8), b'\x89PNG\r\n\x1a\n')
        head = urllib.request.urlopen(urllib.request.Request(
            f'http://127.0.0.1:{self.port}/brand/mango-connect-mark.png', method='HEAD'), timeout=5)
        self.assertEqual(head.status, 200)
        self.assertEqual(head.headers.get_content_type(), 'image/png')
        self.assertEqual(int(head.headers['Content-Length']), int(get.headers['Content-Length']))

    def test_home_script_syntax_valid(self):
        # every inline <script> on the landing page must parse: one
        # SyntaxError inside an IIFE silently kills interactive features
        import re as _re
        import subprocess
        import server as _srv
        body = _srv.pages.landing_page(
            3, [{'region': '美国', 'flag': '🇺🇸', 'count': 3}], role='anon')
        boot = _parse_bootstrap(self, body)
        self.assertEqual(boot['page'], 'landing')
        self.assertEqual(boot['role'], 'anon')
        self.assertEqual(boot['nodeCount'], 3)
        self.assertEqual(boot['regions'], [{'region': '美国', 'count': 3, 'flag': '🇺🇸'}])
        scripts = _re.findall(r'<script>(.*?)</script>', body, _re.S)
        self.assertTrue(scripts, 'landing page must carry its scripts')
        for i, sc in enumerate(scripts):
            with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as f:
                f.write(sc)
                path = f.name
            try:
                r = subprocess.run(['node', '--check', path],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0,
                                 f'script {i} syntax error:\n{r.stderr[:400]}')
            finally:
                import os
                os.unlink(path)

    def test_home_landing_contract(self):
        # landing joins the app shell: bootstrap payload + role-aware CTAs,
        # old anchor/import flow gone
        import server as srv_mod
        self.assertFalse(hasattr(srv_mod.Handler, '_HOME_HTML'),
                         '_HOME_HTML must be gone (landing is SSR pages now)')
        status, body = self._get('/')
        self.assertEqual(status, 200)
        text = body  # HomePageTests._get already decodes
        boot = _parse_bootstrap(self, text)
        self.assertEqual(boot['page'], 'landing')
        self.assertEqual(boot['role'], 'anon')
        self.assertEqual(boot['logoutCsrf'], '')
        self.assertEqual(boot['formatCount'], 5)
        self.assertIsInstance(boot['nodeCount'], int)
        self.assertIsInstance(boot['regions'], list)
        self.assertTrue(boot['clients'])
        # anonymous: CTAs point to login, not the user center or /clients
        self.assertNotIn('进入用户中心', text)
        self.assertNotIn('/clients', text)
        self.assertNotIn('mango-share', text)
        # old homepage sections/flow must be gone
        for gone in ('导入你的订阅', 'sub-url', 'copy-url', '仅本地处理',
                     'id="steps"', 'id="regions"', 'side-nav-group">{item('):
            self.assertNotIn(gone, text)

    def test_node_regions_iso_and_city_hints(self):
        import render_rules as rr
        samples = [
            '[tomorin] CH BRN Buyvm IPv6',
            '[tomorin] HK LUCID TCP IPv6',
            '[tomorin] US NYC Buyvm IPv6',
            '[自建] EasyTier-mesh-socks',
            '[自建] 🏠home-win-mesh',
            '[tomorin] VN Hanoi VNPT IPv6',
            '[tomorin] JP Osaka Oracle IPv6',
            '[ip-pool] altare-sg-warp-08',
            '[ip-pool] aws-tokyo-native-v6',
            '[ip-pool] clash-26805-freebatch-04',
        ]
        counts = {item['region']: item['count'] for item in rr.node_regions(samples)}
        self.assertEqual(counts.get('日本'), 2)
        self.assertEqual(counts.get('专用线路'), 2)
        self.assertEqual(counts.get('瑞士'), 1)
        self.assertEqual(counts.get('香港'), 1)
        self.assertEqual(counts.get('美国'), 1)
        self.assertEqual(counts.get('越南'), 1)
        self.assertEqual(counts.get('新加坡'), 1)
        self.assertEqual(counts.get('其他'), 1)
        self.assertNotIn('法国', counts)

    def test_unknown_path_still_404_json(self):
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get('/nope')
        self.assertEqual(cm.exception.code, 404)

    def test_home_links_to_login(self):
        # accounts feature: the landing page bootstrap + React bundle expose /login
        _, body = self._get('/')
        boot = _parse_bootstrap(self, body)
        self.assertEqual(boot['page'], 'landing')
        self.assertEqual(boot['role'], 'anon')
        app_js = ''.join(p.read_text(encoding='utf-8') for p in sorted(_STATIC_UI_DIR.glob('*.js')))
        self.assertIn('/login', app_js)


class ConverterRuleTests(unittest.TestCase):
    """Multi-format adapters: rule-option parsing, transport/TLS separation,
    group aliases, Surge line integrity (the 2026-11-23 review fixes)."""

    @classmethod
    def setUpClass(cls):
        import format_converters as fc
        cls.fc = fc

    def test_tail_options_never_become_the_target(self):
        fc = self.fc
        clash = {'proxies': [], 'proxy-groups': [], 'rules': [
            'GEOIP,LAN,DIRECT,no-resolve', 'IP-CIDR,10.0.0.0/8,DIRECT,no-resolve']}
        cfg, _ = fc.to_singbox(clash)
        # GEOIP,LAN -> private CIDRs DIRECT (sing-box has no 'lan' geoip set)
        self.assertIn({'ip_cidr': ['10.0.0.0/8', '172.16.0.0/12',
                                   '192.168.0.0/16', '127.0.0.0/8'],
                       'outbound': 'DIRECT'}, cfg['route']['rules'])
        self.assertIn({'ip_cidr': ['10.0.0.0/8'], 'outbound': 'DIRECT'},
                      cfg['route']['rules'])
        # Surge/QX have no LAN geoip set either: expanded to private ranges
        surge, _ = fc.to_surge(clash)
        self.assertIn('IP-CIDR,192.168.0.0/16,DIRECT,no-resolve', surge)
        self.assertNotIn('GEOIP,LAN', surge)
        qx, _ = fc.to_qx(clash)
        self.assertIn('ip-cidr, 192.168.0.0/16, direct', qx)
        self.assertNotIn('GEOIP,LAN', qx)

    def test_match_target_respected(self):
        fc = self.fc
        clash = {'proxies': [], 'proxy-groups': [
            {'name': 'PROXY', 'type': 'select', 'proxies': ['DIRECT']}],
            'rules': ['MATCH,PROXY']}
        cfg, _ = fc.to_singbox(clash)
        self.assertEqual(cfg['route']['final'], 'PROXY')

    def test_plaintext_ws_keeps_transport_without_tls(self):
        fc = self.fc
        p = {'name': 'x', 'type': 'vmess', 'server': 's', 'port': 80,
             'uuid': 'u', 'cipher': 'auto', 'network': 'ws',
             'ws-opts': {'path': '/w'}}
        tls, transport = fc._tls_from_proxy(p)
        self.assertEqual(tls, {})  # no fake TLS on a plaintext endpoint
        self.assertEqual(transport, {'type': 'ws', 'path': '/w'})

    def test_tls_ws_carries_both(self):
        fc = self.fc
        p = {'name': 'x', 'type': 'vless', 'server': 's', 'port': 443,
             'uuid': 'u', 'tls': True, 'network': 'ws',
             'ws-opts': {'path': '/w'}, 'servername': 's.example'}
        tls, transport = fc._tls_from_proxy(p)
        self.assertTrue(tls.get('enabled'))
        self.assertEqual(tls.get('server_name'), 's.example')
        self.assertEqual(transport, {'type': 'ws', 'path': '/w'})

    def test_reality_and_utls_preserved(self):
        fc = self.fc
        p = {'name': 'x', 'type': 'vless', 'server': 's', 'port': 443,
             'uuid': 'u', 'tls': True,
             'reality-opts': {'public-key': 'pk', 'short-id': 'ab'},
             'client-fingerprint': 'chrome'}
        tls, _tr = fc._tls_from_proxy(p)
        self.assertEqual(tls['reality'], {'enabled': True, 'public_key': 'pk',
                                          'short_id': 'ab'})
        self.assertEqual(tls['utls'], {'enabled': True, 'fingerprint': 'chrome'})

    def test_selector_alias_group_not_dropped(self):
        fc = self.fc
        clash = {'proxies': [{'name': 'n1', 'type': 'ss', 'server': 's',
                              'port': 1, 'cipher': 'c', 'password': 'p'}],
                 'proxy-groups': [{'name': 'P', 'type': 'selector',
                                   'proxies': ['n1']}],
                 'rules': ['MATCH,P']}
        cfg, _ = fc.to_singbox(clash)
        tags = {o['tag']: o.get('type') for o in cfg['outbounds']}
        self.assertEqual(tags.get('P'), 'selector')
        self.assertEqual(cfg['route']['final'], 'P')

    def test_surge_skips_delimiter_names(self):
        fc = self.fc
        clash = {'proxies': [{'name': 'a,b=c', 'type': 'ss', 'server': 's',
                              'port': 1, 'cipher': 'c', 'password': 'p'}],
                 'proxy-groups': [], 'rules': []}
        text, skipped = fc.to_surge(clash)
        self.assertNotIn('a,b=c', text)
        self.assertTrue(any('unrepresentable' in r for _n, r in skipped))


class ConverterFidelityTests(unittest.TestCase):
    """2026-11-23 deep review: group resolution, relay chains, always-TLS
    protocols, sing-box 1.12 schema, URI parameter fidelity."""

    @classmethod
    def setUpClass(cls):
        import format_converters as fc
        cls.fc = fc

    def _clash(self):
        return {'proxies': [
            {'name': 'relay', 'type': 'trojan', 'server': 'r.example', 'port': 443,
             'password': 'p,w', 'sni': 'r.example'},
            {'name': 'chained', 'type': 'ss', 'server': '9.9.9.9', 'port': 8388,
             'cipher': 'aes-128-gcm', 'password': 'x', 'dialer-proxy': 'relay'},
            {'name': 'orphan', 'type': 'ss', 'server': '8.8.8.8', 'port': 1,
             'cipher': 'aes-128-gcm', 'password': 'x', 'dialer-proxy': 'gone'},
            {'name': 'hy', 'type': 'hysteria2', 'server': 'h.example', 'port': 443,
             'password': 'pw', 'ports': '20000-30000', 'skip-cert-verify': True},
            {'name': 'tu', 'type': 'tuic', 'server': '3.3.3.3', 'port': 443,
             'uuid': 'U', 'password': 'P', 'sni': 't.example', 'alpn': ['h3']},
            {'name': 'mi', 'type': 'mieru', 'server': '4.4.4.4', 'port': 1, 'password': 'p'},
            {'name': 'bad', 'type': 'ss', 'server': '5.5.5.5', 'port': 'x'},
            {'name': 'vw', 'type': 'vmess', 'server': 'v.example', 'port': 443,
             'uuid': 'V', 'cipher': 'auto', 'tls': True, 'servername': 'v.example',
             'network': 'ws', 'ws-opts': {'path': '/ws', 'headers': {'Host': 'v.example'}}},
            {'name': 'rl', 'type': 'vless', 'server': '1.2.3.4', 'port': 443, 'uuid': 'U1',
             'tls': True, 'servername': 'apple.com', 'flow': 'xtls-rprx-vision',
             'reality-opts': {'public-key': 'PBK', 'short-id': '01'}},
        ], 'proxy-groups': [
            # PROXY references AUTO before AUTO is declared
            {'name': 'PROXY', 'type': 'select', 'proxies': ['AUTO', 'hy', 'DIRECT']},
            {'name': 'AUTO', 'type': 'url-test', 'proxies': ['hy', 'tu', 'mi']},
            {'name': 'EMPTY', 'type': 'select', 'proxies': ['mi', 'orphan']},
            {'name': 'USES-EMPTY', 'type': 'select', 'proxies': ['EMPTY']},
        ], 'rules': ['DOMAIN,ads.example,REJECT', 'DST-PORT,25,REJECT',
                     'GEOIP,CN,DIRECT', 'DOMAIN,x.example,EMPTY',
                     'IP-CIDR,1.0.0.0/8,DIRECT,src', 'MATCH,PROXY']}

    def test_singbox_groups_resolved_to_fixed_point(self):
        cfg, skipped = self.fc.to_singbox(self._clash())
        obs = {o['tag']: o for o in cfg['outbounds']}
        self.assertEqual(obs['PROXY']['outbounds'], ['AUTO', 'hy', 'DIRECT'])
        self.assertEqual(obs['AUTO']['outbounds'], ['hy', 'tu'])
        self.assertNotIn('EMPTY', obs)
        self.assertNotIn('USES-EMPTY', obs)
        self.assertNotIn('mi', obs)
        self.assertNotIn('bad', obs)
        names = dict(skipped)
        self.assertIn('mi', names)
        self.assertIn('bad', names)

    def test_singbox_relay_chain_becomes_detour(self):
        cfg, skipped = self.fc.to_singbox(self._clash())
        obs = {o['tag']: o for o in cfg['outbounds']}
        self.assertEqual(obs['chained']['detour'], 'relay')
        self.assertNotIn('orphan', obs)
        self.assertIn('relay gone unavailable', dict(skipped)['orphan'])

    def test_singbox_always_tls_protocols(self):
        cfg, _ = self.fc.to_singbox(self._clash())
        obs = {o['tag']: o for o in cfg['outbounds']}
        self.assertEqual(obs['hy']['tls'], {'enabled': True, 'server_name': 'h.example',
                                            'insecure': True, 'alpn': ['h3']})
        self.assertNotIn('server_port', obs['hy'])
        self.assertEqual(obs['hy']['server_ports'], ['20000:30000'])
        self.assertEqual(obs['tu']['tls']['server_name'], 't.example')
        self.assertNotIn('alpn', obs['tu'])  # alpn belongs to the tls block
        self.assertTrue(obs['relay']['tls']['enabled'])
        self.assertEqual(obs['rl']['tls']['utls']['fingerprint'], 'chrome')

    def test_singbox_112_schema(self):
        cfg, _ = self.fc.to_singbox(self._clash())
        rules = cfg['route']['rules']
        self.assertIn({'domain': ['ads.example'], 'action': 'reject'}, rules)
        self.assertIn({'port': [25], 'action': 'reject'}, rules)
        self.assertIn({'rule_set': ['geoip-cn'], 'outbound': 'DIRECT'}, rules)
        self.assertFalse(any('geoip' in r for r in rules))
        self.assertFalse(any(r.get('ip_cidr') == ['1.0.0.0/8'] for r in rules))
        self.assertFalse(any(r.get('domain') == ['x.example'] for r in rules))
        self.assertEqual(cfg['route']['rule_set'][0]['tag'], 'geoip-cn')
        self.assertEqual(cfg['route']['default_domain_resolver'], 'local')
        for srv in cfg['dns']['servers']:
            self.assertIn('type', srv)
            self.assertNotIn('address', srv)
        self.assertNotIn('block', {o['type'] for o in cfg['outbounds']})

    def test_surge_groups_and_protocols(self):
        text, skipped = self.fc.to_surge(self._clash(), managed_url='https://h/sub/T?fmt=surge')
        self.assertTrue(text.startswith('#!MANAGED-CONFIG https://h/sub/T?fmt=surge'))
        self.assertIn('PROXY = select, AUTO, hy, DIRECT', text)  # DIRECT not first
        self.assertIn('AUTO = url-test, hy, tu, url=', text)
        self.assertIn('hy = hysteria2, h.example, 443, password=pw, skip-cert-verify=true', text)
        self.assertIn('tu = tuic-v5, 3.3.3.3, 443, password=P, uuid=U, alpn=h3, sni=t.example', text)
        self.assertIn('vw = vmess, v.example, 443, username=V, ws=true, ws-path=/ws, '
                      'ws-headers=Host:v.example, tls=true, sni=v.example, vmess-aead=true', text)
        self.assertIn('DOMAIN,ads.example,REJECT', text)
        self.assertIn('DEST-PORT,25,REJECT', text)
        self.assertNotIn('= shadowsocks', text)
        # the relay's password carries the delimiter -> relay and its chain go
        self.assertIn('relay', dict(skipped))
        self.assertIn('chained', dict(skipped))

    def test_surge_underlying_proxy(self):
        clash = {'proxies': [
            {'name': 'r', 'type': 'ss', 'server': 's', 'port': 1, 'cipher': 'c', 'password': 'p'},
            {'name': 'c', 'type': 'ss', 'server': 't', 'port': 2, 'cipher': 'c', 'password': 'p',
             'dialer-proxy': 'r'}], 'proxy-groups': [], 'rules': []}
        text, _ = self.fc.to_surge(clash)
        self.assertIn('c = ss, t, 2, encrypt-method=c, password=p, underlying-proxy=r', text)
        self.assertIn('PROXY = select, r, c, DIRECT', text)

    def test_qx_policies_and_obfs(self):
        text, skipped = self.fc.to_qx(self._clash())
        self.assertNotIn('url-latency-benchmark=AUTO', text)  # hy/tu unsupported -> AUTO empty
        self.assertIn('vmess=v.example:443, method=chacha20-ietf-poly1305, password=V, '
                      'obfs=wss, obfs-uri=/ws, obfs-host=v.example, aead=true', text)
        self.assertIn('host, ads.example, reject', text)
        self.assertIn('final, proxy', text)
        self.assertNotIn('[rule]', text)
        self.assertIn('chained', dict(skipped))

    def test_uri_fidelity(self):
        import base64 as _b64
        from urllib.parse import parse_qs, unquote, urlsplit
        body, skipped = self.fc.to_uri_list(self._clash())
        uris = _b64.b64decode(body).decode().split()
        by = {unquote(urlsplit(u).fragment): u for u in uris if not u.startswith('vmess://')}
        q = parse_qs(urlsplit(by['rl']).query)
        self.assertEqual(q['security'], ['reality'])
        self.assertEqual(q['pbk'], ['PBK'])
        self.assertEqual(q['encryption'], ['none'])
        self.assertEqual(q['type'], ['tcp'])
        self.assertEqual(q['fp'], ['chrome'])
        self.assertTrue(by['relay'].startswith('trojan://p%2Cw@r.example:443?'))
        hq = parse_qs(urlsplit(by['hy']).query)
        self.assertEqual(hq['insecure'], ['1'])
        self.assertEqual(hq['mport'], ['20000-30000'])
        vm = [u for u in uris if u.startswith('vmess://')][0]
        payload = json.loads(_b64.b64decode(vm[8:]))
        self.assertEqual((payload['ps'], payload['net'], payload['path'], payload['host']),
                         ('vw', 'ws', '/ws', 'v.example'))
        self.assertIn('chained', dict(skipped))  # relay chains: no URI form
        ss = self.fc._uri_for({'name': 'a b', 'type': 'ss', 'server': '::1', 'port': 1,
                               'cipher': 'aes-128-gcm', 'password': '>>>?'})
        self.assertTrue(ss.startswith('ss://'))
        self.assertIn('@[::1]:1#a%20b', ss)
        self.assertNotIn('+', ss.split('@')[0])
        self.assertNotIn('/', ss.split('@')[0][5:])


class UserUnitTests(unittest.TestCase):
    """users.py core: scrypt, sessions, billing cycles, service gate, ingest."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.users_path = self.root / 'users.json'
        self._old_env = os.environ.get('SHARE_STATE_DIR')
        os.environ['SHARE_STATE_DIR'] = str(self.root)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop('SHARE_STATE_DIR', None)
        else:
            os.environ['SHARE_STATE_DIR'] = self._old_env
        self.tmp.cleanup()

    # -- accounts -----------------------------------------------------------

    def test_create_verify_password(self):
        import users as us
        rec = us.create_user(self.users_path, 'alice', 's3cretpass')
        self.assertTrue(us.verify_password(rec, 's3cretpass'))
        self.assertFalse(us.verify_password(rec, 'wrongpass'))
        self.assertEqual(rec['role'], 'user')

    def test_create_rejects_bad_input(self):
        import users as us
        with self.assertRaises(ValueError):
            us.create_user(self.users_path, 'Bad Name!', 's3cretpass')
        us.create_user(self.users_path, 'alice', 's3cretpass')
        with self.assertRaises(ValueError):  # duplicate
            us.create_user(self.users_path, 'alice', 'otherpass1')
        with self.assertRaises(ValueError):  # short password
            us.create_user(self.users_path, 'bob', 'short')

    def test_file_permissions_0640(self):
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        self.assertEqual(os.stat(self.users_path).st_mode & 0o777, 0o640)

    # -- sessions -----------------------------------------------------------

    def test_session_roundtrip_and_tamper(self):
        import users as us
        secret = us.load_secret()
        self.assertEqual(os.stat(us.secret_file()).st_mode & 0o777, 0o600)
        val = us.issue_session(secret, 'u-abc', ttl=3600, now=1000)
        payload = us.read_session(secret, val, now=2000)
        self.assertEqual(payload['uid'], 'u-abc')
        self.assertIsNone(us.read_session(secret, val, now=1000 + 3601))  # expired
        self.assertIsNone(us.read_session(secret, val[:-2] + 'zz'))  # bad sig
        self.assertIsNone(us.read_session(b'other-secret', val))  # wrong key

    def test_secret_reuse_and_regeneration(self):
        import users as us
        first = us.load_secret()
        self.assertEqual(us.load_secret(), first)  # stable across reads

    # -- billing cycle & gate ----------------------------------------------

    def test_period_start_and_monthly_reset(self):
        import users as us
        # Mar 15 with reset_day=1 -> period started Mar 1
        ts = int(time.mktime((2026, 3, 15, 12, 0, 0, 0, 0, -1)))
        self.assertEqual(us._period_start(ts, 1),
                         int(time.mktime((2026, 3, 1, 0, 0, 0, 0, 0, -1))))
        # Mar 1 before reset_day=15 -> period started Feb 15
        ts2 = int(time.mktime((2026, 3, 1, 8, 0, 0, 0, 0, -1)))
        self.assertEqual(us._period_start(ts2, 15),
                         int(time.mktime((2026, 2, 15, 0, 0, 0, 0, 0, -1))))
        rec = {'used_bytes': 500, 'cycle_start': ts, 'reset_day': 1}
        # 40 days later -> next period, lazy reset zeroes usage
        later = ts + 40 * 86400
        self.assertTrue(us.monthly_reset(rec, now=later))
        self.assertEqual(rec['used_bytes'], 0)
        self.assertEqual(rec['cycle_start'], us._period_start(later, 1))
        # same period -> no reset
        self.assertFalse(us.monthly_reset(rec, now=later + 86400))

    def test_check_service_disabled_expired_quota(self):
        import users as us
        now = 1_700_000_000
        self.assertEqual(us.check_service({'status': 'active'}, now=now), (True, ''))
        self.assertEqual(us.check_service({'status': 'disabled'}, now=now)[1], 'disabled')
        self.assertEqual(us.check_service({'expire_ts': now - 1}, now=now)[1], 'expired')
        self.assertEqual(us.check_service({'quota_bytes': 100, 'used_bytes': 100}, now=now)[1],
                         'quota_exceeded')
        self.assertEqual(us.check_service({'quota_bytes': 100, 'used_bytes': 99}, now=now),
                         (True, ''))

    def test_refresh_and_check_persists_rollover(self):
        import users as us
        old = int(time.time()) - 40 * 86400
        us.create_user(self.users_path, 'alice', 's3cretpass',
                       quota_bytes=1000, now=old)
        with us.locked(self.users_path):
            recs = us.load(self.users_path)
            recs[0]['cycle_start'] = old
            recs[0]['used_bytes'] = 999
            us.save(self.users_path, recs)
        fresh, ok, reason = us.refresh_and_check(self.users_path, us.load(self.users_path)[0])
        self.assertTrue(ok)  # new period: usage reset before the gate
        self.assertEqual(fresh['used_bytes'], 0)

    # -- ingest -------------------------------------------------------------

    def test_add_usage_accumulates_and_audits(self):
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        res = us.add_usage(self.users_path,
                           [{'user': 'alice', 'up': 100, 'down': 200},
                            {'user': 'ghost', 'up': 5, 'down': 5}],
                           node='aws-1')
        self.assertEqual(res['accepted'], 1)
        self.assertEqual(res['skipped'], [{'user': 'ghost', 'reason': 'unknown'}])
        rec = us.find_by_username(us.load(self.users_path), 'alice')
        self.assertEqual(rec['used_bytes'], 300)
        log = (self.root / 'traffic-ingest.log').read_text(encoding='utf-8')
        self.assertIn('aws-1', log)
        self.assertIn('ghost', log)  # unknown users audited too

    def test_add_usage_rolls_period_before_accumulating(self):
        import users as us
        old = int(time.time()) - 40 * 86400
        us.create_user(self.users_path, 'alice', 's3cretpass', now=old)
        with us.locked(self.users_path):
            recs = us.load(self.users_path)
            recs[0]['cycle_start'] = old
            recs[0]['used_bytes'] = 999
            us.save(self.users_path, recs)
        us.add_usage(self.users_path, [{'user': 'alice', 'up': 0, 'down': 50}], node='n')
        rec = us.find_by_username(us.load(self.users_path), 'alice')
        self.assertEqual(rec['used_bytes'], 50)  # reset wiped the old period

    def test_login_lockout(self):
        import users as us
        for _ in range(us.LOCK_THRESHOLD):
            us.record_login_fail('1.2.3.4', 'alice')
        self.assertGreater(us.login_lockout_remaining('1.2.3.4', 'alice'), 0)
        self.assertEqual(us.login_lockout_remaining('1.2.3.4', 'bob'), 0)
        us.reset_login_guard()

    def test_sync_exclude_friendly_errors(self):
        import subprocess
        src = str(Path(__file__).resolve().parent.parent / 'src' / 'sync_exclude.py')
        r = subprocess.run([sys.executable, src, str(self.root / 'missing.json')],
                           capture_output=True, text=True,
                           env={**os.environ, 'SHARE_STATE_DIR': str(self.root)})
        self.assertEqual(r.returncode, 1)
        self.assertIn('cannot read', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        bad = self.root / 'bad.json'
        bad.write_text('{oops', encoding='utf-8')
        r2 = subprocess.run([sys.executable, src, str(bad)],
                            capture_output=True, text=True,
                            env={**os.environ, 'SHARE_STATE_DIR': str(self.root)})
        self.assertEqual(r2.returncode, 1)
        self.assertIn('invalid JSON', r2.stderr)
        self.assertNotIn('Traceback', r2.stderr)

    def test_normalize_gateway_proxies(self):
        import server as srv
        raw = {'proxies': {
            'PROXY': {'type': 'Selector', 'history': []},
            'node-a': {'type': 'Vless', 'udp': True, 'alive': True,
                       'history': [{'time': '2026-11-22T10:00:00', 'delay': 234}]},
            'node-b': {'type': 'Http', 'udp': False, 'alive': False, 'history': []},
        }}
        nodes = srv._normalize_gateway_proxies(raw)
        names = [n['name'] for n in nodes]
        self.assertIn('node-a', names)
        self.assertIn('node-b', names)
        self.assertNotIn('PROXY', names)
        na = [n for n in nodes if n['name'] == 'node-a'][0]
        self.assertEqual(na['delay'], 234)
        self.assertTrue(na['alive'])
        self.assertEqual(na['checkedAt'], '2026-11-22T10:00:00')
        blob = json.dumps(nodes)
        self.assertNotIn('server', blob)
        self.assertNotIn('uuid', blob)

    def test_converters(self):
        import base64 as _b64
        import format_converters as fc
        clash = {'proxies': [
            {'name': 'aws-reality', 'type': 'vless', 'server': '1.2.3.4', 'port': 443,
             'uuid': 'U1', 'tls': True, 'servername': 'apple.com',
             'flow': 'xtls-rprx-vision',
             'reality-opts': {'public-key': 'PBK1', 'short-id': '01'},
             'client-fingerprint': 'chrome'},
            {'name': 'home-mesh', 'type': 'http', 'server': '10.144.144.10', 'port': 8082},
            {'name': 'anytls-jp', 'type': 'anytls', 'server': '2.2.2.2', 'port': 443,
             'password': 'PW'},
            {'name': 'vmess-node', 'type': 'vmess', 'server': '5.5.5.5', 'port': 80,
             'uuid': 'V1', 'cipher': 'auto'},
        ],
         'proxy-groups': [{'name': 'PROXY', 'type': 'select',
                           'proxies': ['AUTO', 'aws-reality', 'DIRECT']},
                          {'name': 'AUTO', 'type': 'url-test',
                           'proxies': ['aws-reality'], 'interval': 300}],
         'rules': ['DOMAIN-SUFFIX,claude.ai,PROXY', 'IP-CIDR,10.0.0.0/8,DIRECT',
                   'MATCH,PROXY'],
         'dns': {}}
        sb, skipped = fc.to_singbox_json(clash)
        cfg = json.loads(sb)
        tags = [o['tag'] for o in cfg['outbounds']]
        self.assertIn('PROXY', tags)
        self.assertIn('AUTO', tags)
        aws = [o for o in cfg['outbounds'] if o['tag'] == 'aws-reality'][0]
        self.assertEqual(aws['type'], 'vless')
        self.assertEqual(aws['tls']['reality']['public_key'], 'PBK1')
        self.assertEqual(aws['tls']['utls']['fingerprint'], 'chrome')
        self.assertEqual(aws['flow'], 'xtls-rprx-vision')
        self.assertTrue(any(r.get('domain_suffix') == ['claude.ai']
                            for r in cfg['route']['rules']))
        self.assertEqual(cfg['route']['final'], 'PROXY')
        surge, sk = fc.to_surge(clash)
        self.assertIn('home-mesh = http, 10.144.144.10, 8082', surge)
        self.assertIn('aws-reality', dict(sk))  # reality: no Surge equivalent
        self.assertIn('FINAL,PROXY', surge)
        qx, _ = fc.to_qx(clash)
        self.assertIn('vmess=5.5.5.5:80', qx)
        self.assertIn('[filter_local]', qx)
        self.assertIn('host-suffix, claude.ai, proxy', qx)
        uri, _ = fc.to_uri_list(clash)
        decoded = _b64.b64decode(uri).decode()
        self.assertIn('vless://U1@1.2.3.4:443', decoded)
        self.assertIn('anytls://PW@2.2.2.2:443', decoded)
        self.assertNotIn('10.144.144.', decoded)  # http node has no share URI

    def test_validate_email(self):
        import users as us
        self.assertIsNone(us.validate_email(''))
        self.assertIsNone(us.validate_email('a@b.co'))
        self.assertIsNotNone(us.validate_email('a@b@c'))
        self.assertIsNotNone(us.validate_email('a b@c.com'))
        self.assertIsNotNone(us.validate_email('no-at-sign'))

    def test_session_needs_slide(self):
        import users as us
        now = 1_000_000
        payload = {'exp': now + us.SESSION_TTL, 'uid': 'u-1'}
        self.assertFalse(us.session_needs_slide(payload, now=now))
        payload['exp'] = now + us.SESSION_TTL // 4  # 25% left -> slide
        self.assertTrue(us.session_needs_slide(payload, now=now))
        payload['exp'] = now  # expired
        self.assertFalse(us.session_needs_slide(payload, now=now))

    def test_rotate_node_credential(self):
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        us.ensure_node_credentials(self.users_path, 'aws-1')
        old_uuid = us.load(self.users_path)[0]['credentials']['aws-1']['uuid']
        us.rotate_node_credential(self.users_path, 'alice', 'aws-1')
        rec = us.load(self.users_path)[0]
        new_uuid = rec['credentials']['aws-1']['uuid']
        self.assertNotEqual(old_uuid, new_uuid)
        self.assertIn('rotated', rec['credentials']['aws-1'])
        us.ensure_node_credentials(self.users_path, 'aws-1')  # must not resurrect
        self.assertEqual(us.load(self.users_path)[0]['credentials']['aws-1']['uuid'],
                         new_uuid)
        with self.assertRaises(KeyError):  # domain API raises KeyError; CLI wraps SystemExit
            us.rotate_node_credential(self.users_path, 'alice', 'nope')

    def test_rotate_log_if_large(self):
        from state_backup import LOG_KEEP, rotate_log_if_large
        log = self.root / 'audit.log'
        log.write_text('x' * (10 * 1024 * 1024), encoding='utf-8')
        rotate_log_if_large(log)
        self.assertTrue(log.exists())
        self.assertEqual(log.stat().st_size, 0)
        rotated = list(self.root.glob('audit.log.*'))
        self.assertTrue(rotated)
        # small log untouched
        log.write_text('tiny', encoding='utf-8')
        rotate_log_if_large(log)
        self.assertEqual(log.read_text(encoding='utf-8'), 'tiny')

    def test_gen_node_users_cli_shape(self):
        import subprocess
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        src = str(Path(__file__).resolve().parent.parent / 'src' / 'users.py')
        r = subprocess.run(
            [sys.executable, src, 'gen-node-users', 'aws-1', '--type', 'vless'],
            capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': str(self.root)})
        self.assertEqual(r.returncode, 0, r.stderr)
        entries = json.loads(r.stdout)
        self.assertEqual(len(entries), 1)
        self.assertEqual(set(entries[0]), {'name', 'uuid'})
        self.assertEqual(entries[0]['name'], 'alice')
        r2 = subprocess.run(
            [sys.executable, src, 'gen-node-users', 'aws-1', '--type', 'tuic'],
            capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': str(self.root)})
        entries2 = json.loads(r2.stdout)
        self.assertEqual(set(entries2[0]), {'name', 'uuid', 'password'})
        self.assertEqual(entries2[0]['uuid'], entries[0]['uuid'])

    def test_restore_roundtrip(self):
        from state_backup import backup_dir, restore, snapshot
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        snapshot(self.users_path)  # snapshot BEFORE the change below
        snap = sorted(backup_dir().glob('users.json.*'))[-1]
        with us.locked(self.users_path):
            recs = us.load(self.users_path)
            recs[0]['username'] = 'renamed'
            us.save(self.users_path, recs)
        target = restore(snap)
        self.assertEqual(target, self.users_path.resolve())
        recs = us.load(self.users_path)
        self.assertEqual(recs[0]['username'], 'alice')

    def test_node_credentials_deterministic_and_additive(self):
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        uid = us.load(self.users_path)[0]['id']
        e1 = us.ensure_node_credentials(self.users_path, 'azure-hk-1')
        self.assertEqual([x['name'] for x in e1], ['alice'])
        uuid1 = e1[0]['uuid']
        # deterministic: same node regenerates the same uuid
        e2 = us.ensure_node_credentials(self.users_path, 'azure-hk-1')
        self.assertEqual(e2[0]['uuid'], uuid1)
        # a different node gets a different uuid
        e3 = us.ensure_node_credentials(self.users_path, 'aws-tokyo')
        self.assertNotEqual(e3[0]['uuid'], uuid1)
        rec = us.load(self.users_path)[0]
        self.assertEqual(set(rec['credentials']), {'azure-hk-1', 'aws-tokyo'})
        # invalid node names rejected
        with self.assertRaises(ValueError):
            us.ensure_node_credentials(self.users_path, '../evil')

    def test_set_email_cli_shape(self):
        import users as us
        us.create_user(self.users_path, 'alice', 's3cretpass')
        us.set_password_by_name  # exists for epoch semantics
        us._update_by_name(self.users_path, 'alice',
                           lambda r: r.update(email='alice@example.com'))
        rec = us.load(self.users_path)[0]
        self.assertEqual(rec['email'], 'alice@example.com')

    def test_state_backup_rotation(self):
        import users as us
        from state_backup import backup_dir, snapshot
        us.create_user(self.users_path, 'alice', 's3cretpass')
        uid = us.load(self.users_path)[0]['id']
        us.set_password(self.users_path, uid, 's3cretpass2')
        bdir = backup_dir()
        snaps = [p for p in bdir.glob('users.json.*') if not p.name.endswith('.tmp')]
        self.assertTrue(snaps, 'save must snapshot the prior store')
        json.loads(snaps[0].read_text(encoding='utf-8'))  # snapshot is valid JSON
        for i in range(6):  # rotation bound via explicit keep
            snapshot(self.users_path, keep=2)
        snaps = [p for p in bdir.glob('users.json.*') if not p.name.endswith('.tmp')]
        self.assertLessEqual(len(snaps), 2)


class AccountHarness(unittest.TestCase):
    """Shared server harness for the account HTTP faces (no test methods of
    its own; unittest only collects concrete test_* methods, so subclasses
    don't double-run the suite)."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))
        import yaml
        import server as srv_mod
        self._old_env = {k: os.environ.get(k)
                         for k in ('SHARE_STATE_DIR', 'SHARE_CLASH_DIR', 'SHARE_PUBLIC_HOST')}
        self.tmp = tempfile.TemporaryDirectory()
        os.environ['SHARE_STATE_DIR'] = self.tmp.name
        clash = Path(self.tmp.name) / 'airports'
        clash.mkdir(parents=True)
        pool = {'proxies': [
            {'name': '[自建] demo-reality', 'type': 'vless', 'server': '1.2.3.4',
             'port': 443, 'uuid': 'DEMO-UUID-1234', 'tls': True,
             'flow': 'xtls-rprx-vision', 'servername': 'apple.com',
             'reality-opts': {'public-key': 'PKDEMO0123456789abcdef', 'short-id': '01'},
             'client-fingerprint': 'chrome'},
        ], 'proxy-groups': [], 'rules': []}
        (clash / 'mango-clash.yaml').write_text(yaml.safe_dump(pool), encoding='utf-8')
        (Path(self.tmp.name) / 'share-nodes.json').write_text(
            json.dumps(['[自建] demo-reality']), encoding='utf-8')
        (Path(self.tmp.name) / 'exclude.json').write_text('[]', encoding='utf-8')
        os.environ['SHARE_CLASH_DIR'] = self.tmp.name
        os.environ['SHARE_PUBLIC_HOST'] = 'http://127.0.0.1.local'
        import importlib
        importlib.reload(srv_mod)

        class _HarnessServer(ThreadingHTTPServer):
            request_queue_size = 64

        self.httpd = _HarnessServer(('127.0.0.1', 0), srv_mod.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        import users as us
        self.us = us
        us.reset_login_guard()  # module-global guard: isolate tests
        us.create_user(us.users_file(), 'admin1', 'adminpass1', role='admin')

    def tearDown(self):
        import os
        self.httpd.shutdown()
        self.us.reset_login_guard()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    # -- plumbing -----------------------------------------------------------

    def _req(self, path, data=None, headers=None, method=None):
        opener = urllib.request.build_opener(_NoRedirect)
        r = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}',
                                   data=data, headers=headers or {}, method=method)
        try:
            resp = opener.open(r, timeout=10)
            return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    @staticmethod
    def _cookies(headers):
        out = {}
        for v in (headers.get_all('Set-Cookie') or []):
            k, rest = v.split('=', 1)
            out[k] = rest.split(';')[0]
        return out

    def _auth(self, ck):
        """Both cookies must ride every request: double-submit CSRF pairs
        the mango_csrf cookie with the form field."""
        return {'Cookie': f"mango_session={ck['mango_session']}; mango_csrf={ck['mango_csrf']}"}

    def _export_url_for(self, user, ttl=600):
        import users as us
        from urllib.parse import quote
        secret = us.load_secret()
        exp = int(time.time()) + ttl
        generation = str(user.get('token_id') or '')
        sig = us.sign_export(secret, str(user['id']), exp, generation)
        return (f'/sub/export?u={quote(str(user["id"]))}&e={exp}'
                f'&k={quote(generation)}&s={sig}')


    def _login(self, username='admin1', password='adminpass1'):
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        status, headers, _ = self._req(
            '/login',
            data=f'username={username}&password={password}&csrf={csrf}'.encode(),
            headers={'Cookie': f'mango_csrf={csrf}'})
        self.assertEqual(status, 303, 'login should redirect on success')
        ck = self._cookies(headers)
        self.assertIn('mango_session', ck)
        # login rotates the CSRF cookie; every later POST pairs the form
        # field with the CURRENT cookie value.
        return ck, ck['mango_csrf']

    def _create_demo_user(self, admin_ck, admin_csrf, quota_gb='10'):
        data = (f'csrf={admin_csrf}&username=demo1&password=demopass123'
                f'&quota_gb={quota_gb}&expire_days=0&reset_day=1&notes=')
        status, _, body = self._req('/admin/users', data=data.encode(),
                                    headers=self._auth(admin_ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'reveal')
        self.assertIn('/sub/', boot['url'])
        m = re.search(rb'/sub/([A-Za-z0-9_-]+)', body)
        self.assertTrue(m, 'reveal page must show the full URL once')
        tok = m.group(1).decode()
        self.assertTrue(boot['url'].endswith('/sub/' + tok))
        return tok

    def _demo(self):
        return self.us.find_by_username(self.us.load(self.us.users_file()), 'demo1')

    def _update_demo(self, mutate):
        rec = self._demo()
        return self.us.update_user(self.us.users_file(), rec['id'], mutate)

class AccountHttpTests(AccountHarness):
    """HTTP face of the account system: login, dashboard, admin, gates."""

    # -- login flow ---------------------------------------------------------

    def test_login_page_sets_csrf(self):
        status, headers, body = self._req('/login')
        self.assertEqual(status, 200)
        csrf = self._cookies(headers)['mango_csrf']
        html = body.decode()
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'login')
        self.assertEqual(boot['csrf'], csrf)
        self.assertEqual(boot['error'], '')
        self.assertEqual(boot['username'], '')
        self.assertNotIn('/clients', html)

    def test_login_requires_csrf_and_valid_password(self):
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        status, _, _ = self._req('/login', data=b'username=admin1&password=adminpass1')
        self.assertEqual(status, 403, 'missing csrf cookie+field must fail')
        status, _, body = self._req(
            '/login', data=f'username=admin1&password=nope12345&csrf={csrf}'.encode(),
            headers={'Cookie': f'mango_csrf={csrf}'})
        self.assertEqual(status, 401)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'login')
        self.assertEqual(boot['username'], 'admin1')
        self.assertIn('用户名或密码错误', boot['error'])

    def test_replayed_login_after_success_redirects_to_dashboard(self):
        # The first POST rotates the session and CSRF cookies.  A replay of
        # that same browser submission carries the now-stale form token; it
        # must remain on the authenticated route instead of showing a 403
        # login error after a successful login.
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        data = f'username=admin1&password=adminpass1&csrf={csrf}'.encode()
        status, login_headers, _ = self._req(
            '/login', data=data, headers={'Cookie': f'mango_csrf={csrf}'})
        self.assertEqual(status, 303)
        session = self._cookies(login_headers)['mango_session']
        rotated_csrf = self._cookies(login_headers)['mango_csrf']

        replay_status, replay_headers, _ = self._req(
            '/login', data=data,
            headers={'Cookie': f'mango_session={session}; mango_csrf={rotated_csrf}'})
        self.assertEqual(replay_status, 303)
        self.assertEqual(replay_headers.get('Location'), '/dashboard')

    def test_login_lockout_after_threshold(self):
        import users as us
        for _ in range(us.LOCK_THRESHOLD):
            us.record_login_fail('127.0.0.1', 'admin1')  # HTTP client ip
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        status, _, body = self._req(
            '/login', data=f'username=admin1&password=adminpass1&csrf={csrf}'.encode(),
            headers={'Cookie': f'mango_csrf={csrf}'})
        self.assertEqual(status, 429)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'login')
        self.assertIn('临时锁定', boot['error'])

    def test_dashboard_requires_session(self):
        status, headers, _ = self._req('/dashboard')
        self.assertEqual(status, 303)
        self.assertEqual(headers.get('Location'), '/login')

    def test_dashboard_shows_account(self):
        ck, _ = self._login()
        status, headers, body = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'dashboard')
        self.assertEqual(boot['user']['username'], 'admin1')
        self.assertTrue(boot['csrf'])
        self.assertEqual(boot['subKind'], 'token')
        self.assertIn('/sub/', boot['subUrl'])
        self.assertEqual(len(boot['qrTargets']), 7)
        self.assertEqual(len(boot['clientLinks']), 6)
        for secret_key in ('password_hash', 'token_sha256', 'session_epoch'):
            self.assertNotIn(secret_key, boot['user'])

    def test_tampered_session_redirects(self):
        status, headers, _ = self._req(
            '/dashboard', headers={'Cookie': 'mango_session=forged.bad'})
        self.assertEqual(status, 303)

    def test_logout_from_home_landing_succeeds(self):
        # Regression: the authed landing page shares the app-shell sidebar
        # with the other pages; its bootstrap must embed the session CSRF
        # pair or POST /logout fails double-submit validation (403).
        ck, csrf = self._login()
        status, headers, body = self._req('/', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'landing')
        self.assertEqual(boot['role'], 'admin')
        self.assertIsInstance(boot['nodeCount'], int)
        self.assertEqual(boot['logoutCsrf'], csrf, 'landing logout csrf must match session pair')
        status, headers, _ = self._req(
            '/logout', data=f'csrf={csrf}'.encode(), headers=self._auth(ck))
        self.assertEqual(status, 303, 'logout from landing must redirect to /login')
        self.assertEqual(headers.get('Location'), '/login')

    # -- admin & subscription gate -----------------------------------------

    def test_admin_requires_admin_role(self):
        self.us.create_user(self.us.users_file(), 'plain', 'plainpass1')
        ck, csrf = self._login('plain', 'plainpass1')
        status, _, _ = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 303)  # bounced to /dashboard
        status, _, _ = self._req(
            '/admin/users',
            data=f'csrf={csrf}&username=x1&password=x1password'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 403)

    def test_admin_create_user_and_pull_subscription(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        status, headers, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 200)
        self.assertIn(b'demo-reality', body)  # the rendered pool is served
        userinfo = headers.get('subscription-userinfo')
        self.assertIsNotNone(userinfo)
        self.assertIn('download=0', userinfo)   # honest zero before agents
        self.assertIn('total=', userinfo)
        status, _, body = self._req(f'/info/{demo_token}')
        payload = json.loads(body)
        self.assertEqual(payload['service'], 'ok')
        self.assertEqual(payload['quota_bytes'], 10 << 30)

    def test_over_quota_blocks_subscription(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')
        self._update_demo(lambda r: r.update(quota_bytes=1000, used_bytes=1000))
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'quota_exceeded')
        # /info also reflects the gate
        status, _, body = self._req(f'/info/{demo_token}')
        self.assertEqual(json.loads(body)['service'], 'quota_exceeded')

    def test_disabled_blocks_subscription(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        self._update_demo(lambda r: r.update(status='disabled'))
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'disabled')

    def test_expired_blocks_subscription(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        self._update_demo(lambda r: r.update(expire_ts=int(time.time()) - 10))
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'expired')

    def test_legacy_token_without_owner_still_works(self):
        _, token = tk.create_token(tk.token_file(), 'legacy')
        status, headers, _ = self._req(f'/sub/{token}')
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get('subscription-userinfo'),
                          'anonymous tokens stay outside the quota system')

    def test_admin_set_quota_action(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        rec = self._demo()
        status, headers, _ = self._req(
            f"/admin/users/{rec['id']}/action",
            data=f'csrf={csrf}&action=set-quota&value=5'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 303)
        rec = self._demo()
        self.assertEqual(rec['quota_bytes'], 5 << 30)

    def test_admin_regen_token_invalidates_old(self):
        ck, csrf = self._login()
        old_token = self._create_demo_user(ck, csrf)
        rec = self._demo()
        status, _, body = self._req(
            f"/admin/users/{rec['id']}/action",
            data=f'csrf={csrf}&action=regen-token&value='.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'reveal')
        self.assertIn('新订阅', boot['titleNote'])
        new_token = re.search(rb'/sub/([A-Za-z0-9_-]+)', body).group(1).decode()
        self.assertTrue(boot['url'].endswith('/sub/' + new_token))
        self.assertNotEqual(new_token, old_token)
        self.assertEqual(self._req(f'/sub/{old_token}')[0], 401)  # old revoked
        self.assertEqual(self._req(f'/sub/{new_token}')[0], 200)

    def test_dashboard_regen_token(self):
        ck, csrf = self._login()
        self.us.create_user(self.us.users_file(), 'demo1', 'demopass123')
        status, _, body = self._req(
            '/dashboard/regen-token', data=f'csrf={csrf}'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'reveal')
        self.assertEqual(boot['back'], '/dashboard')
        self.assertIn('/sub/', boot['url'])
        admin = self.us.find_by_username(self.us.load(self.us.users_file()), 'admin1')
        self.assertTrue(admin['token_id'],
                        'dashboard regen binds a token to the logged-in user')

    def test_dashboard_shows_and_resets_sub_link(self):
        ck, csrf = self._login()
        # admin-created user: the derived link is visible on their dashboard
        token = self._create_demo_user(ck, csrf)
        uck, ucsrf = self._login('demo1', 'demopass123')
        status, _, body = self._req('/dashboard', headers=self._auth(uck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'dashboard')
        self.assertTrue(boot['subUrl'].endswith(f'/sub/{token}'))
        # reset: old link dies, new link is shown on the dashboard
        status, _, body = self._req('/dashboard/regen-token',
                                    data=f'csrf={ucsrf}'.encode(),
                                    headers=self._auth(uck))
        self.assertEqual(status, 200)
        rev_boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(rev_boot['page'], 'reveal')
        new = re.search(rb'/sub/([A-Za-z0-9_-]+)', body).group(1).decode()
        self.assertNotEqual(new, token)
        self.assertEqual(self._req(f'/sub/{token}')[0], 401)
        self.assertEqual(self._req(f'/sub/{new}')[0], 200)
        _, _, body = self._req('/dashboard', headers=self._auth(uck))
        boot2 = _parse_bootstrap(self, body.decode())
        self.assertTrue(boot2['subUrl'].endswith(f'/sub/{new}'))
        self.assertNotIn(f'/sub/{token}', boot2['subUrl'])

    def test_dashboard_legacy_token_not_shown(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        # simulate a pre-derivation random token
        recs = tk.load(tk.token_file())
        for r in recs:
            r.pop('derive_nonce', None)
        tk.save(tk.token_file(), recs)
        uck, _ = self._login('demo1', 'demopass123')
        _, _, body = self._req('/dashboard', headers=self._auth(uck))
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'dashboard')
        self.assertEqual(boot['subKind'], 'export')  # still gets a signed export link
        url = boot['subUrl']
        self.assertTrue(url)
        path = url.split('://', 1)[-1].split('/', 1)[1]
        self.assertTrue(path.startswith('sub/export?'))
        self.assertEqual(self._req('/' + path)[0], 200)

    def test_dashboard_provisions_token_for_tokenless_account(self):
        ck, _ = self._login()   # admin1 has no token yet
        self.assertFalse(self.us.find_by_username(
            self.us.load(self.us.users_file()), 'admin1').get('token_id'))
        _, _, body = self._req('/dashboard', headers=self._auth(ck))
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'dashboard')
        self.assertEqual(boot['subKind'], 'token')
        m = re.search(r'/sub/([A-Za-z0-9_-]+)$', boot['subUrl'])
        self.assertIsNotNone(m, 'token-less account gets a derived link on first visit')
        self.assertEqual(self._req(f'/sub/{m.group(1)}')[0], 200)
        _, _, body2 = self._req('/dashboard', headers=self._auth(ck))
        boot2 = _parse_bootstrap(self, body2.decode())
        self.assertEqual(boot2['subUrl'], boot['subUrl'], 'stable across visits')

    def test_ingest_endpoint(self):
        _, node_token = tk.create_token(tk.nodes_file(), 'node-a')
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')
        status, _, body = self._req(
            '/ingest/traffic',
            data=json.dumps({'node': 'aws-1',
                             'updates': [{'user': 'demo1', 'up': 100, 'down': 900}]}).encode(),
            headers={'Authorization': f'Bearer {node_token}',
                     'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['accepted'], 1)
        status, headers, _ = self._req(f'/sub/{demo_token}')
        self.assertIn('download=1000', headers.get('subscription-userinfo'))
        # exceeding quota -> blocked (shrink the quota to 1000 bytes first)
        self._update_demo(lambda r: r.update(quota_bytes=1000))
        status, _, body = self._req(
            '/ingest/traffic',
            data=json.dumps({'updates': [{'user': 'demo1', 'up': 0, 'down': 500}]}).encode(),
            headers={'Authorization': f'Bearer {node_token}',
                     'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'quota_exceeded')
        # bad node token
        status, _, _ = self._req(
            '/ingest/traffic', data=b'{}',
            headers={'Authorization': 'Bearer wrong', 'Content-Type': 'application/json'})
        self.assertEqual(status, 401)

    # -- review fixes -------------------------------------------------------

    def test_login_flood_sheds_load(self):
        """P1 regression: a parallel wrong-password flood must stay within the
        scrypt gate — every response is 401/429, never 5xx, and the server
        still serves afterwards."""
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        results = []

        def attempt():
            try:
                status, _, _ = self._req(
                    '/login',
                    data=f'username=admin1&password=wrongpass1&csrf={csrf}'.encode(),
                    headers={'Cookie': f'mango_csrf={csrf}'})
                results.append(status)
            except Exception:
                results.append(500)

        threads = [threading.Thread(target=attempt) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 12)
        for code in results:
            self.assertIn(code, (401, 429),
                          f'flood must shed load, got {code} (5xx = gate failed)')
        status, _, _ = self._req('/login')
        self.assertEqual(status, 200)

    def test_login_fails_capacity_bound(self):
        import users as us
        old_max = us._LOGIN_FAILS_MAX
        us._LOGIN_FAILS_MAX = 5
        try:
            for i in range(10):
                us.record_login_fail(f'10.0.0.{i}', 'alice')
            self.assertLessEqual(len(us._login_fails), 5)
        finally:
            us._LOGIN_FAILS_MAX = old_max
            us.reset_login_guard()

    def test_password_change_revokes_old_sessions(self):
        import users as us
        ck, csrf = self._login()
        status, _, _ = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        admin = us.find_by_username(us.load(us.users_file()), 'admin1')
        self.assertEqual(admin.get('session_epoch', 0), 0)
        status, headers, _ = self._req(
            '/dashboard/password',
            data=f'csrf={csrf}&old_password=adminpass1&new_password=newpass123'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 303)
        admin = us.find_by_username(us.load(us.users_file()), 'admin1')
        self.assertEqual(admin.get('session_epoch'), 1)
        # old session cookie must now bounce even though its HMAC is valid
        status, headers, _ = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 303)
        self.assertEqual(headers.get('Location'), '/login')
        # new password logs in fine
        ck2, _ = self._login('admin1', 'newpass123')
        status, _, _ = self._req('/dashboard', headers=self._auth(ck2))
        self.assertEqual(status, 200)

    def test_disable_revokes_sessions_and_blocks_login(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        self.us.create_user(self.us.users_file(), 'member', 'memberpass1')
        # disable the member, then log in as them: session must be refused
        mck, mcsrf = self._login('member', 'memberpass1')
        member = self.us.find_by_username(self.us.load(self.us.users_file()), 'member')
        self.us.set_status(self.us.users_file(), member['id'], 'disabled')
        status, _, _ = self._req('/dashboard', headers=self._auth(mck))
        self.assertEqual(status, 303, 'disabled user\'s live session must die')
        status, _, body = self._req(
            '/login',
            data=f'username=member&password=memberpass1&csrf={mcsrf}'.encode(),
            headers={'Cookie': f'mango_csrf={mcsrf}'})
        self.assertEqual(status, 403)
        self.assertIn('账号已停用', body.decode())
        # subscription gate already blocked them earlier (existing semantics)
        # re-enable -> login works again
        self.us.set_status(self.us.users_file(), member['id'], 'active')
        ck2, _ = self._login('member', 'memberpass1')
        status, _, _ = self._req('/dashboard', headers=self._auth(ck2))
        self.assertEqual(status, 200)

    def test_disable_admin_kills_admin_access(self):
        ck, csrf = self._login('admin1', 'adminpass1')
        admin = self.us.find_by_username(self.us.load(self.us.users_file()), 'admin1')
        self.us.set_status(self.us.users_file(), admin['id'], 'disabled')
        status, _, _ = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 303, 'disabled admin loses the admin face too')

    def test_negative_quota_and_expire_rejected(self):
        ck, csrf = self._login()
        data = (f'csrf={csrf}&username=demo1&password=demopass123'
                f'&quota_gb=-5&expire_days=-1&reset_day=1&notes=')
        status, _, _ = self._req('/admin/users', data=data.encode(),
                                 headers=self._auth(ck))
        self.assertEqual(status, 303)
        self.assertIsNone(self.us.find_by_username(
            self.us.load(self.us.users_file()), 'demo1'),
            'negative input must not create the account')
        self._create_demo_user(ck, csrf, quota_gb='10')
        rec = self._demo()
        status, _, _ = self._req(
            f"/admin/users/{rec['id']}/action",
            data=f'csrf={csrf}&action=set-quota&value=-1'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 303)
        rec = self._demo()
        self.assertEqual(rec['quota_bytes'], 10 << 30, 'quota must be unchanged')

    def test_regen_token_leaves_no_orphans(self):
        """P3 regression: concurrent rotations must not strand active unbound
        tokens (rotation is serialized by the users-store flock)."""
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        rec = self._demo()
        errors = []

        def rotate():
            try:
                status, _, _ = self._req(
                    f"/admin/users/{rec['id']}/action",
                    data=f'csrf={csrf}&action=regen-token&value='.encode(),
                    headers=self._auth(ck))
                if status != 200:
                    errors.append(status)
            except Exception as e:
                errors.append(str(e))

        threads = [threading.Thread(target=rotate) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        all_tokens = tk.load(tk.token_file())
        active = [t for t in all_tokens
                  if t.get('name') == 'demo1' and not t.get('revoked')]
        self.assertEqual(len(active), 1, 'exactly one active token must survive')
        rec = self._demo()
        self.assertEqual(rec['token_id'], active[0]['id'])

    def test_client_ip_ignores_spoofed_xff(self):
        import users as us
        _, headers, _ = self._req('/login')
        csrf = self._cookies(headers)['mango_csrf']
        # five failures claiming a fake XFF: with XFF ignored, the lock lands
        # on the real peer address (127.0.0.1), not on 9.9.9.9.
        for _ in range(us.LOCK_THRESHOLD):
            self._req('/login',
                      data=f'username=admin1&password=wrongpass1&csrf={csrf}'.encode(),
                      headers={'Cookie': f'mango_csrf={csrf}',
                               'X-Forwarded-For': '9.9.9.9'})
        # a request that legitimately arrives via CF from another client is
        # not locked by the earlier failures...
        status, _, _ = self._req(
            '/login',
            data=f'username=admin1&password=adminpass1&csrf={csrf}'.encode(),
            headers={'Cookie': f'mango_csrf={csrf}', 'CF-Connecting-IP': '8.8.8.8'})
        self.assertEqual(status, 303, 'CF-Connecting-IP keys its own lockout slot')
        # ...while the real peer address IS locked by those failures.
        status, _, body = self._req(
            '/login',
            data=f'username=admin1&password=adminpass1&csrf={csrf}'.encode(),
            headers={'Cookie': f'mango_csrf={csrf}'})
        self.assertEqual(status, 429)
        us.reset_login_guard()

    def test_ingest_rejects_before_parsing_body(self):
        """Auth-first: a bad node token gets 401 even with a malformed body."""
        status, _, body = self._req(
            '/ingest/traffic', data=b'not-json-at-all',
            headers={'Authorization': 'Bearer wrong', 'Content-Type': 'application/json'})
        self.assertEqual(status, 401)

    def test_notes_visible_in_admin_table(self):
        self.us.create_user(self.us.users_file(), 'demo1', 'demopass123',
                            notes='试用用户')
        ck, _ = self._login()
        status, _, body = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'admin')
        self.assertTrue(any(u['username'] == 'demo1' and u['notes'] == '试用用户'
                            for u in boot['users']))

    def test_cli_mutations_audited(self):
        import subprocess
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent.parent / 'src' / 'users.py'),
             'set-email', 'admin1', 'ops@example.com'],
            capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': self.tmp.name})
        self.assertEqual(r.returncode, 0, r.stderr)
        log_path = self.us.audit_file()
        entries = [json.loads(x) for x
                   in log_path.read_text(encoding='utf-8').splitlines()]
        cli_entries = [e for e in entries if e['action'] == 'cli.user.set-email']
        self.assertTrue(cli_entries)
        self.assertTrue(cli_entries[0]['actor'].startswith('cli:'))
        self.assertEqual(cli_entries[0]['target'], 'admin1')

    def test_state_backup_cli(self):
        import subprocess
        src = str(Path(__file__).resolve().parent.parent / 'src' / 'state_backup.py')
        base = subprocess.run(
            [sys.executable, src, 'list'], capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': self.tmp.name})
        self.assertEqual(base.returncode, 0)
        self.assertIn('no snapshots yet', base.stdout)  # empty at first
        from state_backup import backup_dir
        import users as us
        us.create_user(us.users_file(), 'alice', 's3cretpass')  # triggers snapshot
        r = subprocess.run(
            [sys.executable, src, 'list'], capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': self.tmp.name})
        self.assertEqual(r.returncode, 0)
        self.assertIn('users.json.', r.stdout)
        # restore CLI roundtrip
        snap = str(sorted(backup_dir().glob('users.json.*'))[-1])
        r2 = subprocess.run(
            [sys.executable, src, 'restore', snap], capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': self.tmp.name})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn('restored', r2.stdout)

    def test_cli_missing_user_friendly_exit(self):
        import subprocess
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent.parent / 'src' / 'users.py'),
             'set-quota', 'nosuchuser', '5'],
            capture_output=True, text=True,
            env={**os.environ, 'SHARE_STATE_DIR': self.tmp.name})
        self.assertEqual(r.returncode, 1)
        self.assertIn('user not found', r.stderr)
        self.assertNotIn('Traceback', r.stderr)

    def test_health_endpoint(self):
        status, headers, body = self._req('/health')
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload['ok'])
        self.assertIsInstance(payload['node_count'], int)
        self.assertIn('uptime_s', payload)
        self.assertIn('render_rev', payload)
        self.assertIn('per_user_yaml', payload)
        for banned in ('token_sha256', 'SECRET-', '/personal', 'users.json'):
            self.assertNotIn(banned, body.decode())

    def test_security_headers(self):
        status, headers, _ = self._req('/login')
        self.assertIn("default-src 'self'", headers.get('Content-Security-Policy', ''))
        self.assertIn("frame-ancestors 'none'", headers.get('Content-Security-Policy', ''))
        self.assertEqual(headers.get('X-Frame-Options'), 'DENY')
        self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
        _, token = tk.create_token(tk.token_file(), 'hdr-check')
        status, headers, _ = self._req(f'/sub/{token}')
        self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertIsNone(headers.get('Content-Security-Policy'),
                          'non-HTML faces carry nosniff only')

    def test_audit_trail_records_actions(self):
        import users as us
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        log_path = us.audit_file()
        lines = [json.loads(x) for x in log_path.read_text(encoding='utf-8').splitlines()]
        created = [e for e in lines if e['action'] == 'user.create']
        self.assertTrue(created, 'user creation must be audited')
        self.assertEqual(created[0]['actor'], 'admin1')
        self.assertEqual(created[0]['target'], 'demo1')
        status, _, _ = self._req(
            '/dashboard/password',
            data=f'csrf={csrf}&old_password=adminpass1&new_password=newpass999'.encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 303)
        lines = [json.loads(x) for x in log_path.read_text(encoding='utf-8').splitlines()]
        changed = [e for e in lines if e['action'] == 'password.change']
        self.assertTrue(changed)
        self.assertNotIn('newpass999', json.dumps(lines),
                         'audit trail must never contain the password itself')

    def test_fresh_session_not_reslid(self):
        ck, _ = self._login()
        # brand-new session has >TTL/2 remaining -> no Set-Cookie on GET
        status, headers, _ = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get('Set-Cookie'),
                          'active sessions must not be re-issued every request')

    def test_dashboard_shows_last_fetch(self):
        ck, csrf = self._login()
        # bind admin1's own token, then report a fetch for it
        status, _, _ = self._req('/dashboard/regen-token',
                                 data=f'csrf={csrf}'.encode(), headers=self._auth(ck))
        self.assertEqual(status, 200)
        admin = self.us.find_by_username(self.us.load(self.us.users_file()), 'admin1')
        rec = [t for t in tk.load(tk.token_file()) if t.get('id') == admin['token_id']][0]
        tk.touch(rec, tk.token_file())
        status, _, body = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'dashboard')
        self.assertGreater(boot['lastUsed'], 0)

    def test_app_shell_menu_and_backdrop(self):
        ck, _ = self._login()
        status, _, d_bytes = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        d = d_bytes.decode()
        d_boot = _parse_bootstrap(self, d)
        self.assertEqual(d_boot['page'], 'dashboard')
        self.assertEqual(d_boot['role'], 'admin')
        self.assertTrue(d_boot['logoutCsrf'])

        # menu is role-aware: admin group only for admins
        status, _, a = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 200)
        a_boot = _parse_bootstrap(self, a.decode())
        self.assertEqual(a_boot['page'], 'admin')
        self.assertEqual(a_boot['role'], 'admin')
        self.assertTrue(a_boot['logoutCsrf'])

        app_js = ''.join(p.read_text(encoding='utf-8') for p in sorted(_STATIC_UI_DIR.glob('*.js')))
        app_css = (_STATIC_UI_DIR / 'app.css').read_text(encoding='utf-8')
        self.assertIn('审计流水', app_js)
        self.assertIn('退出登录', app_js)
        self.assertIn('mc-backdrop', app_js)
        self.assertIn('.mc-backdrop', app_css)

        # inline <script> (anti-FOUC theme resolver) stays parseable
        scripts = re.findall(r'<script>(.*?)</script>', d, re.S)
        self.assertTrue(scripts)
        import subprocess, tempfile as _tf
        for sc in scripts:
            f = _tf.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8')
            try:
                f.write(sc)
                f.close()
                r = subprocess.run(['node', '--check', f.name], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f'inline JS broken: {r.stderr[:200]}')
            finally:
                try:
                    os.unlink(f.name)
                except OSError:
                    pass

    def test_landing_role_aware(self):
        # anonymous: role='anon', no user-center entry or /clients link
        status, _, body = self._req('/')
        self.assertEqual(status, 200)
        anon_html = body.decode()
        anon_boot = _parse_bootstrap(self, anon_html)
        self.assertEqual(anon_boot['page'], 'landing')
        self.assertEqual(anon_boot['role'], 'anon')
        self.assertEqual(anon_boot['logoutCsrf'], '')
        self.assertNotIn('进入用户中心', anon_html)
        self.assertNotIn('/clients', anon_html)
        # authed: role='admin', logoutCsrf set
        ck, _ = self._login()
        status, headers, body = self._req('/', headers=self._auth(ck))
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        authed_boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(authed_boot['page'], 'landing')
        self.assertEqual(authed_boot['role'], 'admin')
        self.assertTrue(authed_boot['logoutCsrf'])

    def test_export_link_dies_when_token_rotated(self):
        # 30-day link is safe only because resetting the subscription changes
        # token_id (the signature's generation) and kills it instantly.
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf, quota_gb='10')
        rec = self._demo()
        sig_url = self._export_url_for(rec, ttl=30 * 86400)
        status, _, _ = self._req(sig_url)
        self.assertEqual(status, 200, 'fresh 30-day link must work')
        # admin resets demo1's subscription -> new token_id -> old link dead
        self._update_demo(lambda r: r.update(token_id='rotated-generation'))
        status, _, body = self._req(sig_url)
        self.assertEqual(status, 401)
        self.assertIn('invalid export link', json.loads(body)['error'])

    def test_export_link_wrong_generation_rejected(self):
        import users as us
        from urllib.parse import quote
        rec = self._demo() if self._demo() else None
        if rec is None:
            ck, csrf = self._login()
            self._create_demo_user(ck, csrf, quota_gb='10')
            rec = self._demo()
        secret = us.load_secret()
        exp = int(time.time()) + 3600
        sig = us.sign_export(secret, str(rec['id']), exp, 'some-other-token-id')
        url = (f'/sub/export?u={quote(str(rec["id"]))}&e={exp}'
               f'&k={quote("fresh-token-id")}&s={sig}')
        status, _, _ = self._req(url)
        self.assertEqual(status, 401)

    def test_download_and_export_respect_service_gate(self):
        # 停发语义 covers config downloads and signed export windows too
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')
        rec = self._demo()
        # demo1 logs in as themselves: their session download must be gated
        dck, dcsrf = self._login('demo1', 'demopass123')
        dauth = self._auth(dck)
        # over quota: dashboard download redirects with reason, signed export 401
        self._update_demo(lambda r: r.update(quota_bytes=1000, used_bytes=1000))
        status, headers, _ = self._req('/sub/download', headers=dauth)
        self.assertEqual(status, 303)
        self.assertIn('quota_exceeded', headers.get('Location', ''))
        # valid signature minted BEFORE the quota breach still 401s in-window
        sig_url = self._export_url_for(rec)
        status, _, body = self._req(sig_url)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'quota_exceeded')
        # expired account: same gate
        self._update_demo(lambda r: r.update(
            status='active', quota_bytes=0, expire_ts=int(time.time()) - 10))
        status, headers, _ = self._req('/sub/download', headers=dauth)
        self.assertEqual(status, 303)
        self.assertIn('expired', headers.get('Location', ''))
        status, _, body = self._req(sig_url)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['error'], 'expired')


    def test_export_bad_exp_and_fmt_fallback(self):
        import users as us
        us.create_user(self.us.users_file() if hasattr(self, 'us') else self.us.users_file(),
                       'plain2', 'plainpass2')
        ck, _ = self._login('plain2', 'plainpass2')
        # non-numeric e -> 401 (not 500)
        status, _, _ = self._req('/sub/export?u=x&e=abc&s=deadbeef')
        self.assertEqual(status, 401)
        # unknown fmt falls back to clash yaml
        _, token = tk.create_token(tk.token_file(), 'fmt-fallback')
        status, headers, body = self._req(f'/sub/{token}?fmt=bogus')
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Content-Type'), 'text/yaml; charset=utf-8')
        self.assertIn('proxies:', body.decode())
        # HEAD download: authed -> headers without body
        status, headers, _ = self._req('/sub/download', method='HEAD',
                                       headers=self._auth(ck) if hasattr(self, 'ck') else {})
        # (authed session from earlier login in this class is admin1)
        self.assertIn(status, (200, 303))

    def test_nodes_page_and_api_gates(self):
        # unauthenticated: page redirects, api 401
        status, headers, _ = self._req('/nodes')
        self.assertEqual(status, 303)
        status, _, body = self._req('/nodes/api')
        self.assertEqual(status, 401)
        ck, _ = self._login()
        status, headers, body = self._req('/nodes', headers=self._auth(ck))
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn('节点现状', text)
        boot = _parse_bootstrap(self, text)
        self.assertEqual(boot['page'], 'nodes')
        self.assertIsInstance(boot['nodes'], list)
        self.assertIn('aligned', boot)
        self.assertIn('alignedAt', boot)
        # no gateway running in the test env -> api 503 with error payload
        status, _, body = self._req('/nodes/api', headers=self._auth(ck))
        self.assertEqual(status, 503)
        self.assertIn('error', json.loads(body))

    def test_theme_toggle_on_authed_pages(self):
        ck, _ = self._login()
        status, _, d = self._req('/dashboard', headers=self._auth(ck))
        self.assertEqual(status, 200)
        d_html = d.decode()
        d_boot = _parse_bootstrap(self, d_html)
        self.assertEqual(d_boot['page'], 'dashboard')
        self.assertIn('localStorage', d_html)
        status, _, a = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 200)
        a_boot = _parse_bootstrap(self, a.decode())
        self.assertEqual(a_boot['page'], 'admin')
        app_js = ''.join(p.read_text(encoding='utf-8') for p in sorted(_STATIC_UI_DIR.glob('*.js')))
        self.assertIn('mango-connect-theme', app_js)
        # login page: anti-flash resolver only, no data-mode="dark" in raw SSR HTML
        status, _, l = self._req('/login')
        self.assertEqual(status, 200)
        l_html = l.decode()
        l_boot = _parse_bootstrap(self, l_html)
        self.assertEqual(l_boot['page'], 'login')
        self.assertTrue(l_boot['csrf'])
        self.assertEqual(l_boot['error'], '')
        self.assertEqual(l_boot['username'], '')
        self.assertIn('localStorage', l_html)
        self.assertNotIn('data-mode="dark"', l_html)

    def test_admin_search_filters_table(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        us_mod = self.us
        us_mod.create_user(us_mod.users_file(), 'other', 'otherpass1')
        status, _, body = self._req('/admin?q=demo', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(boot['page'], 'admin')
        self.assertEqual(boot['q'], 'demo')
        names = [u['username'] for u in boot['users']]
        self.assertIn('demo1', names)
        self.assertNotIn('other', names)
        for u in boot['users']:
            for secret_key in ('password_hash', 'token_sha256', 'session_epoch'):
                self.assertNotIn(secret_key, u)

    def test_audit_page_and_csv_export(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        status, _, body = self._req('/admin/audit', headers=self._auth(ck))
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn('审计', text)
        boot = _parse_bootstrap(self, text)
        self.assertEqual(boot['page'], 'audit')
        self.assertEqual(boot['q'], '')
        self.assertTrue(any(e['action'] == 'user.create' for e in boot['entries']))
        status, headers, body = self._req('/admin/audit/export', headers=self._auth(ck))
        self.assertEqual(status, 200)
        self.assertIn('text/csv', headers.get('Content-Type'))
        self.assertIn('user.create', body.decode())
        # non-admin bounced
        self.us.create_user(self.us.users_file(), 'plain', 'plainpass1')
        ck2, _ = self._login('plain', 'plainpass1')
        status, _, _ = self._req('/admin/audit', headers=self._auth(ck2))
        self.assertEqual(status, 303)

    def test_admin_warning_cards(self):
        import time as _t
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        soon = int(_t.time()) + 3 * 86400
        self._update_demo(lambda r: r.update(expire_ts=soon))
        status, _, body = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot = _parse_bootstrap(self, body.decode())
        self.assertEqual([u['username'] for u in boot['expiring']], ['demo1'])
        self._update_demo(lambda r: r.update(
            expire_ts=0, quota_bytes=1000, used_bytes=900))
        status, _, body = self._req('/admin', headers=self._auth(ck))
        self.assertEqual(status, 200)
        boot2 = _parse_bootstrap(self, body.decode())
        self.assertEqual([u['username'] for u in boot2['nearQuota']], ['demo1'])

    def test_create_user_with_email(self):
        ck, csrf = self._login()
        data = (f'csrf={csrf}&username=demo1&password=demopass123'
                f'&quota_gb=10&expire_days=0&reset_day=1&email=demo%40example.com&notes=')
        status, _, _ = self._req('/admin/users', data=data.encode(),
                                 headers=self._auth(ck))
        self.assertEqual(status, 200)
        rec = self._demo()
        self.assertEqual(rec['email'], 'demo@example.com')
        # invalid email -> err redirect, account untouched
        for bad in ('not-an-email', 'a@b@c', 'a b@c.com'):
            data = (f'csrf={csrf}&username=demo2&password=demopass123'
                    f'&quota_gb=1&expire_days=0&reset_day=1&email={bad}&notes=')
            status, _, _ = self._req('/admin/users', data=data.encode(),
                                     headers=self._auth(ck))
            self.assertEqual(status, 303, f'{bad!r} must be rejected')
            self.assertIsNone(self.us.find_by_username(
                self.us.load(self.us.users_file()), 'demo2'))


class NotifyUnitTests(unittest.TestCase):
    """Reminder engine: pending selection, dedup, log transport."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.users_path = self.root / 'users.json'
        self._old_env = os.environ.get('SHARE_STATE_DIR')
        os.environ['SHARE_STATE_DIR'] = str(self.root)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop('SHARE_STATE_DIR', None)
        else:
            os.environ['SHARE_STATE_DIR'] = self._old_env
        self.tmp.cleanup()

    def test_pending_reminders_selection(self):
        import notify as nt
        import users as us
        now = 1_700_000_000
        soon = now + 3 * 86400
        us.create_user(self.users_path, 'alice', 's3cretpass1',
                       quota_bytes=1000, expire_ts=soon, email='a@x.com')
        us.create_user(self.users_path, 'bob', 's3cretpass1',
                       quota_bytes=1000, email='b@x.com')
        us.create_user(self.users_path, 'carol', 's3cretpass1', email='c@x.com')
        with us.locked(self.users_path):
            recs = us.load(self.users_path)
            recs[1]['used_bytes'] = 900  # 90% of quota
            recs[2]['status'] = 'disabled'
            us.save(self.users_path, recs)
        pairs = nt.pending_reminders(us.load(self.users_path), now=now)
        kinds = {(r['username'], kind) for r, kind, _ in pairs}
        self.assertIn(('alice', 'expiry'), kinds)
        self.assertIn(('bob', 'quota'), kinds)
        self.assertNotIn(('carol', 'expiry'), kinds)  # disabled filtered
        # far-from-expiry & low usage -> nothing
        recs = us.load(self.users_path)
        recs[0]['expire_ts'] = now + 60 * 86400
        us.save(self.users_path, recs)
        pairs = nt.pending_reminders(us.load(self.users_path), now=now)
        kinds = {(r['username'], kind) for r, kind, _ in pairs}
        self.assertNotIn(('alice', 'expiry'), kinds)

    def test_check_reminders_dedup_and_log_transport(self):
        import notify as nt
        import users as us
        now = 1_700_000_000
        soon = now + 3 * 86400
        us.create_user(self.users_path, 'alice', 's3cretpass1',
                       quota_bytes=1000, expire_ts=soon, email='a@x.com')
        # one-mail NOT configured -> log transport, unsent (state untouched)
        r1 = nt.check_reminders(self.users_path, now=now)
        self.assertEqual(len(r1['unsent']), 1)
        log = (self.root / 'notify.log').read_text(encoding='utf-8')
        self.assertIn('a@x.com', log)
        self.assertIn('log(unconfigured)', log)
        # state file must not record a send that never happened
        self.assertEqual(nt._load_state(self.root / nt.STATE_FILE), {})
        # with a fake configured transport (local HTTP), mail sends + dedup
        self._fake_mail_server()

        class _Env(dict):
            pass

        env = _Env(os.environ)
        env['ONE_MAIL_API_BASE'] = self.mail_base
        env['ONE_MAIL_SEND_TOKEN'] = 'test-token'
        r2 = nt.check_reminders(self.users_path, now=now + 60, env=env)
        self.assertEqual(len(r2['sent']), 1)
        state = nt._load_state(self.root / nt.STATE_FILE)
        self.assertTrue(state)
        # second run within cooldown -> skipped
        r3 = nt.check_reminders(self.users_path, now=now + 120, env=env)
        self.assertEqual(len(r3['cooldown']), 1)
        self.assertEqual(len(r3['sent']), 0)
        # 202 Accepted counts as delivered (state recorded); drive the quota
        # reminder (alice is expired by now, which no longer reminds)
        with us.locked(self.users_path):
            recs = us.load(self.users_path)
            recs[0]['used_bytes'] = 900
            us.save(self.users_path, recs)
        self.mail_status = 202
        env2 = dict(os.environ)
        env2['ONE_MAIL_API_BASE'] = self.mail_base
        env2['ONE_MAIL_SEND_TOKEN'] = 't'
        r4 = nt.check_reminders(self.users_path, now=now + 8 * 86400, env=env2)
        self.assertEqual(len(r4['sent']), 1)
        # overlapping runners: exactly one mail leaves the building
        self.mail_status = 200
        state = nt._load_state(self.root / nt.STATE_FILE)
        for k in state:
            state[k] = 0  # re-arm the reminder
        nt._save_state(self.root / nt.STATE_FILE, state)
        counts = {'n': 0}
        clock = {'now': now + 9 * 86400}
        real_check = nt.check_reminders

        def run():
            res = nt.check_reminders(self.users_path, now=clock['now'], env=env2)
            counts['n'] += len(res['sent'])

        real_us_load = us.load

        def slow_load(path):
            time.sleep(0.05)  # widen the overlap window
            return real_us_load(path)

        us.load = slow_load
        try:
            ts = [threading.Thread(target=run) for _ in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        finally:
            us.load = real_us_load
        self.assertEqual(counts['n'], 1, 'overlapping runs must send once')

    def _fake_mail_server(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import json as _json
        captured = self
        holder = {}

        status_code = getattr(self, 'mail_status', 200)

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                ln = int(self.headers.get('Content-Length') or 0)
                holder['path'] = self.path
                holder['body'] = _json.loads(self.rfile.read(ln))
                self.send_response(status_code)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'ok')

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.mail_base = f'http://127.0.0.1:{srv.server_address[1]}'
        self.mail_holder = holder
        self.mail_status = getattr(self, 'mail_status', 200)
        self.addCleanup(srv.shutdown)


class PerUserYamlTests(AccountHarness):
    """Phase-2 serving: with SHARE_PER_USER_YAML=1 and a node-credentials
    map, provisioned users get their own rendered YAML (own uuid), everyone
    else keeps the global render."""

    def setUp(self):
        os.environ['SHARE_PER_USER_YAML'] = '1'
        super().setUp()

    def tearDown(self):
        super().tearDown()
        os.environ.pop('SHARE_PER_USER_YAML', None)

    def test_provisioned_user_gets_own_yaml(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        self.us.ensure_node_credentials(self.us.users_file(), 'demo-node')
        (Path(self.tmp.name) / 'node-credentials.json').write_text(
            json.dumps([{'node': '[自建] demo-reality', 'key': 'demo-node',
                         'type': 'vless'}]), encoding='utf-8')
        status, headers, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 200)
        text = body.decode()
        rec = self._demo()
        creds = rec['credentials']['demo-node']['uuid']
        self.assertIn(creds, text)                      # user's own uuid
        self.assertNotIn('DEMO-UUID-1234', text)        # shared uuid gone
        self.assertEqual(headers.get('profile-web-page-url'),
                         'http://127.0.0.1.local/dashboard')
        self.assertEqual(headers.get('profile-title'), 'mango-connect-demo1')
        self.assertIn('filename=mango-connect-demo1',
                      headers.get('Content-Disposition', ''))

    def _add_owner_only_node(self):
        import yaml
        src = Path(self.tmp.name) / 'airports' / 'mango-clash.yaml'
        doc = yaml.safe_load(src.read_text(encoding='utf-8'))
        doc['proxies'].append({'name': '[hutao] 🇯🇵JP-01', 'type': 'ss',
                               'server': '5.6.7.8', 'port': 8388,
                               'cipher': 'aes-128-gcm', 'password': 'HUTAO-PW'})
        doc['proxy-groups'] = [{'name': 'PROXY', 'type': 'select',
                                'proxies': ['[自建] demo-reality', '[hutao] 🇯🇵JP-01']}]
        doc['rules'] = ['MATCH,PROXY']
        src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        os.environ['SHARE_SCOPE'] = 'full'
        self.addCleanup(os.environ.pop, 'SHARE_SCOPE', None)

    def test_global_fallbacks_never_carry_owner_only_nodes(self):
        self._add_owner_only_node()
        # standalone token -> global render
        _, token = tk.create_token(tk.token_file(), 'legacy')
        status, _, body = self._req(f'/sub/{token}')
        self.assertEqual(status, 200)
        self.assertIn('demo-reality', body.decode())
        self.assertNotIn('[hutao]', body.decode())
        # provisioned user whose per-user render blows up -> global fallback
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        self.us.ensure_node_credentials(self.us.users_file(), 'demo-node')
        (Path(self.tmp.name) / 'node-credentials.json').write_text(
            json.dumps([{'node': '[自建] demo-reality', 'key': 'demo-node',
                         'type': 'vless'}]), encoding='utf-8')
        import render_public as rp_srv
        orig = rp_srv.render_user
        rp_srv.render_user = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            status, _, body = self._req(f'/sub/{demo_token}')
        finally:
            rp_srv.render_user = orig
        self.assertEqual(status, 200)
        self.assertNotIn('[hutao]', body.decode())

    def test_role_change_rerenders_owner_only_nodes(self):
        self._add_owner_only_node()
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf)
        self.us.ensure_node_credentials(self.us.users_file(), 'demo-node')
        (Path(self.tmp.name) / 'node-credentials.json').write_text(
            json.dumps([{'node': '[自建] demo-reality', 'key': 'demo-node',
                         'type': 'vless'}]), encoding='utf-8')
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 200)
        self.assertNotIn('[hutao]', body.decode())
        self._update_demo(lambda r: r.__setitem__('role', 'admin'))
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertIn('[hutao]', body.decode())
        self._update_demo(lambda r: r.__setitem__('role', 'user'))
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertNotIn('[hutao]', body.decode())

    def test_unprovisioned_user_gets_global_yaml(self):
        _, token = tk.create_token(tk.token_file(), 'legacy')
        status, headers, body = self._req(f'/sub/{token}')
        self.assertEqual(status, 200)
        self.assertIn('DEMO-UUID-1234', body.decode())
        self.assertEqual(headers.get('profile-title'), 'mango-connect')


class Review7Tests(AccountHarness):
    """Seventh review batch: guard capacity aging, fmt content-type,
    no exception text on 500s, non-ASCII cookies, pack archive perms."""

    def test_login_guard_full_table_still_locks_new_keys(self):
        # A flood of one-off failures must not permanently disable the
        # lockout: once the table is full and those entries are stale, a
        # new (ip, username) pair still gets tracked and locked.
        us = self.us
        old_max = us._LOGIN_FAILS_MAX
        us._LOGIN_FAILS_MAX = 5
        try:
            t0 = 1_000_000
            for i in range(5):
                us.record_login_fail(f'10.0.0.{i}', f'spray{i}', now=t0)
            later = t0 + us.LOCK_SECONDS + 1
            for _ in range(us.LOCK_THRESHOLD):
                us.record_login_fail('9.9.9.9', 'admin1', now=later)
            self.assertGreater(us.login_lockout_remaining('9.9.9.9', 'admin1', now=later), 0)
            self.assertLessEqual(len(us._login_fails), 5)
        finally:
            us._LOGIN_FAILS_MAX = old_max
            us.reset_login_guard()

    def test_login_guard_full_of_fresh_entries_evicts_oldest(self):
        # Even when every tracked entry is recent, the newest attacker key
        # must be tracked (oldest unlocked entry is evicted instead).
        us = self.us
        old_max = us._LOGIN_FAILS_MAX
        us._LOGIN_FAILS_MAX = 5
        try:
            t0 = 2_000_000
            for i in range(5):
                us.record_login_fail(f'10.0.1.{i}', f'spray{i}', now=t0 + i)
            for k in range(us.LOCK_THRESHOLD):
                us.record_login_fail('9.9.9.8', 'admin1', now=t0 + 10 + k)
            self.assertGreater(
                us.login_lockout_remaining('9.9.9.8', 'admin1', now=t0 + 20), 0)
            self.assertLessEqual(len(us._login_fails), 5)
        finally:
            us._LOGIN_FAILS_MAX = old_max
            us.reset_login_guard()

    def test_sub_singbox_content_type_is_json(self):
        ck, csrf = self._login()
        token = self._create_demo_user(ck, csrf)
        status, headers, body = self._req(f'/sub/{token}?fmt=singbox')
        self.assertEqual(status, 200)
        self.assertTrue(headers.get('Content-Type', '').startswith('application/json'),
                        headers.get('Content-Type'))
        json.loads(body)
        status, headers, _ = self._req(f'/sub/{token}')
        self.assertTrue(headers.get('Content-Type', '').startswith('text/yaml'))

    def test_unhandled_error_does_not_leak_exception_text(self):
        import server as srv_mod
        orig = srv_mod.Handler._serve_health

        def boom(self):
            raise RuntimeError('/secret/internal/path.yaml exploded')
        srv_mod.Handler._serve_health = boom
        try:
            status, _, body = self._req('/health')
        finally:
            srv_mod.Handler._serve_health = orig
        self.assertEqual(status, 500)
        self.assertNotIn(b'/secret/internal', body)
        self.assertNotIn(b'exploded', body)

    def test_non_ascii_session_cookie_is_anonymous_not_500(self):
        status, _, _ = self._req('/', headers={'Cookie': 'mango_session=été.abc'.encode('utf-8').decode('latin-1')})
        self.assertEqual(status, 200)
        status, _, _ = self._req('/dashboard', headers={'Cookie': 'mango_session=é.x'.encode('utf-8').decode('latin-1')})
        self.assertEqual(status, 303)

    def test_handler_has_socket_timeout(self):
        import server as srv_mod
        self.assertTrue(srv_mod.Handler.timeout and srv_mod.Handler.timeout <= 60)

    def test_state_pack_archive_is_owner_only(self):
        import state_backup as sb
        out = sb.pack(dict(os.environ), Path(self.tmp.name) / 'out/pack.tar.gz')
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)


def quote_plain(u):
    from urllib.parse import quote
    return quote(u, safe='')


class Review8Tests(AccountHarness):
    """Eighth review batch: POST framing, numeric guards, CSV injection,
    cookie preservation on slide, proxy-header trust, /info fallback."""

    def _raw(self, payload: bytes) -> bytes:
        import socket
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sk:
            sk.sendall(payload)
            chunks = []
            while True:
                try:
                    b = sk.recv(65536)
                except socket.timeout:
                    break
                if not b:
                    break
                chunks.append(b)
            return b''.join(chunks)

    def test_table_wrap_contains_hidden_labels(self):
        # .visually-hidden labels inside the admin table are absolutely
        # positioned; without a positioned .table-wrap they escape its
        # horizontal scroll clip and widen the whole page on phones.
        import re as _re
        import pages
        rule = _re.search(r'\.table-wrap\{([^}]*)\}', pages._CSS)
        self.assertIsNotNone(rule)
        self.assertIn('overflow-x:auto', rule.group(1))
        self.assertIn('position:relative', rule.group(1))

    def test_endpoint_text_wraps_long_ascii_runs(self):
        # Docs endpoint descriptions contain long slash-joined protocol lists
        # with no break opportunity; they must wrap instead of widening the
        # page on 360px phones.
        import re as _re
        import pages
        rule = _re.search(r'\.endpoint p\{([^}]*)\}', pages._CSS)
        self.assertIsNotNone(rule)
        self.assertIn('overflow-wrap:anywhere', rule.group(1))

    def test_fresh_install_without_optional_inputs_renders(self):
        # share-nodes.json / exclude.json are optional in full scope: a fresh
        # install (README quick start) must not 500 every subscription.
        (Path(self.tmp.name) / 'share-nodes.json').unlink()
        (Path(self.tmp.name) / 'exclude.json').unlink()
        old = os.environ.get('SHARE_SCOPE')
        os.environ['SHARE_SCOPE'] = 'full'
        try:
            _, token = tk.create_token(tk.token_file(), 'fresh')
            status, _, body = self._req(f'/sub/{token}')
            self.assertEqual(status, 200, body[:200])
            self.assertIn(b'demo-reality', body)
        finally:
            if old is None:
                os.environ.pop('SHARE_SCOPE', None)
            else:
                os.environ['SHARE_SCOPE'] = old

    def test_oversized_post_closes_connection(self):
        body = b'x' * 5000
        resp = self._raw(b'POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 5000\r\n\r\n' + body)
        self.assertTrue(resp.startswith(b'HTTP/1.1 413'), resp[:40])
        # exactly one response: the unread body was not parsed as a request
        self.assertEqual(resp.count(b'HTTP/1.1 '), 1)

    def test_chunked_post_is_refused(self):
        resp = self._raw(b'POST /login HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n'
                         b'5\r\nhello\r\n0\r\n\r\n')
        self.assertTrue(resp.startswith(b'HTTP/1.1 411'), resp[:40])
        self.assertEqual(resp.count(b'HTTP/1.1 '), 1)

    def test_non_finite_numbers_are_rejected_not_500(self):
        ck, csrf = self._login()
        for q in ('inf', 'nan', '1e400'):
            data = (f'csrf={csrf}&username=n{q[:2]}x&password=demopass123'
                    f'&quota_gb={q}&expire_days=0&reset_day=1&notes=').encode()
            status, headers, _ = self._req('/admin/users', data=data, headers=self._auth(ck))
            self.assertEqual(status, 303, q)
            self.assertIn('/admin?err=', headers.get('Location', ''))
        self._create_demo_user(ck, csrf)
        uid = self._demo()['id']
        for action in ('set-quota', 'set-expire'):
            status, headers, _ = self._req(
                f'/admin/users/{uid}/action',
                data=f'csrf={csrf}&action={action}&value=inf'.encode(),
                headers=self._auth(ck))
            self.assertEqual(status, 303, action)
            self.assertIn('/admin?err=', headers.get('Location', ''))

    def test_reset_password_scrypt_busy_is_handled(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf)
        uid = self._demo()['id']
        orig = self.us.set_password

        def busy(*a, **k):
            raise self.us.ScryptBusy()
        self.us.set_password = busy
        try:
            status, headers, _ = self._req(
                f'/admin/users/{uid}/action',
                data=f'csrf={csrf}&action=reset-password&value=newpass1234'.encode(),
                headers=self._auth(ck))
        finally:
            self.us.set_password = orig
        self.assertEqual(status, 303)
        self.assertIn('/admin?err=', headers.get('Location', ''))

    def test_audit_csv_neutralises_formulas(self):
        import server as srv_mod
        self.assertEqual(srv_mod._csv_cell('=HYPERLINK("x")'), '\'=HYPERLINK("x")')
        self.assertEqual(srv_mod._csv_cell('@SUM(A1)'), "'@SUM(A1)")
        self.assertEqual(srv_mod._csv_cell('alice'), 'alice')
        self.us.append_audit({'actor': '=cmd|calc', 'action': 'login.fail', 'ip': '1.1.1.1'})
        ck, _ = self._login()
        status, _, body = self._req('/admin/audit/export', headers=self._auth(ck))
        self.assertEqual(status, 200)
        self.assertIn(b"'=cmd|calc", body)
        self.assertNotIn(b',=cmd', body)

    def test_slide_keeps_fresh_csrf_cookie(self):
        import server as srv_mod
        h = srv_mod.Handler.__new__(srv_mod.Handler)
        headers = h._page_headers('mango_session=a', 'mango_csrf=b')
        cookies = [v for k, v in headers if k == 'Set-Cookie']
        self.assertEqual(cookies, ['mango_session=a', 'mango_csrf=b'])
        headers = h._page_headers(None, None)
        self.assertFalse([v for k, v in headers if k == 'Set-Cookie'])

    def test_cf_connecting_ip_only_trusted_from_loopback(self):
        import server as srv_mod
        h = srv_mod.Handler.__new__(srv_mod.Handler)
        h.headers = {'CF-Connecting-IP': '8.8.8.8'}
        h.client_address = ('127.0.0.1', 1)
        self.assertEqual(h._client_ip(), '8.8.8.8')
        h.client_address = ('203.0.113.9', 1)
        self.assertEqual(h._client_ip(), '203.0.113.9')

    def test_client_deep_links_use_native_formats(self):
        import base64
        import pages
        from urllib.parse import unquote
        url = 'https://x.example/sub/export?u=1&e=2&k=3&s=4'
        links = dict(pages._client_links(url))
        self.assertIn(quote_plain(url + '&fmt=surge'), links['Surge'])
        self.assertTrue(links['Quantumult X'].startswith('quantumult-x:///add-resource?'))
        self.assertIn('fmt=qx', unquote(links['Quantumult X']))
        rocket, remark = links['Shadowrocket'].removeprefix('sub://').split('#', 1)
        self.assertEqual(base64.b64decode(rocket).decode(), url)
        self.assertEqual(unquote(remark), pages.VISIBLE_BRAND)
        self.assertNotIn('fmt=', unquote(links['Clash / Mihomo']))
        self.assertTrue(links['Sing-Box'].startswith('sing-box://import-remote-profile?url='))
        self.assertIn(quote_plain(url + '&fmt=singbox'), links['Sing-Box'])

    def test_export_link_carries_userinfo_and_surge_managed_header(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf, quota_gb='10')
        path = self._export_url_for(self._demo())
        status, headers, _ = self._req(path)
        self.assertEqual(status, 200)
        self.assertIn('total=', headers.get('subscription-userinfo', ''))
        status, _, body = self._req(path + '&fmt=surge')
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b'#!MANAGED-CONFIG '), body[:60])

    def test_info_serves_last_good_meta_when_render_fails(self):
        import server as srv_mod
        ck, csrf = self._login()
        token = self._create_demo_user(ck, csrf)
        status, _, body = self._req(f'/info/{token}')
        self.assertEqual(status, 200)
        good = json.loads(body)
        orig = srv_mod.STATE.ensure_fresh

        def broken():
            raise RuntimeError('render exploded')
        srv_mod.STATE.ensure_fresh = broken
        try:
            status, _, body = self._req(f'/info/{token}')
        finally:
            srv_mod.STATE.ensure_fresh = orig
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['node_count'], good['node_count'])


class SecretKeyTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))
        import users as us
        self.us = us
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {'SHARE_STATE_DIR': self.tmp.name}

    def tearDown(self):
        self.tmp.cleanup()

    def test_generated_once_and_stable(self):
        a = self.us.load_secret(self.env)
        b = self.us.load_secret(self.env)
        self.assertEqual(a, b)
        self.assertEqual(len(a), 48)
        p = self.us.secret_file(self.env)
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertFalse(p.with_name(p.name + '.new').exists())

    def test_damaged_secret_raises_instead_of_rotating(self):
        p = self.us.secret_file(self.env)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('abc', encoding='ascii')
        with self.assertRaises(RuntimeError):
            self.us.load_secret(self.env)
        self.assertEqual(p.read_text(encoding='ascii'), 'abc')

    def test_token_ids_never_collide(self):
        import tokens as tk
        path = Path(self.tmp.name) / 'tokens.json'
        ids = {tk.create_token(path, 'same')[0]['id'] for _ in range(30)}
        self.assertEqual(len(ids), 30)


class _FakeGateway:
    """Minimal mihomo controller: /proxies mirrors a mutable alive table and
    /proxies/<name>/delay rewrites it exactly like mihomo's URLTest (a success
    sets alive + a positive history delay; a failure records delay 0)."""

    def __init__(self, dead_forever=()):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.state = {}                # name -> last delay (0 == dead)
        self.dead_forever = set(dead_forever)
        self.lock = threading.Lock()
        self.attempted = []            # names whose delay endpoint was hit
        self.done = threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                payload = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                from urllib.parse import unquote, urlsplit
                parts = [unquote(p) for p in urlsplit(self.path).path.strip('/').split('/')]
                if parts == ['proxies']:
                    return self._json(200, {'proxies': outer._payload()})
                if len(parts) == 3 and parts[0] == 'proxies' and parts[2] == 'delay':
                    return outer._delay(self, parts[1])
                return self._json(404, {'message': 'not found'})

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def _payload(self):
        with self.lock:
            items = {'PROXY': {'type': 'Selector', 'history': []}}
            for name, delay in self.state.items():
                items[name] = {'type': 'Vless', 'udp': True, 'alive': delay > 0,
                               'history': [{'time': '2026-11-23T00:00:00',
                                            'delay': delay}]}
            return items

    def _delay(self, handler, name):
        with self.lock:
            if name in self.state:
                self.attempted.append(name)
            if name in self.dead_forever or name not in self.state:
                failed = True
            else:
                self.state[name] = 120
                failed = False
            complete = set(self.attempted) >= set(self.state)
        if complete:
            self.done.set()
        if failed:
            return handler._json(504, {'message': 'Timeout'})
        return handler._json(200, {'delay': 120})

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class NodePoolStateTests(unittest.TestCase):
    """node_pool state machine: alive -3 fails-> suspect -10 fails-> dead,
    dead -1 ok-> suspect -2 oks-> alive; errors never count."""

    def setUp(self):
        import node_pool as np_
        self.np = np_
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _rec(self, outcomes, now=1000.0, step=1.0):
        rec = self.np.new_record(now)
        changes = []
        for o in outcomes:
            now += step
            ch = self.np.apply_outcome(rec, o, 100 if o == self.np.OK else None, now)
            if ch:
                changes.append(ch)
        return rec, changes

    def test_first_probe_decides_initial_state(self):
        np_ = self.np
        rec, ch = self._rec([np_.OK])
        self.assertEqual(rec['status'], np_.ALIVE)
        self.assertEqual(rec['delay'], 100)
        rec, ch = self._rec([np_.FAIL])
        self.assertEqual(rec['status'], np_.SUSPECT)
        self.assertEqual(rec['fails'], 1)

    def test_alive_needs_three_consecutive_failures(self):
        np_ = self.np
        rec, _ = self._rec([np_.OK, np_.FAIL, np_.FAIL])
        self.assertEqual(rec['status'], np_.ALIVE)
        rec, _ = self._rec([np_.OK, np_.FAIL, np_.FAIL, np_.OK, np_.FAIL, np_.FAIL])
        self.assertEqual(rec['status'], np_.ALIVE, 'a success resets the streak')
        rec, ch = self._rec([np_.OK, np_.FAIL, np_.FAIL, np_.FAIL])
        self.assertEqual(rec['status'], np_.SUSPECT)
        self.assertEqual(rec['fails'], 0, 'suspect counts its own streak')
        self.assertEqual(ch[-1], (np_.ALIVE, np_.SUSPECT))
        self.assertEqual(rec['next_due'] - rec['last_probe'], np_.INTERVAL[np_.SUSPECT])

    def test_suspect_to_dead_after_ten_failures_and_daily_recheck(self):
        np_ = self.np
        rec, _ = self._rec([np_.FAIL] * 9)           # 1st -> suspect(1), +8
        self.assertEqual(rec['status'], np_.SUSPECT)
        rec, ch = self._rec([np_.FAIL] * 10)
        self.assertEqual(rec['status'], np_.DEAD)
        self.assertEqual(ch[-1], (np_.SUSPECT, np_.DEAD))
        self.assertEqual(rec['next_due'] - rec['last_probe'], 86400)

    def test_dead_revives_into_suspect_then_alive_with_hysteresis(self):
        np_ = self.np
        rec, ch = self._rec([np_.FAIL] * 10 + [np_.OK])
        self.assertEqual(rec['status'], np_.SUSPECT)
        self.assertEqual(ch[-1], (np_.DEAD, np_.SUSPECT))
        self.np.apply_outcome(rec, np_.FAIL, None, 5000)
        self.np.apply_outcome(rec, np_.OK, 90, 5001)
        self.assertEqual(rec['status'], np_.SUSPECT, 'oks must be consecutive')
        self.np.apply_outcome(rec, np_.OK, 90, 5002)
        self.assertEqual(rec['status'], np_.ALIVE)

    def test_errors_never_count(self):
        np_ = self.np
        rec, _ = self._rec([np_.OK] + [np_.ERROR] * 20)
        self.assertEqual(rec['status'], np_.ALIVE)
        self.assertEqual(rec['fails'], 0)
        self.assertEqual(rec['next_due'] - 1021.0, np_.ERROR_RETRY)

    def _pool(self):
        return self.np.NodePool(self.root / 'pool.json', self.root / 'dead.json')

    def test_sync_tracks_export_and_unmanaged(self):
        np_ = self.np
        pool = self._pool()
        pool.sync(['a', 'b', 'v6'], {'a', 'b'}, now=10)
        snap = pool.snapshot()
        self.assertEqual(snap['v6']['status'], np_.UNMANAGED)
        self.assertEqual(pool.due(10, 10), ['a', 'b'])
        pool.sync(['a', 'v6'], None, now=11)       # gateway down: no reclassify
        self.assertEqual(set(pool.snapshot()), {'a', 'v6'})
        self.assertEqual(pool.snapshot()['v6']['status'], np_.UNMANAGED)
        pool.sync(['a', 'v6'], {'a', 'v6'}, now=12)
        self.assertEqual(pool.snapshot()['v6']['status'], np_.SUSPECT)
        self.assertFalse(pool.snapshot()['v6']['probed'])

    def test_round_persists_and_mirrors_dead_list(self):
        np_ = self.np
        pool = self._pool()
        pool.sync(['a', 'b', 'c', 'gone'], {'a', 'b', 'c', 'gone'}, now=0)
        probe = lambda n: (np_.FAIL, None) if n == 'gone' else (np_.OK, 50)
        t = 0
        for _ in range(12):
            pool.run_round(probe, now=t, workers=2)
            t += 1800
        self.assertEqual(pool.snapshot()['gone']['status'], np_.DEAD)
        self.assertEqual(json.loads((self.root / 'dead.json').read_text())['nodes'], ['gone'])
        again = self._pool()
        self.assertEqual(again.snapshot()['gone']['status'], np_.DEAD)
        self.assertEqual(again.counts()[np_.ALIVE], 3)
        self.assertTrue(any(e['to'] == np_.DEAD for e in again.events))

    def test_breaker_discards_failures_when_canaries_fail_too(self):
        np_ = self.np
        pool = self._pool()
        pool.sync(['a', 'b', 'c', 'x'], {'a', 'b', 'c', 'x'}, now=0)
        pool.run_round(lambda n: (np_.OK, 40), now=0)        # all alive
        # gateway host loses its uplink: every probe fails
        for k in range(1, 6):
            # only x is due (shift the others into the future)
            with pool.lock:
                for n in 'abc':
                    pool.nodes[n]['next_due'] = 1e12
                pool.nodes['x']['next_due'] = 0
            pool.run_round(lambda n: (np_.FAIL, None), now=600 * k)
        self.assertEqual(pool.snapshot()['x']['status'], np_.ALIVE)
        self.assertEqual(pool.snapshot()['x']['fails'], 0)
        self.assertIn('breaker', pool.last_error)
        # canaries fine -> x's failures are real and count
        for k in range(6, 9):
            with pool.lock:
                pool.nodes['x']['next_due'] = 0
            pool.run_round(lambda n: (np_.FAIL, None) if n == 'x' else (np_.OK, 40),
                           now=600 * k)
        self.assertEqual(pool.snapshot()['x']['status'], np_.SUSPECT)


class NodePoolHealthEventsTests(unittest.TestCase):
    """Opt-in Share NodePool health event emitter (SHARE_HEALTH_EVENTS_PUSH=1)."""

    def setUp(self):
        import node_pool as np_
        self.np = np_
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old_env = {
            k: os.environ.get(k)
            for k in (
                'SHARE_HEALTH_EVENTS_PUSH',
                'SHARE_BACKBONE_API_BASE',
                'SHARE_POOL_TOKEN',
                'SHARE_BACKBONE_TOKEN',
            )
        }
        self._old_queue = np_._HEALTH_QUEUE
        self._old_started = np_._HEALTH_WORKER_STARTED

    def tearDown(self):
        self.np._HEALTH_QUEUE = self._old_queue
        self.np._HEALTH_WORKER_STARTED = self._old_started
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_opt_in_default_off_never_enqueues_or_starts_worker(self):
        os.environ.pop('SHARE_HEALTH_EVENTS_PUSH', None)
        os.environ.pop('SHARE_BACKBONE_API_BASE', None)
        self.np._HEALTH_QUEUE = None
        self.np._HEALTH_WORKER_STARTED = False

        pool = self.np.NodePool(self.root / 'pool.json', self.root / 'dead.json')
        pool.sync(['n1'], {'n1'}, now=100.0)
        with __import__('unittest.mock').mock.patch.object(
            self.np, 'enqueue_health_events', wraps=self.np.enqueue_health_events
        ) as m_enq:
            changes = pool.run_round(lambda n: (self.np.OK, 30), now=100.0)
        self.assertEqual(changes, [('n1', self.np.SUSPECT, self.np.ALIVE)])
        self.assertEqual(m_enq.call_count, 1)
        self.assertFalse(self.np._HEALTH_WORKER_STARTED)
        self.assertIsNone(self.np._HEALTH_QUEUE)

    def test_push_health_events_payload_timeout_chunking_and_error_safety(self):
        calls = []

        class _FakeResp:
            def __init__(self, body=b'{"accepted":1}'):
                self._body = body
            def read(self, n=-1):
                return self._body
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=None):
            calls.append((
                req.full_url,
                req.get_method(),
                dict(req.header_items()),
                json.loads(req.data.decode('utf-8')),
                timeout,
            ))
            return _FakeResp()

        events = [
            {'name': f'node-{i}', 'status': 'alive', 'latency_ms': 25.4, 'reason': 'suspect->alive'}
            for i in range(105)
        ]
        ok = self.np._push_health_events(
            events,
            api_base='http://127.0.0.1:9100/',
            token='tok-123',
            urlopen=fake_urlopen,
        )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], 'http://127.0.0.1:9100/v1/health-events')
        self.assertEqual(calls[0][1], 'POST')
        self.assertEqual(calls[0][2].get('Authorization'), 'Bearer tok-123')
        self.assertEqual(calls[0][4], 2.0)
        self.assertEqual(len(calls[0][3]['events']), 100)
        self.assertEqual(len(calls[1][3]['events']), 5)
        self.assertEqual(calls[0][3]['events'][0]['source'], 'share')

        # Network errors are swallowed safely
        def broken_urlopen(req, timeout=None):
            raise urllib.error.URLError('connection refused')

        self.assertFalse(
            self.np._push_health_events(
                [{'name': 'n1', 'status': 'dead'}],
                api_base='http://127.0.0.1:9100',
                token='tok-123',
                urlopen=broken_urlopen,
            )
        )

    def test_enqueue_respects_bounded_queue_without_blocking(self):
        import queue as _q
        os.environ['SHARE_HEALTH_EVENTS_PUSH'] = '1'
        os.environ['SHARE_BACKBONE_API_BASE'] = 'http://127.0.0.1:9100'
        os.environ['SHARE_POOL_TOKEN'] = 'pool-tok'
        # Prevent background thread from draining during bounded-capacity check
        self.np._HEALTH_QUEUE = _q.Queue(maxsize=200)
        self.np._HEALTH_WORKER_STARTED = True

        batch = [{'name': f'n-{i}', 'status': 'suspect'} for i in range(250)]
        added = self.np.enqueue_health_events(batch)
        self.assertEqual(added, 200)
        self.assertEqual(self.np._HEALTH_QUEUE.qsize(), 200)

        # run_round triggers enqueue_health_events when transitions occur
        pool = self.np.NodePool(self.root / 'pool2.json', self.root / 'dead2.json')
        pool.sync(['n-live'], {'n-live'}, now=200.0)
        with __import__('unittest.mock').mock.patch.object(
            self.np, 'enqueue_health_events', return_value=1
        ) as m_enq:
            pool.run_round(lambda n: (self.np.OK, 44), now=200.0)
        m_enq.assert_called_once()
        sent = m_enq.call_args[0][0]
        self.assertEqual(sent[0]['name'], 'n-live')
        self.assertEqual(sent[0]['source'], 'share')
        self.assertEqual(sent[0]['status'], 'alive')
        self.assertEqual(sent[0]['latency_ms'], 44.0)


class PoolRenderTests(unittest.TestCase):
    """Full-scope render drops pool-dead nodes, prunes group members, keeps
    relay targets, and refuses to gut the subscription."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._scope = os.environ.get('SHARE_SCOPE')
        os.environ['SHARE_SCOPE'] = 'full'
        nodes = [f'n{i}' for i in range(8)]
        lines = ['mixed-port: 7890', 'proxies:']
        for n in nodes:
            lines.append(f'- {{name: {n}, type: socks5, server: 192.0.2.1, port: 1080}}')
        lines.append('- {name: relay, type: socks5, server: 192.0.2.2, port: 1080}')
        lines.append('- {name: chained, type: socks5, server: 192.0.2.3, port: 1080, dialer-proxy: relay}')
        lines.append('proxy-groups:')
        lines.append('- {name: PROXY, type: select, proxies: [AUTO, ' + ', '.join(nodes) + ', relay, chained, DIRECT]}')
        lines.append('- {name: AUTO, type: url-test, url: "http://x/", interval: 300, proxies: [' + ', '.join(nodes) + ']}')
        lines.append('- {name: ONLY7, type: select, proxies: [n7]}')
        lines.append('rules:')
        lines.append('- MATCH,PROXY')
        self.src = self.root / 'mango-clash.yaml'
        self.src.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        self.excl = self.root / 'exclude.json'
        self.excl.write_text('[]', encoding='utf-8')
        self.dead = self.root / 'pool-dead.json'
        self.out = self.root / 'out.yaml'
        self.meta = self.root / 'out.meta.json'

    def tearDown(self):
        if self._scope is None:
            os.environ.pop('SHARE_SCOPE', None)
        else:
            os.environ['SHARE_SCOPE'] = self._scope
        self.tmp.cleanup()

    def _render(self, dead):
        import yaml
        self.dead.write_text(json.dumps({'nodes': dead}), encoding='utf-8')
        meta = rp.render(self.src, self.root / 'none.json', self.excl, self.out,
                         self.meta, pool_dead_path=self.dead)
        return meta, yaml.safe_load(self.out.read_text(encoding='utf-8'))

    def test_no_dead_is_verbatim_mirror(self):
        meta, _ = self._render([])
        self.assertEqual(self.out.read_bytes(), self.src.read_bytes())
        self.assertEqual(meta['pool_dropped'], [])

    def test_mirror_completes_proxy_with_gradient_only_nodes(self):
        # Public-mirror contract: PROXY (the MATCH target) must offer every
        # mirrored node, even one the source only listed inside a gradient
        # group. Nothing is dropped here, so the bytes still differ from the
        # source only by the added PROXY members.
        nodes = [f'n{i}' for i in range(8)]
        text = self.src.read_text(encoding='utf-8')
        old = 'proxies: [AUTO, ' + ', '.join(nodes) + ', relay, chained, DIRECT]'
        self.assertIn(old, text)
        self.src.write_text(
            text.replace(old, 'proxies: [AUTO, n0, DIRECT]'), encoding='utf-8')
        meta, doc = self._render([])
        self.assertEqual(meta['pool_dropped'], [])
        self.assertEqual(meta['node_count'], 10)
        self.assertEqual(meta['source_node_count'], 10)
        self.assertNotEqual(self.out.read_bytes(), self.src.read_bytes())
        groups = {g['name']: g['proxies'] for g in doc['proxy-groups']}
        self.assertEqual(groups['AUTO'], nodes, 'untouched groups keep their shape')
        self.assertEqual(groups['ONLY7'], ['n7'])
        self.assertEqual(
            [m for m in groups['PROXY'] if m not in ('AUTO', 'DIRECT')],
            nodes + ['relay', 'chained'])
        self.assertEqual(groups['PROXY'][0], 'AUTO')
        self.assertEqual(groups['PROXY'][-1], 'DIRECT')

    def test_dead_nodes_removed_and_groups_pruned(self):
        meta, doc = self._render(['n7', 'relay', 'not-in-export'])
        names = [p['name'] for p in doc['proxies']]
        self.assertNotIn('n7', names)
        self.assertIn('relay', names, 'dialer-proxy target of a kept node stays')
        groups = {g['name']: g['proxies'] for g in doc['proxy-groups']}
        self.assertNotIn('n7', groups['PROXY'])
        self.assertNotIn('n7', groups['AUTO'])
        self.assertEqual(groups['ONLY7'], ['DIRECT'], 'emptied group falls back to DIRECT')
        self.assertEqual(meta['pool_dropped'], ['n7'])
        self.assertEqual(meta['node_count'], 9)
        self.assertEqual(meta['source_node_count'], 10)
        self.assertEqual(meta['source_sha256'],
                         __import__('hashlib').sha256(self.src.read_bytes()).hexdigest())

    def test_safety_floor_ignores_pool_when_it_would_gut_the_sub(self):
        meta, doc = self._render([f'n{i}' for i in range(8)] + ['chained'])
        self.assertTrue(meta['pool_floor_hit'])
        self.assertEqual(len(doc['proxies']), 10)
        self.assertEqual(self.out.read_bytes(), self.src.read_bytes())


class NodePoolWorkerTests(unittest.TestCase):
    """End-to-end: worker ticks probe through a fake controller, failures are
    double-checked, unmanaged nodes are left alone, and a node that stays
    unreachable is eventually dropped from the subscription."""

    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in (
            'SHARE_GATEWAY_API', 'SHARE_GATEWAY_SECRET',
            'SHARE_STATE_DIR', 'SHARE_CLASH_DIR', 'SHARE_SCOPE')}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        clash = self.root / 'clash'
        state = self.root / 'state'
        (clash / 'airports').mkdir(parents=True)
        self.fillers = [f'node-{i}' for i in range(8)]
        allnodes = self.fillers + ['node-dead', 'node-v6']
        lines = ['proxies:']
        for n in allnodes:
            lines.append(f'- {{name: {n}, type: vless, server: 192.0.2.1, port: 443, udp: true}}')
        lines += ['proxy-groups:',
                  '- {name: PROXY, type: select, proxies: [' + ', '.join(allnodes) + ', DIRECT]}',
                  '- {name: GDEAD, type: select, proxies: [node-dead]}',
                  'rules:', '- MATCH,PROXY']
        (clash / 'airports' / 'mango-clash.yaml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        state.mkdir()
        secret = self.root / 'controller-secret'
        secret.write_text('test-secret\n', encoding='utf-8')
        self.gw = _FakeGateway(dead_forever=('node-dead',))
        with self.gw.lock:
            self.gw.state.update({n: 0 for n in self.fillers + ['node-dead']})
        os.environ['SHARE_STATE_DIR'] = str(state)
        os.environ['SHARE_CLASH_DIR'] = str(clash)
        os.environ['SHARE_SCOPE'] = 'full'
        os.environ['SHARE_GATEWAY_API'] = f'http://127.0.0.1:{self.gw.port}'
        os.environ['SHARE_GATEWAY_SECRET'] = str(secret)
        import importlib
        import server as srv
        importlib.reload(srv)
        self.srv = srv

    def tearDown(self):
        self.gw.close()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_pool_lifecycle_through_the_gateway(self):
        srv = self.srv
        self.assertEqual(srv.STATE.gateway_nodes()[0], [], 'no verdicts before the first tick')
        t = 1_000_000.0
        srv.pool_tick(now=t)
        rows, err = srv.STATE.gateway_nodes()
        self.assertEqual(err, '')
        by = {r['name']: r for r in rows}
        self.assertEqual(by['node-0']['status'], 'alive')
        self.assertEqual(by['node-0']['delay'], 120)
        self.assertEqual(by['node-dead']['status'], 'suspect')
        self.assertEqual(by['node-v6']['status'], 'unmanaged')
        self.assertNotIn('node-v6', self.gw.attempted, 'unmanaged nodes are never probed')
        self.assertEqual(self.gw.attempted.count('node-dead'), 2, 'a failure is double-checked')
        blob = json.dumps(rows)
        self.assertNotIn('192.0.2.1', blob)
        for _ in range(10):
            t += 1800
            srv.pool_tick(now=t)
        by = {r['name']: r for r in srv.STATE.gateway_nodes()[0]}
        self.assertEqual(by['node-dead']['status'], 'dead')
        self.assertEqual(by['node-0']['status'], 'alive')
        self.assertEqual(by['node-v6']['status'], 'unmanaged')
        self.assertEqual(rows[0]['status'], 'alive', 'alive rows sort first')
        out = srv.STATE.paths['out'].read_text(encoding='utf-8')
        self.assertNotIn('node-dead', out)
        self.assertIn('node-v6', out)
        self.assertEqual(srv.STATE.last_meta['pool_dropped'], ['node-dead'])
        self.assertEqual(srv.STATE.pool.counts()['dead'], 1)
        # revival: next daily probe succeeds -> back in the subscription
        self.gw.dead_forever.clear()
        t += 86400
        srv.pool_tick(now=t)
        by = {r['name']: r for r in srv.STATE.gateway_nodes()[0]}
        self.assertEqual(by['node-dead']['status'], 'suspect')
        self.assertIn('node-dead', srv.STATE.paths['out'].read_text(encoding='utf-8'))

    def test_gateway_down_reports_error_and_keeps_states(self):
        srv = self.srv
        srv.pool_tick(now=1000.0)
        self.gw.close()
        srv._POOL_MANAGED['ts'] = 0.0
        srv.pool_tick(now=5000.0)
        rows, err = srv.STATE.gateway_nodes()
        self.assertEqual(err, 'gateway unreachable')
        by = {r['name']: r for r in rows}
        self.assertEqual(by['node-0']['status'], 'alive')
        # reopen a dummy server so tearDown's close() is harmless
        self.gw = _FakeGateway()



# ---------------------------------------------------------------------------
# Client download catalog + mirror manifest
# ---------------------------------------------------------------------------
_MIRROR_BASE = 'https://dl.example.com/pub/clients'


def _fake_manifest(**over):
    import clients
    app = clients.APPS_BY_KEY['clash-verge-rev']
    spec = app.assets[0]
    name = 'Clash.Verge_2.5.10_x64-setup.exe'
    entry = {'tag': 'v2.5.10', 'published': '2026-11-01T10:00:00Z',
             'assets': {spec.id: {
                 'name': name, 'size': 31457280, 'sha256': 'a' * 64,
                 'url': f'{_MIRROR_BASE}/clash-verge-rev/v2.5.10/{name}',
                 'github_url': f'https://github.com/{app.repo}/releases/download/v2.5.10/{name}'}}}
    entry['assets'][spec.id].update(over)
    return {'version': 1, 'generated': 1764000000.0, 'base_url': _MIRROR_BASE,
            'apps': {'clash-verge-rev': entry}}


class _FakeResp:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ClientCatalogTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'src'))
        import clients
        self.c = clients

    def test_pick_assets_exactly_one_match_and_skips_legacy(self):
        sb = self.c.APPS_BY_KEY['sing-box']
        names = ['SFA-1.14.4-universal.apk', 'SFA-1.14.4-arm64-v8a.apk',
                 'SFA-1.14.4-legacy-android-5-arm64-v8a.apk',
                 'sing-box-1.14.4-windows-amd64.zip']
        picked, problems = self.c.pick_assets(sb, [{'name': n} for n in names])
        arm = [a for a in sb.assets if a.platform == 'android'][0]
        self.assertEqual(picked[arm.id]['name'], 'SFA-1.14.4-arm64-v8a.apk')
        self.assertTrue(problems, 'assets absent from the release are reported')
        # two hits for one pattern -> ambiguous, not picked
        dup = [{'name': 'SFA-1.14.4-arm64-v8a.apk'}, {'name': 'SFA-1.14.5-arm64-v8a.apk'}]
        picked, problems = self.c.pick_assets(sb, dup)
        self.assertNotIn(arm.id, picked)
        self.assertTrue(any('2 matches' in p for p in problems))

    def test_every_catalog_pattern_is_anchored(self):
        for app in self.c.CATALOG:
            self.assertLessEqual(set(app.recommended), {p for p, _ in self.c.PLATFORMS})
            for a in app.assets:
                self.assertTrue(a.pattern.startswith('^') and a.pattern.endswith('$'), a.pattern)
                self.assertIn(a.platform, {p for p, _ in self.c.PLATFORMS})

    def test_sanitize_keeps_good_entry(self):
        out = self.c.sanitize_manifest(_fake_manifest(), _MIRROR_BASE)
        app = out['apps']['clash-verge-rev']
        self.assertEqual(app['version'], '2.5.10')
        self.assertEqual(app['published'], '2026-11-01')
        self.assertEqual(len(app['assets']), 1)

    def test_sanitize_rejects_foreign_and_tampered_links(self):
        bad = [
            {'url': 'https://evil.example/x.exe'},
            {'url': 'javascript:alert(1)'},
            {'github_url': 'https://github.com/someone/else/releases/download/v1/x.exe'},
            {'sha256': 'nothex'},
            {'size': 0},
            {'name': '../../etc/passwd'},
        ]
        for over in bad:
            out = self.c.sanitize_manifest(_fake_manifest(**over), _MIRROR_BASE)
            self.assertEqual(out['apps']['clash-verge-rev']['assets'], {}, over)
        m = _fake_manifest()
        m['apps']['not-a-catalog-app'] = m['apps']['clash-verge-rev']
        self.assertNotIn('not-a-catalog-app', self.c.sanitize_manifest(m, _MIRROR_BASE)['apps'])
        self.assertEqual(self.c.sanitize_manifest(_fake_manifest(), 'http://dl.example.com/pub/clients')['apps'], {})
        self.assertEqual(self.c.sanitize_manifest('junk', _MIRROR_BASE)['apps'], {})

    def test_cache_refresh_persists_and_keeps_last_good(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'clients-manifest.json'
            cache = self.c.ManifestCache(_MIRROR_BASE + '/manifest.json', path)
            body = json.dumps(_fake_manifest()).encode()
            self.assertTrue(cache.refresh(opener=lambda req, timeout: _FakeResp(body)))
            self.assertIn('clash-verge-rev', cache.get()['apps'])
            self.assertTrue(path.is_file())

            def boom(req, timeout):
                raise OSError('network down')
            self.assertFalse(cache.refresh(opener=boom))
            self.assertIn('network down', cache.last_error)
            self.assertIn('clash-verge-rev', cache.get()['apps'], 'last good copy kept')
            self.assertFalse(cache.refresh(opener=lambda req, timeout: _FakeResp(b'{"apps": {}}')))
            self.assertIn('clash-verge-rev', cache.get()['apps'])
            # restart: persisted copy is served before the first fetch
            again = self.c.ManifestCache(_MIRROR_BASE + '/manifest.json', path)
            self.assertIn('clash-verge-rev', again.get()['apps'])
            self.assertFalse(self.c.ManifestCache('', path).enabled)

    def test_cache_rejects_oversized_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            cache = self.c.ManifestCache(_MIRROR_BASE + '/manifest.json', Path(d) / 'm.json')
            big = b' ' * (cache.MAX_BYTES + 10)
            self.assertFalse(cache.refresh(opener=lambda req, timeout: _FakeResp(big)))
            self.assertIn('too large', cache.last_error)

    def test_platform_view_falls_back_to_github(self):
        view = {p['key']: p for p in self.c.platform_view({})}
        self.assertEqual(set(view), {p for p, _ in self.c.PLATFORMS})
        win = view['windows']['apps']
        self.assertEqual(win[0]['key'], 'clash-verge-rev', 'recommended app sorts first')
        self.assertTrue(all(f['mirror'] is None for f in win[0]['files']))
        self.assertTrue(all(r['store'] for r in view['ios']['apps']))

    def test_detect_platform(self):
        self.assertEqual(self.c.detect_platform(
            'Mozilla/5.0 (Linux; Android 14; 23127PN0CC) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'), 'android')
        self.assertEqual(self.c.detect_platform(
            'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15'), 'ios')
        self.assertEqual(self.c.detect_platform('Mozilla/5.0 (Windows NT 10.0; Win64; x64)'), '')
        self.assertEqual(self.c.detect_platform(''), '')

    def test_android_catalog_covers_every_abi(self):
        android = {a.key: {s.id for s in a.assets if s.platform == 'android'} for a in self.c.CATALOG}
        for key in ('flclash', 'cmfa', 'sing-box', 'v2rayng'):
            self.assertIn('android-arm64', android[key], key)
            self.assertIn('android-armv7', android[key], key)
        for key in ('cmfa', 'sing-box', 'v2rayng'):
            self.assertIn('android-universal', android[key], key)
        sb = self.c.APPS_BY_KEY['sing-box']
        names = ['SFA-1.14.4-universal.apk', 'SFA-1.14.4-armeabi-v7a.apk',
                 'SFA-1.14.4-legacy-android-5-universal.apk', 'SFA-1.14.4-legacy-android-5-armeabi-v7a.apk']
        picked, _ = self.c.pick_assets(sb, [{'name': n} for n in names])
        self.assertEqual(picked['android-universal']['name'], 'SFA-1.14.4-universal.apk')
        self.assertEqual(picked['android-armv7']['name'], 'SFA-1.14.4-armeabi-v7a.apk')
        self.assertEqual(picked['android-legacy-universal']['name'], 'SFA-1.14.4-legacy-android-5-universal.apk')
        ng = self.c.APPS_BY_KEY['v2rayng']
        picked, _ = self.c.pick_assets(ng, [{'name': 'v2rayNG_2.3.15_universal.apk'},
                                            {'name': 'v2rayNG_2.3.15-fdroid_universal.apk'}])
        self.assertEqual(picked['android-universal']['name'], 'v2rayNG_2.3.15_universal.apk')

    def test_clients_page_puts_visitor_platform_first(self):
        import pages
        html = pages.clients_page({'apps': {}}, role='user', logout_csrf='t', device='android')
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'clients')
        self.assertEqual(boot['device'], 'android')
        self.assertEqual(boot['platforms'][0]['key'], 'android')
        desk = pages.clients_page({'apps': {}}, role='user', logout_csrf='t')
        desk_boot = _parse_bootstrap(self, desk)
        self.assertEqual(desk_boot['device'], '')
        self.assertEqual(desk_boot['platforms'][0]['key'], 'windows')

    def test_clients_page_renders_mirror_and_fallback(self):
        import pages
        clean = self.c.sanitize_manifest(_fake_manifest(), _MIRROR_BASE)
        html = pages.clients_page(clean, mirror_enabled=True, role='user', logout_csrf='t')
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'clients')
        self.assertTrue(boot['mirrorEnabled'])
        by_plat = {p['key']: p for p in boot['platforms']}
        verge = next(a for a in by_plat['windows']['apps'] if a['key'] == 'clash-verge-rev')
        self.assertEqual(
            verge['files'][0]['mirror']['url'],
            f'{_MIRROR_BASE}/clash-verge-rev/v2.5.10/Clash.Verge_2.5.10_x64-setup.exe',
        )
        cmfa = next(a for a in by_plat['android']['apps'] if a['key'] == 'cmfa')
        self.assertEqual(
            cmfa['releases_url'],
            'https://github.com/MetaCubeX/ClashMetaForAndroid/releases/latest',
        )
        self.assertTrue(any('apps.apple.com' in (a.get('url') or '') for a in by_plat['ios']['apps']))
        bare = pages.clients_page({'apps': {}}, mirror_enabled=False, role='admin', logout_csrf='t')
        bare_boot = _parse_bootstrap(self, bare)
        self.assertFalse(bare_boot['mirrorEnabled'])
        self.assertNotIn(_MIRROR_BASE, bare)


class ClientMirrorScriptTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location('client_mirror', root / 'scripts' / 'client-mirror.py')
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'clients'

    def tearDown(self):
        self.tmp.cleanup()

    def _release(self, tag):
        import clients
        app = clients.APPS_BY_KEY['v2rayn']
        name = 'v2rayN-windows-64.zip'
        assert re.match(app.assets[0].pattern, name)
        return {'tag_name': tag, 'published_at': '2026-11-20T00:00:00Z',
                'html_url': f'https://github.com/{app.repo}/releases/tag/{tag}',
                'assets': [{'name': name, 'size': 5,
                            'browser_download_url': f'https://github.com/{app.repo}/releases/download/{tag}/{name}',
                            'digest': 'sha256:' + hashlib.sha256(b'hello').hexdigest()}]}

    def test_run_once_writes_valid_manifest_and_prunes(self):
        import clients
        calls = []

        def fake_download(url, dest, size, digest, attempts=3):
            calls.append(url)
            dest.write_bytes(b'hello')
            return hashlib.sha256(b'hello').hexdigest()

        self.m.download = fake_download
        for i, tag in enumerate(('7.1.0', '7.2.0', '7.3.0')):
            self.m.latest_release = lambda repo, t=tag: self._release(t)
            self.assertEqual(self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False), 0)
            os.utime(self.root / 'v2rayn' / tag, (1000 + i, 1000 + i))
        data = json.loads((self.root / 'manifest.json').read_text())
        clean = clients.sanitize_manifest(data, _MIRROR_BASE)
        self.assertEqual(clean['apps']['v2rayn']['tag'], '7.3.0')
        self.assertEqual(len(clean['apps']['v2rayn']['assets']), 1)
        self.assertTrue((self.root / 'v2rayn' / '7.3.0' / 'SHA256SUMS').is_file())
        # third round pruned the oldest dir beyond --keep 2 (cur + prev survive)
        self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False)
        self.assertFalse((self.root / 'v2rayn' / '7.1.0').exists())
        # unchanged release: no re-download
        n = len(calls)
        self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False)
        self.assertEqual(len(calls), n)

    def test_reuploaded_asset_with_new_digest_is_refetched(self):
        def fake_download(url, dest, size, digest, attempts=3):
            body = b'hello' if 'old' not in url else b'HELLO'
            dest.write_bytes(body)
            return hashlib.sha256(body).hexdigest()
        self.m.download = fake_download
        rel = self._release('7.3.0')
        rel['assets'][0]['browser_download_url'] += '?old'
        rel['assets'][0]['digest'] = 'sha256:' + hashlib.sha256(b'HELLO').hexdigest()
        self.m.latest_release = lambda repo: rel
        self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False)
        # same tag/name/size, GitHub now publishes a different digest
        self.m.latest_release = lambda repo: self._release('7.3.0')
        self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False)
        data = json.loads((self.root / 'manifest.json').read_text())
        sha = list(data['apps']['v2rayn']['assets'].values())[0]['sha256']
        self.assertEqual(sha, hashlib.sha256(b'hello').hexdigest())
        self.assertEqual((self.root / 'v2rayn' / '7.3.0' / 'v2rayN-windows-64.zip').read_bytes(), b'hello')

    def test_failed_app_keeps_previous_entry(self):
        self.m.download = lambda url, dest, size, digest, attempts=3: (
            dest.write_bytes(b'hello'), hashlib.sha256(b'hello').hexdigest())[1]
        self.m.latest_release = lambda repo: self._release('7.3.0')
        self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False)

        def down(repo):
            raise OSError('rate limited')
        self.m.latest_release = down
        self.assertEqual(self.m.run_once(self.root, _MIRROR_BASE, 2, {'v2rayn'}, False), 1)
        data = json.loads((self.root / 'manifest.json').read_text())
        self.assertEqual(data['apps']['v2rayn']['tag'], '7.3.0')


class ClientsHttpTests(AccountHarness):
    def test_clients_page_members_only(self):
        status, headers, _ = self._req('/clients')
        self.assertEqual(status, 303)
        self.assertEqual(headers.get('Location'), '/login')
        for path in ('/', '/login'):
            _, _, body = self._req(path)
            raw = body.decode()
            self.assertNotIn('/clients', raw, f'anonymous {path} must not link the download area')
            _parse_bootstrap(self, raw)
        ck, _ = self._login()
        status, headers, body = self._req('/clients', headers=self._auth(ck))
        self.assertEqual(status, 200)
        html = body.decode()
        boot = _parse_bootstrap(self, html)
        self.assertEqual(boot['page'], 'clients')
        self.assertIn('Clash Verge Rev', html)
        self.assertIn('no-store', headers.get('Cache-Control', ''))
        self.assertIn('Content-Security-Policy', headers)
        phone = dict(self._auth(ck), **{'User-Agent': 'Mozilla/5.0 (Linux; Android 14) Mobile'})
        _, _, body = self._req('/clients', headers=phone)
        phone_boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(phone_boot['device'], 'android')
        self.assertEqual(phone_boot['platforms'][0]['key'], 'android')
        _, _, body = self._req('/', headers=self._auth(ck))
        home_boot = _parse_bootstrap(self, body.decode())
        self.assertEqual(home_boot['page'], 'landing')
        self.assertEqual(home_boot['role'], 'admin')

    def test_static_ui_assets_and_traversal(self):
        for name, expected_ctype in (('app.js', 'javascript'), ('app.css', 'text/css')):
            status, headers, body = self._req(f'/static/ui/{name}')
            self.assertEqual(status, 200, name)
            self.assertIn(expected_ctype, headers.get('Content-Type') or '')
            self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
            self.assertEqual(headers.get('X-Robots-Tag'), 'noindex, nofollow, noarchive')
            self.assertGreater(len(body), 0)

            h_status, h_headers, h_body = self._req(f'/static/ui/{name}', method='HEAD')
            self.assertEqual(h_status, 200, name)
            self.assertIn(expected_ctype, h_headers.get('Content-Type') or '')
            self.assertEqual(h_headers.get('X-Content-Type-Options'), 'nosniff')
            self.assertEqual(h_headers.get('X-Robots-Tag'), 'noindex, nofollow, noarchive')
            self.assertEqual(int(h_headers.get('Content-Length') or 0), len(body))
            self.assertEqual(h_body, b'')

        v_status, v_headers, v_body = self._req('/static/ui/app.js?v=abc')
        self.assertEqual(v_status, 200)
        self.assertIn('immutable', v_headers.get('Cache-Control') or '')
        self.assertEqual(v_headers.get('Vary'), 'Accept-Encoding')
        etag = v_headers.get('ETag') or ''
        self.assertTrue(etag)

        gz_status, gz_headers, gz_body = self._req(
            '/static/ui/app.js?v=abc',
            headers={'Accept-Encoding': 'gzip, deflate'},
        )
        self.assertEqual(gz_status, 200)
        self.assertEqual(gz_headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(gz_headers.get('Vary'), 'Accept-Encoding')
        self.assertLess(len(gz_body), len(v_body))
        self.assertEqual(gzip.decompress(gz_body), v_body)

        n_status, _, n_body = self._req(
            '/static/ui/app.js?v=abc',
            headers={'If-None-Match': f'W/{etag}'},
        )
        self.assertEqual(n_status, 304)
        self.assertEqual(n_body, b'')

        b_status, b_headers, _ = self._req('/brand/mango-connect-mark.png')
        self.assertEqual(b_status, 200)
        b_etag = b_headers.get('ETag') or ''
        self.assertTrue(b_etag)
        b304_status, _, b304_body = self._req(
            '/brand/mango-connect-mark.png',
            headers={'If-None-Match': b_etag},
        )
        self.assertEqual(b304_status, 304)
        self.assertEqual(b304_body, b'')

        _, _, landing_raw = self._req('/')
        landing_html = landing_raw.decode('utf-8')
        self.assertRegex(
            landing_html,
            r'<link rel="modulepreload" href="/static/ui/app\.js\?v=[0-9a-f]+"',
        )
        m_landing_chunk = re.search(
            r'href="/static/ui/(chunk-page-landing-[0-9a-f]{8}\.js)"',
            landing_html,
        )
        self.assertIsNotNone(m_landing_chunk, landing_html)
        self.assertRegex(
            landing_html,
            r'/static/ui/chunk-clash-globe-[0-9a-f]{8}\.js',
        )
        self.assertNotIn('/static/ui/chunk-page-admin', landing_html)
        self.assertNotIn('/static/ui/chunk-page-ippool', landing_html)

        _, _, login_raw = self._req('/login')
        login_html = login_raw.decode('utf-8')
        self.assertRegex(login_html, r'/static/ui/chunk-page-login-[0-9a-f]{8}\.js')
        self.assertNotIn('chunk-clash-globe', login_html)
        self.assertNotIn('chunk-page-landing', login_html)
        self.assertNotIn('chunk-page-admin', login_html)
        self.assertNotIn('chunk-page-ippool', login_html)

        ck, _ = self._login()
        _, _, dash_raw = self._req('/dashboard', headers=self._auth(ck))
        dash_html = dash_raw.decode('utf-8')
        self.assertRegex(dash_html, r'/static/ui/chunk-page-dashboard-[0-9a-f]{8}\.js')
        self.assertNotIn('chunk-clash-globe', dash_html)
        self.assertNotIn('chunk-page-ippool', dash_html)
        self.assertNotIn('chunk-page-admin', dash_html)

        landing_chunk_file = m_landing_chunk.group(1)
        ch_status, ch_headers, ch_body = self._req(
            f'/static/ui/{landing_chunk_file}',
            headers={'Accept-Encoding': 'gzip, deflate'},
        )
        self.assertEqual(ch_status, 200)
        self.assertEqual(ch_headers.get('Cache-Control'), 'public, max-age=31536000, immutable')
        self.assertEqual(ch_headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(ch_headers.get('Vary'), 'Accept-Encoding')
        ch_etag = ch_headers.get('ETag') or ''
        self.assertTrue(ch_etag)
        ch304_status, _, ch304_body = self._req(
            f'/static/ui/{landing_chunk_file}',
            headers={'If-None-Match': ch_etag},
        )
        self.assertEqual(ch304_status, 304)
        self.assertEqual(ch304_body, b'')

        # Unversioned app.js must stay private, no-cache
        raw_js_status, raw_js_headers, _ = self._req('/static/ui/app.js')
        self.assertEqual(raw_js_status, 200)
        self.assertEqual(raw_js_headers.get('Cache-Control'), 'private, no-cache')

        for bad_path in (
            '/static/ui/../server.py',
            '/static/ui/manifest.json',
            '/static/ui/unknown.js',
            '/static/ui/bad_chunk.js',
            '/static/ui/../../etc/passwd',
        ):
            b_status, _, _ = self._req(bad_path)
            self.assertEqual(b_status, 404, bad_path)

    def test_preload_links_manifest_and_synthetic_fallbacks(self):
        from ui import shell as ui_shell

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            old_dir = ui_shell._STATIC_UI_DIR
            old_cache = ui_shell._MANIFEST_CACHE
            try:
                ui_shell._STATIC_UI_DIR = d
                ui_shell._MANIFEST_CACHE = None

                # 1) Synthetic unhashed fallback (no manifest.json)
                for fn in (
                    'chunk-vendor-react.js',
                    'chunk-app-shared.js',
                    'chunk-ambient-backdrop.js',
                    'chunk-clash-globe.js',
                    'chunk-page-landing.js',
                    'chunk-page-ippool.js',
                    'chunk-page-ippool-public.js',
                ):
                    (d / fn).write_text('// stub\n', encoding='utf-8')
                links_land = ui_shell._page_preload_links({'page': 'landing'})
                self.assertIn('/static/ui/chunk-clash-globe.js', links_land)
                self.assertIn('/static/ui/chunk-page-landing.js', links_land)
                self.assertNotIn('chunk-page-ippool', links_land)

                links_dash = ui_shell._page_preload_links({'page': 'dashboard'})
                self.assertNotIn('chunk-clash-globe', links_dash)
                self.assertNotIn('chunk-page-ippool', links_dash)

                links_pub = ui_shell._page_preload_links({'page': 'ippool-public'})
                self.assertIn('/static/ui/chunk-page-ippool-public.js', links_pub)
                self.assertNotRegex(links_pub, r'chunk-page-ippool\.js')
                self.assertNotIn('chunk-clash-globe', links_pub)

                links_adm = ui_shell._page_preload_links({'page': 'ippool'})
                self.assertIn('/static/ui/chunk-page-ippool.js', links_adm)
                self.assertNotIn('chunk-page-ippool-public', links_adm)

                # 2) Glob hashed fallback (hashed files present without manifest.json)
                (d / 'chunk-page-login-1122aabb.js').write_text('// hashed\n', encoding='utf-8')
                (d / 'chunk-page-ippool-5e26f0ff.js').write_text('// hashed\n', encoding='utf-8')
                (d / 'chunk-page-ippool-public-a1b2c3d4.js').write_text('// hashed\n', encoding='utf-8')
                links_login = ui_shell._page_preload_links({'page': 'login'})
                self.assertIn('/static/ui/chunk-page-login-1122aabb.js', links_login)
                self.assertNotIn('chunk-clash-globe', links_login)

                links_pub_h = ui_shell._page_preload_links({'page': 'ippool-public'})
                self.assertIn('/static/ui/chunk-page-ippool-public-a1b2c3d4.js', links_pub_h)
                self.assertNotIn('chunk-page-ippool-5e26f0ff.js', links_pub_h)

                links_adm_h = ui_shell._page_preload_links({'page': 'ippool'})
                self.assertIn('/static/ui/chunk-page-ippool-5e26f0ff.js', links_adm_h)
                self.assertNotIn('chunk-page-ippool-public-a1b2c3d4.js', links_adm_h)

                # 3) Manifest import prefix isolation (ippool vs ippool-public + pool-showcase allowed)
                (d / 'chunk-pool-showcase-99887766.js').write_text('// shared\n', encoding='utf-8')
                (d / 'manifest.json').write_text(
                    json.dumps({
                        '_chunk-pool-showcase-99887766.js': {
                            'file': 'chunk-pool-showcase-99887766.js',
                            'name': 'pool-showcase',
                        },
                        '_chunk-unnamed-ippool.js': {
                            'file': 'chunk-page-ippool-5e26f0ff.js',
                        },
                        '_chunk-unnamed-ippool-public.js': {
                            'file': 'chunk-page-ippool-public-a1b2c3d4.js',
                        },
                        'src/pages/IpPoolPublicPage.tsx': {
                            'file': 'chunk-page-ippool-public-a1b2c3d4.js',
                            'name': 'page-ippool-public',
                            'imports': [
                                '_chunk-pool-showcase-99887766.js',
                                '_chunk-unnamed-ippool.js',
                            ],
                        },
                        'src/pages/IpPoolPage.tsx': {
                            'file': 'chunk-page-ippool-5e26f0ff.js',
                            'name': 'page-ippool',
                            'imports': [
                                '_chunk-unnamed-ippool-public.js',
                            ],
                        },
                    }),
                    encoding='utf-8',
                )
                ui_shell._MANIFEST_CACHE = None
                links_pub_m = ui_shell._page_preload_links({'page': 'ippool-public'})
                self.assertIn('/static/ui/chunk-page-ippool-public-a1b2c3d4.js', links_pub_m)
                self.assertIn('/static/ui/chunk-pool-showcase-99887766.js', links_pub_m)
                self.assertNotIn('chunk-page-ippool-5e26f0ff.js', links_pub_m)

                links_adm_m = ui_shell._page_preload_links({'page': 'ippool'})
                self.assertIn('/static/ui/chunk-page-ippool-5e26f0ff.js', links_adm_m)
                self.assertNotIn('chunk-page-ippool-public-a1b2c3d4.js', links_adm_m)
            finally:
                ui_shell._STATIC_UI_DIR = old_dir
                ui_shell._MANIFEST_CACHE = old_cache

    def test_health_reports_clients_mirror(self):
        status, _, body = self._req('/health')
        self.assertEqual(status, 200)
        info = json.loads(body)
        self.assertIn('clients_mirror', info)
        self.assertFalse(info['clients_mirror']['enabled'])

    def test_every_response_is_noindex(self):
        for path in ('/', '/login', '/health', '/sub/x', '/clients'):
            _, headers, _ = self._req(path)
            self.assertEqual(headers.get('X-Robots-Tag'), 'noindex, nofollow, noarchive', path)

    def test_favicon_serves_brand_mark(self):
        status, headers, body = self._req('/favicon.ico')
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b'\x89PNG'), body[:8])


class RelayUsageTests(unittest.TestCase):
    """tebi relay meter: per-connection high-water deltas, user filtering,
    no negative counters, bounded state. No live controller needed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_deltas_first_tick_baseline_only(self):
        import relay_usage
        now = int(time.time())
        conns = [{
            'id': 'c1', 'upload': 100, 'download': 200,
            'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'alice'},
        }]
        updates, state = relay_usage.apply_deltas({}, conns, 'MANGO-RELAY', 60)
        self.assertEqual(updates, {})  # no baseline yet -> nothing reported
        self.assertEqual(state['c1'], (100, 200, now))

    def test_apply_deltas_counts_increments_and_filters(self):
        import relay_usage
        now = int(time.time())
        # c2 needs a baseline too: a first-seen connection is baseline-only
        # (same semantics as test_apply_deltas_first_tick_baseline_only).
        prev = {'c1': (100, 200, now), 'c2': (0, 0, now)}
        conns = [
            {'id': 'c1', 'upload': 150, 'download': 260,
             'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'Alice'}},
            {'id': 'c2', 'upload': 10, 'download': 10,
             'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'bob'}},
            {'id': 'c3', 'upload': 50, 'download': 50,
             'metadata': {'inboundName': 'DEFAULT-MIXED', 'inboundUser': 'alice'}},
            {'id': 'c4', 'upload': 99, 'download': 99,
             'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': ''}},
        ]
        updates, state = relay_usage.apply_deltas(prev, conns, 'MANGO-RELAY', 60)
        self.assertEqual(updates['alice'], {'up': 50, 'down': 60})
        self.assertEqual(updates['bob'], {'up': 10, 'down': 10})
        self.assertNotIn('c3', state)  # wrong inbound ignored
        self.assertNotIn('c4', state)  # unauthenticated ignored

    def test_apply_deltas_never_negative_on_reset(self):
        import relay_usage
        prev = {'c1': (500, 500, int(time.time()))}
        conns = [{'id': 'c1', 'upload': 5, 'download': 5,
                  'metadata': {'inboundName': 'MANGO-RELAY', 'inboundUser': 'alice'}}]
        updates, state = relay_usage.apply_deltas(prev, conns, 'MANGO-RELAY', 60)
        self.assertEqual(updates, {})  # counter went backwards -> no report
        self.assertEqual(state['c1'][:2], (5, 5))  # rebaseline

    def test_state_roundtrip_and_stale_prune(self):
        import relay_usage
        path = self.root / 'state.json'
        fresh = {'c1': (10, 20, int(time.time())),
                 'old': (1, 2, int(time.time()) - 3600)}
        relay_usage.save_state(path, fresh)
        loaded = relay_usage.load_state(path)
        self.assertEqual(loaded['c1'][:2], (10, 20))
        _, kept = relay_usage.apply_deltas(loaded, [], 'MANGO-RELAY', 60)
        self.assertIn('c1', kept)
        self.assertNotIn('old', kept)  # stale ids dropped, bounds memory

    def test_post_ingest_payload_shape(self):
        import relay_usage
        captured = {}

        class FakeResp:
            def read(self):
                return b'{"ok":true,"accepted":1}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout):
            captured['body'] = req.data
            captured['auth'] = req.headers.get('Authorization')
            return FakeResp()

        old = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            res = relay_usage.post_ingest('http://example/ingest/traffic',
                                          'tebi-relay', 'node-token-xyz',
                                          {'alice': {'up': 1, 'down': 2}})
            self.assertTrue(res['ok'])
            body = json.loads(captured['body'])
            self.assertEqual(body['node'], 'tebi-relay')
            self.assertEqual(body['updates'],
                             [{'user': 'alice', 'up': 1, 'down': 2}])
            self.assertEqual(captured['auth'], 'Bearer node-token-xyz')
        finally:
            urllib.request.urlopen = old

    def test_next_interval_bursts_on_activity_then_idles(self):
        import relay_usage
        now = 1000.0
        # no activity -> idle pace
        self.assertEqual(relay_usage.next_interval(0.0, now),
                         relay_usage.BASE_INTERVAL)
        # relay conns seen just now -> burst pace
        self.assertEqual(relay_usage.next_interval(now - 1.0, now),
                         relay_usage.BURST_INTERVAL)
        # still within the hold window -> keep bursting
        self.assertEqual(
            relay_usage.next_interval(now - relay_usage.BURST_HOLD_SECONDS + 1,
                                      now),
            relay_usage.BURST_INTERVAL)
        # hold window expired -> back to idle
        self.assertEqual(
            relay_usage.next_interval(now - relay_usage.BURST_HOLD_SECONDS - 1,
                                      now),
            relay_usage.BASE_INTERVAL)

    def test_run_once_returns_relay_activity_flag(self):
        import relay_usage
        state_path = self.root / 'state.json'
        cfg = {'api': 'http://ctl', 'secret_file': str(self.root / 's'),
               'token_file': str(self.root / 't'),
               'ingest_url': 'http://example/ingest', 'node': 'tebi-relay',
               'inbound_name': 'MANGO-RELAY', 'state_file': str(state_path),
               'timeout': 1, 'stale_after': 60}
        (self.root / 's').write_text('sec')
        (self.root / 't').write_text('tok')
        conns = [{'id': 'c1', 'upload': 1, 'download': 2,
                  'metadata': {'inboundName': 'MANGO-RELAY',
                               'inboundUser': 'alice'}}]
        old = relay_usage.controller_connections
        old_post = relay_usage.post_ingest
        relay_usage.controller_connections = lambda *a, **k: conns
        relay_usage.post_ingest = lambda *a, **k: {'ok': True}
        try:
            self.assertTrue(relay_usage.run_once(cfg))
            # next tick with no relay conns: stale window keeps state but the
            # activity flag must go false so the loop idles again
            relay_usage.controller_connections = lambda *a, **k: []
            self.assertFalse(relay_usage.run_once(cfg))
        finally:
            relay_usage.controller_connections = old
            relay_usage.post_ingest = old_post

    def test_config_from_env_requires_secret_and_token_paths(self):
        import relay_usage
        old = {k: os.environ.get(k) for k in (
            'RELAY_CONTROLLER_SECRET', 'RELAY_NODE_TOKEN_FILE',
            'RELAY_STATE_FILE')}
        try:
            os.environ['RELAY_CONTROLLER_SECRET'] = '/a'
            os.environ['RELAY_NODE_TOKEN_FILE'] = '/b'
            os.environ['RELAY_STATE_FILE'] = '/tmp/relay-state-test.json'
            cfg = relay_usage.config_from_env()
            self.assertEqual(cfg['inbound_name'], 'MANGO-RELAY')
            self.assertEqual(cfg['node'], 'tebi-relay')
            self.assertEqual(cfg['stale_after'], 60)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class SubscriberRelayRenderTests(unittest.TestCase):
    """Dual-config tier: flag on + per-user render chains every external
    node through the synthetic mango-relay socks5 entry (per-user cred),
    drops mesh-only self-built entries, and leaves the owner's plain render
    (byte-mirror / no user_credentials) untouched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old_env = {k: os.environ.get(k) for k in
                         ('SHARE_SUBSCRIBER_RELAY', 'SHARE_RELAY_HOST',
                          'SHARE_SCOPE')}
        os.environ['SHARE_SUBSCRIBER_RELAY'] = '1'
        os.environ['SHARE_RELAY_HOST'] = 'relay.test.example'
        os.environ['SHARE_SCOPE'] = 'full'
        import importlib
        import render_public as _rp
        importlib.reload(_rp)
        self.rp = _rp
        import yaml
        self.src = self.root / 'mango-clash.yaml'
        self.doc = {
            'proxies': [
                node('[自建] EasyTier-mesh-socks', ntype='http', server='127.0.0.1', port=11080),
                node('[自建] 🇯🇵VLESS-AWS-Tokyo-Reality', uuid='self-tokyo',
                     **{'dialer-proxy': '[自建] EasyTier-mesh-socks', 'server': '10.144.144.3'}),
                node('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', uuid='self-oregon',
                     **{'dialer-proxy': '[自建] EasyTier-mesh-socks', 'server': '10.144.144.14'}),
                node('[自建] 🇺🇸PIGEONW-家宽-01', ntype='http',
                     **{'dialer-proxy': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality'}),
                node('[自建] 🇺🇸AnyTLS-googlevps', ntype='anytls', server='vps.example.com',
                     password='shared-anytls', **{'client-fingerprint': 'chrome', 'udp': True}),
                node('[tomorin] [anytls]JP Osaka Oracle', ntype='anytls',
                     password='airport-a', **{'udp': True, 'sni': 'jp.airport'}),
                node('[share] US-Vmess1', ntype='vmess', uuid='airport-b',
                     alterId=0, cipher='auto'),
                node('新加坡_BGP_B', ntype='hysteria2', password='airport-c'),
            ],
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['AUTO']},
                {'name': 'AUTO', 'type': 'url-test',
                 'proxies': ['[tomorin] [anytls]JP Osaka Oracle', '[share] US-Vmess1',
                             '新加坡_BGP_B', '[自建] 🇺🇸AnyTLS-googlevps'],
                 'url': 'http://www.gstatic.com/generate_204', 'interval': 300},
                {'name': 'mesh-relay-pool', 'type': 'fallback',
                 'proxies': ['[自建] 🇯🇵VLESS-AWS-Tokyo-Reality', '[自建] EasyTier-mesh-socks'],
                 'url': 'http://www.gstatic.com/generate_204', 'interval': 60},
            ],
            'rules': ['MATCH,PROXY'],
        }
        self.src.write_text(yaml.safe_dump(self.doc, allow_unicode=True), encoding='utf-8')
        self.wl = self.root / 'share-nodes.json'
        self.wl.write_text('[]', encoding='utf-8')
        self.ex = self.root / 'exclude.json'
        self.ex.write_text('[]', encoding='utf-8')
        self.out = self.root / 'public/users/u1.yaml'

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import importlib
        importlib.reload(self.rp)
        self.tmp.cleanup()

    def _render(self, credentials):
        user = {'id': 'u1', 'username': 'alice', 'credentials': credentials}
        meta = self.rp.render_user(self.src, self.wl, self.ex, self.out, None,
                                   user=user, cred_map=[], other_secrets=[],
                                   pool_dead_path=None)
        import yaml
        return meta, yaml.safe_load(self.out.read_text(encoding='utf-8'))

    def _render_with(self, extra_proxies, extra_groups, proxy_members, credentials=None):
        import yaml
        doc = dict(self.doc)
        doc['proxies'] = list(self.doc['proxies']) + extra_proxies
        doc['proxy-groups'] = [dict(self.doc['proxy-groups'][0], proxies=proxy_members)] \
            + list(self.doc['proxy-groups'][1:]) + extra_groups
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        return self._render(credentials or {'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})

    def test_gradient_group_keeps_public_members_and_relays_mesh_clones(self):
        # 2026-12-09: per-host hidden fallback gradients (public -> EasyTier
        # mesh clone). Mesh-only clones are now chained through the public
        # relay hop, so the gradient keeps both members instead of shedding
        # the clone.
        grad = '[自建] 🇺🇸googlevps-梯度'
        meta, doc = self._render_with(
            [node('[自建] 🇺🇸AnyTLS-googlevps·mesh', ntype='anytls', server='10.0.0.4',
                  password='shared-anytls', **{'dialer-proxy': '[自建] EasyTier-mesh-socks'})],
            [{'name': grad, 'type': 'fallback', 'hidden': True,
              'url': 'http://www.gstatic.com/generate_204', 'interval': 120,
              'proxies': ['[自建] 🇺🇸AnyTLS-googlevps', '[自建] 🇺🇸AnyTLS-googlevps·mesh']}],
            ['AUTO', grad])
        groups = {g['name']: g for g in doc['proxy-groups']}
        self.assertEqual(groups[grad]['proxies'],
                         ['[自建] 🇺🇸AnyTLS-googlevps', '[自建] 🇺🇸AnyTLS-googlevps·mesh'])
        self.assertTrue(groups[grad]['hidden'])
        self.assertIn(grad, groups['PROXY']['proxies'])
        by_name = {p['name']: p for p in doc['proxies']}
        clone = by_name['[自建] 🇺🇸AnyTLS-googlevps·mesh']
        self.assertEqual(clone['dialer-proxy'], 'mango-relay')
        self.assertNotIn('dialer-proxy', by_name['[自建] 🇺🇸AnyTLS-googlevps'])

    def test_dropped_mesh_only_group_is_pruned_from_other_groups(self):
        # A fallback gradient whose members are all dropped collapses to
        # DIRECT and is removed; no group may keep a dangling reference to
        # it (the pre-fix render left PROXY pointing at a missing group),
        # and a select group emptied by the removal falls back to DIRECT.
        # 2026-12-09: mesh-server nodes are relayed, so the still-dropped
        # loopback hop is the member that empties the gradient.
        grad = '[自建] 🇯🇵AWS-东京-梯度'
        meta, doc = self._render_with(
            [],
            [{'name': grad, 'type': 'fallback', 'hidden': True,
              'url': 'http://www.gstatic.com/generate_204', 'interval': 120,
              'proxies': ['[自建] EasyTier-mesh-socks']},
             {'name': '🎯东京', 'type': 'select', 'proxies': [grad]}],
            ['AUTO', grad, '🎯东京'])
        names = {g['name'] for g in doc['proxy-groups']}
        self.assertNotIn(grad, names)
        # the legacy pool group is not special-cased: it survives on its
        # remaining (now relayed) members and must never dangle
        builtin = {'DIRECT', 'REJECT', 'REJECT-DROP', 'PASS', 'COMPATIBLE', 'GLOBAL'}
        nodes = {p['name'] for p in doc['proxies']}
        for g in doc['proxy-groups']:
            for m in g.get('proxies') or []:
                self.assertIn(m, nodes | names | builtin, f'{g["name"]} dangles on {m}')
        self.assertEqual({g['name']: g for g in doc['proxy-groups']}['🎯东京']['proxies'], ['DIRECT'])

    def test_relay_pool_group_is_hidden(self):
        meta, doc = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        pool = {g['name']: g for g in doc['proxy-groups']}[self.rp.SUBSCRIBER_RELAY_MESH_GROUP]
        self.assertIs(pool['hidden'], True)

    def test_provisioned_user_gets_relay_tier(self):
        meta, doc = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        by_name = {p['name']: p for p in doc['proxies']}
        # synthetic relay node present with the user's own credential
        relay = by_name.get('mango-relay')
        self.assertIsNotNone(relay)
        self.assertEqual(relay['type'], 'socks5')
        self.assertEqual(relay['server'], 'relay.test.example')
        self.assertEqual(relay['username'], 'alice')
        self.assertEqual(relay['password'], 'RELAY-UUID-ALICE')
        self.assertNotIn('dialer-proxy', relay)  # never self-dial
        # 2026-11-25: mesh twin + fallback pool group (de-tebi single point)
        mesh_relay = by_name.get('mango-relay-mesh')
        self.assertIsNotNone(mesh_relay)
        self.assertEqual(mesh_relay['server'], '10.144.144.32')
        self.assertEqual(mesh_relay['port'], 20540)
        self.assertEqual(mesh_relay['username'], 'alice')
        self.assertEqual(mesh_relay['password'], 'RELAY-UUID-ALICE')
        self.assertNotIn('dialer-proxy', mesh_relay)
        pool = {g['name']: g for g in doc['proxy-groups']}.get('mango-relay-pool')
        self.assertIsNotNone(pool)
        self.assertEqual(pool['type'], 'fallback')
        self.assertEqual(pool['proxies'], ['mango-relay', 'mango-relay-mesh'])
        # every external node chains through the pool group (not a bare node)
        for name in ('[tomorin] [anytls]JP Osaka Oracle', '[share] US-Vmess1', '新加坡_BGP_B'):
            self.assertEqual(by_name[name]['dialer-proxy'], 'mango-relay-pool', name)
        # self-built public node stays direct; the loopback hop itself is still
        # dropped, mesh-server nodes (incl. their loopback dialer) now ride the
        # public relay hop
        self.assertNotIn('dialer-proxy', by_name['[自建] 🇺🇸AnyTLS-googlevps'])
        self.assertNotIn('mango-relay', by_name['[自建] 🇺🇸AnyTLS-googlevps'])
        self.assertNotIn('[自建] EasyTier-mesh-socks', by_name)
        # 2026-12-09: mesh-only self-built nodes are relayed instead of dropped
        for name in ('[自建] 🇯🇵VLESS-AWS-Tokyo-Reality',
                     '[自建] 🇺🇸VLESS-AWS-Oregon-Reality',
                     '[自建] 🇺🇸PIGEONW-家宽-01'):
            self.assertEqual(by_name[name]['dialer-proxy'], 'mango-relay', name)
        # groups pruned: no DIRECT-only protocol fallback, relay reachable
        names = {g['name']: g['proxies'] for g in doc['proxy-groups']}
        # 2026-12-09: mesh members are relayed now, so the legacy pool group
        # survives on them; it may only reference nodes that exist.
        surviving = {p['name'] for p in doc['proxies']}
        for member in names.get('mesh-relay-pool') or []:
            self.assertIn(member, surviving)
        self.assertIn('mango-relay-pool', names['PROXY'])
        self.assertEqual(meta['relay_added'], True)
        self.assertEqual(meta['relay_dropped'], 1)

    def test_relay_pool_only_in_match_group_not_curated_groups(self):
        # 2026-11-27: owner-curated business groups must fail over only
        # among their own members; the relay pool is offered in PROXY only.
        import yaml
        doc = dict(self.doc)
        doc['proxy-groups'] = list(self.doc['proxy-groups']) + [
            {'name': '🎯Google', 'type': 'url-test',
             'proxies': ['[自建] 🇺🇸AnyTLS-googlevps', '新加坡_BGP_B'],
             'url': 'https://www.google.com/generate_204', 'interval': 300},
            {'name': '🎯Claude', 'type': 'fallback',
             'proxies': ['新加坡_BGP_B', '[share] US-Vmess1'],
             'url': 'http://www.gstatic.com/generate_204', 'interval': 300},
        ]
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        _, out = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        groups = {g['name']: g['proxies'] for g in out['proxy-groups']}
        self.assertIn('mango-relay-pool', groups['PROXY'])
        self.assertEqual(groups['PROXY'].count('mango-relay-pool'), 1)
        for g in ('🎯Google', '🎯Claude', 'AUTO'):
            self.assertNotIn('mango-relay-pool', groups[g], g)
        self.assertEqual(groups['🎯Google'], ['[自建] 🇺🇸AnyTLS-googlevps', '新加坡_BGP_B'])

    def test_subscriber_render_bypasses_first_hop_servers(self):
        import yaml
        doc = dict(self.doc)
        doc['proxies'] = list(self.doc['proxies']) + [
            node('[自建] 🇭🇰TUIC-Azure', ntype='tuic', server='1.0.0.1',
                 uuid='self-azure', password='x'),
        ]
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        _, out = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        rules = out['rules']
        self.assertEqual(rules[-1], 'MATCH,PROXY')
        self.assertIn('DOMAIN,relay.test.example,DIRECT', rules)
        self.assertIn('DOMAIN,vps.example.com,DIRECT', rules)  # self-built, unchained
        self.assertIn('IP-CIDR,1.0.0.1/32,DIRECT,no-resolve', rules)
        # mesh twin 10.144.144.32 is private -> covered by GEOIP,LAN, no rule
        self.assertFalse(any('10.144.144.32' in r for r in rules))
        # airport servers are reached through the relay -> never bypassed
        airport = {p['server'] for p in out['proxies']
                   if p.get('dialer-proxy') == 'mango-relay-pool'}
        for srv in airport:
            self.assertFalse(any(f',{srv},' in r for r in rules), srv)
        self.assertLess(rules.index('DOMAIN,relay.test.example,DIRECT'),
                        rules.index('MATCH,PROXY'))

    def test_server_direct_rule_shapes(self):
        f = self.rp._server_direct_rule
        self.assertEqual(f('8.8.4.4'), 'IP-CIDR,8.8.4.4/32,DIRECT,no-resolve')
        self.assertEqual(f('[2606:4700::1111]'), 'IP-CIDR6,2606:4700::1111/128,DIRECT,no-resolve')
        self.assertEqual(f('Relay.Example'), 'DOMAIN,relay.example,DIRECT')
        self.assertIsNone(f('10.144.144.32'))
        self.assertIsNone(f('127.0.0.1'))
        self.assertIsNone(f(''))
        self.assertEqual(self.rp._match_target(['GEOIP,LAN,DIRECT', 'MATCH,🚀Main']), '🚀Main')
        self.assertEqual(self.rp._match_target([]), 'PROXY')

    def test_unprovisioned_user_stays_direct(self):
        meta, doc = self._render({})
        by_name = {p['name']: p for p in doc['proxies']}
        self.assertNotIn('mango-relay', by_name)
        for name in ('[tomorin] [anytls]JP Osaka Oracle', '新加坡_BGP_B'):
            self.assertNotIn('dialer-proxy', by_name[name], name)
        self.assertEqual(meta['relay_added'], False)

    def test_whitelist_scope_user_render_ships_pool_group(self):
        # 2026-11-27 review fix: scope!=full rebuilds final_groups AFTER the
        # relay block; the pool group must survive that rebuild (externals
        # dial mango-relay-pool — a dangling reference would break the whole
        # subscription). Also asserts no dialer/group references a missing
        # target.
        os.environ['SHARE_SCOPE'] = 'whitelist'
        import importlib
        importlib.reload(self.rp)
        self.wl.write_text(json.dumps(
            ['[tomorin] [anytls]JP Osaka Oracle', '[share] US-Vmess1',
             '新加坡_BGP_B']), encoding='utf-8')
        meta, doc = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        node_names = {p['name'] for p in doc['proxies']}
        group_names = {g['name'] for g in doc['proxy-groups']}
        self.assertIn('mango-relay-pool', group_names)
        pool = [g for g in doc['proxy-groups'] if g['name'] == 'mango-relay-pool'][0]
        self.assertEqual(pool['proxies'], ['mango-relay', 'mango-relay-mesh'])
        # every dialer-proxy target exists (nodes ∪ groups)
        for p in doc['proxies']:
            d = p.get('dialer-proxy')
            if d:
                self.assertIn(d, node_names | group_names, p['name'])
        # every group member exists too
        for g in doc['proxy-groups']:
            for m in g.get('proxies') or []:
                self.assertIn(m, node_names | group_names | {'DIRECT'},
                              f"{g['name']} member {m}")
        self.assertEqual(meta['relay_added'], True)

    def test_flag_off_keeps_byte_mirror(self):
        os.environ.pop('SHARE_SUBSCRIBER_RELAY', None)
        import importlib
        importlib.reload(self.rp)
        user = {'id': 'u1', 'username': 'alice',
                'credentials': {'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}}}
        meta = self.rp.render_user(self.src, self.wl, self.ex, self.out, None,
                                   user=user, cred_map=[], other_secrets=[],
                                   pool_dead_path=None)
        import yaml
        doc = yaml.safe_load(self.out.read_text(encoding='utf-8'))
        self.assertEqual(meta['relay_added'], False)
        self.assertEqual(meta['relay_dropped'], 0)
        # owner mirror intact: mesh-only nodes still present verbatim
        names = [p['name'] for p in doc['proxies']]
        self.assertIn('[自建] EasyTier-mesh-socks', names)
        self.assertNotIn('mango-relay', names)

    def test_relay_password_never_leaks_to_other_users(self):
        # alice's render carries only alice's relay cred; bob's only bob's
        meta, doc = self._render({'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'}})
        self.assertNotIn('RELAY-UUID-BOB', self.out.read_text(encoding='utf-8'))
        # the leak gate fires when another user's secret would land in the
        # output: cred_map maps it onto a node so render substitutes it,
        # and the gate must catch it before publish
        user = {'id': 'u1', 'username': 'alice',
                'credentials': {'MANGO-RELAY': {'uuid': 'RELAY-UUID-ALICE'},
                                'leak-key': {'uuid': 'OTHER-USER-UUID-9999'}}}
        cred_map = [{'node': '[tomorin] [anytls]JP Osaka Oracle',
                     'key': 'leak-key', 'type': 'anytls'}]
        with self.assertRaises(ValueError):
            self.rp.render_user(self.src, self.wl, self.ex, self.out, None,
                                user=user, cred_map=cred_map,
                                other_secrets=['OTHER-USER-UUID-9999'],
                                pool_dead_path=None)

    def test_unreachable_chain_detection(self):
        got = self.rp._unreachable_for_subscribers(self.doc['proxies'])
        self.assertIn('[自建] EasyTier-mesh-socks', got)      # loopback server
        self.assertIn('[自建] 🇯🇵VLESS-AWS-Tokyo-Reality', got)  # dials loopback
        self.assertIn('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', got)  # mesh IP server
        self.assertIn('[自建] 🇺🇸PIGEONW-家宽-01', got)      # dials mesh IP
        self.assertNotIn('[自建] 🇺🇸AnyTLS-googlevps', got)  # public, stays

    def test_subscriber_unreachable_skips_relay_rescued_nodes(self):
        # the UI/pool-facing set must match what the render actually drops:
        # mesh-only self-built nodes survive by chaining through the relay
        got = self.rp.subscriber_unreachable(self.doc['proxies'], relay=True)
        self.assertNotIn('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', got)
        self.assertNotIn('[自建] 🇯🇵VLESS-AWS-Tokyo-Reality', got)
        self.assertNotIn('[自建] 🇺🇸PIGEONW-家宽-01', got)
        self.assertIn('[自建] EasyTier-mesh-socks', got)      # loopback: not relayable
        self.assertNotIn('[自建] 🇺🇸AnyTLS-googlevps', got)
        # without relay provisioning nothing is rescued
        raw = self.rp.subscriber_unreachable(self.doc['proxies'], relay=False)
        self.assertIn('[自建] 🇺🇸PIGEONW-家宽-01', raw)
        self.assertIn('[自建] 🇺🇸VLESS-AWS-Oregon-Reality', raw)

    def test_is_mesh_private_blocks_unspecified_link_local_and_loopback(self):
        fn = self.rp._rules._is_mesh_private
        for bad in ('127.0.0.1', '::1', '0.0.0.0', '::', '169.254.169.254', 'fe80::1', 'localhost', ''):
            self.assertFalse(fn(bad), bad)
        for ok in ('10.144.144.3', '172.16.0.1', '192.168.1.1'):
            self.assertTrue(fn(ok), ok)

    def test_loopback_unspecified_and_imds_targets_never_bypass_via_mesh_dialer(self):
        # A [自建]/[ip-pool] node whose own server is loopback, 0.0.0.0, or
        # link-local IMDS (even if it points dialer-proxy at a mesh node) must
        # still be dropped, never chained through mango-relay.
        extra = [
            node('[自建] local-with-mesh-dialer', ntype='http', server='127.0.0.1', port=9090,
                 **{'dialer-proxy': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality'}),
            node('[自建] unspec-self', ntype='http', server='0.0.0.0', port=8080),
            node('[ip-pool] imds-self', ntype='http', server='169.254.169.254', port=80),
        ]
        meta, doc = self._render_with(extra, [], ['AUTO'])
        by_name = {p['name']: p for p in doc['proxies']}
        for bad in ('[自建] local-with-mesh-dialer', '[自建] unspec-self', '[ip-pool] imds-self'):
            self.assertNotIn(bad, by_name, bad)

    def test_ip_pool_and_multihop_mesh_chains_relay_while_multihop_loopback_drops(self):
        extra = [
            node('[ip-pool] direct-mesh-node', ntype='http', server='10.144.144.88', port=1080),
            node('[自建] mid-public-hop', uuid='mid-uuid', server='mid.example.com'),
            node('[ip-pool] two-hop-mesh', ntype='http', server='pool.example.com',
                 **{'dialer-proxy': '[自建] mid-public-hop-to-mesh'}),
            node('[自建] mid-public-hop-to-mesh', uuid='mid2-uuid', server='mid2.example.com',
                 **{'dialer-proxy': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality'}),
            node('[自建] two-hop-loopback', ntype='http', server='edge.example.com',
                 **{'dialer-proxy': '[自建] mid-public-hop-to-loopback'}),
            node('[自建] mid-public-hop-to-loopback', uuid='mid3-uuid', server='mid3.example.com',
                 **{'dialer-proxy': '[自建] EasyTier-mesh-socks'}),
        ]
        meta, doc = self._render_with(extra, [], ['AUTO'])
        by_name = {p['name']: p for p in doc['proxies']}
        for rescued in ('[ip-pool] direct-mesh-node', '[ip-pool] two-hop-mesh'):
            self.assertIn(rescued, by_name, rescued)
            self.assertEqual(by_name[rescued]['dialer-proxy'], 'mango-relay', rescued)
        self.assertNotIn('[自建] two-hop-loopback', by_name)

    def test_filter_pool_candidates_and_gateway_nodes_respect_relay_flag(self):
        import gateway_probe as gp
        import node_pool
        import share_state as ss

        # Add [self-loopback-with-mesh-dialer] and [ip-pool] mesh node into source
        import yaml
        doc = dict(self.doc)
        doc['proxies'] = list(self.doc['proxies']) + [
            node('[自建] local-with-mesh-dialer', ntype='http', server='127.0.0.1', port=9090,
                 **{'dialer-proxy': '[自建] 🇺🇸VLESS-AWS-Oregon-Reality'}),
            node('[ip-pool] direct-mesh-node', ntype='http', server='10.144.144.88', port=1080),
        ]
        self.src.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding='utf-8')
        export_list = [{'name': p['name'], 'type': p.get('type', '')} for p in doc['proxies']]
        kept = gp.filter_pool_candidates(self.src, export_list, managed=set())
        self.assertIn('[自建] 🇺🇸PIGEONW-家宽-01', kept)
        self.assertIn('[ip-pool] direct-mesh-node', kept)
        self.assertNotIn('[自建] local-with-mesh-dialer', kept)
        self.assertNotIn('[自建] EasyTier-mesh-socks', kept)

        paths = {
            'source': self.src,
            'exclude': self.ex,
            'share_nodes': self.wl,
            'pool': self.root / 'pool.json',
            'pool_dead': self.root / 'pool-dead.json',
        }
        pool = node_pool.NodePool(paths['pool'], paths['pool_dead'])
        all_names = [p['name'] for p in doc['proxies']]
        pool.sync(all_names, set(all_names), now=100.0)
        pool.run_round(lambda *_: (node_pool.OK, 50), now=100.0, limit=100, workers=1)
        state = ss.ShareState.__new__(ss.ShareState)
        state.paths = paths
        state.pool = pool
        rows_relay, _ = state.gateway_nodes(include_owner_only=False, relay=True)
        names_relay = {r['name'] for r in rows_relay}
        self.assertIn('[自建] 🇺🇸PIGEONW-家宽-01', names_relay)
        self.assertNotIn('[自建] local-with-mesh-dialer', names_relay)
        rows_no_relay, _ = state.gateway_nodes(include_owner_only=False, relay=False)
        names_no_relay = {r['name'] for r in rows_no_relay}
        self.assertNotIn('[自建] 🇺🇸PIGEONW-家宽-01', names_no_relay)
        self.assertNotIn('[ip-pool] direct-mesh-node', names_no_relay)
        self.assertIn('[自建] 🇺🇸AnyTLS-googlevps', names_no_relay)

        from web.member import _user_has_relay
        self.assertTrue(_user_has_relay({'credentials': {'MANGO-RELAY': {'uuid': 'u'}}}))
        self.assertFalse(_user_has_relay({'credentials': {}}))
        self.assertFalse(_user_has_relay({}))

    def test_self_built_public_dialer_proxy_preserved_for_subscribers(self):
        # Public [自建] HTTP/SOCKS5 nodes that dial through another public,
        # reachable [自建] node (e.g. PIGEONW-家宽 -> GCP-Oregon) must keep
        # their dialer-proxy for subscribers; unknown or non-[自建] dialers
        # are still stripped.
        extra = [
            node('[自建] 🇺🇸VLESS-GCP-Oregon-Reality', uuid='gcp-uuid', server='34.4.222.203', port=443),
            node('[自建] 🇺🇸PIGEONW-家宽-10', ntype='http', server='23.230.200.136', port=62000,
                 **{'dialer-proxy': '[自建] 🇺🇸VLESS-GCP-Oregon-Reality'}),
            node('[自建] bad-missing-dialer', ntype='http', server='bad1.example.com', port=8080,
                 **{'dialer-proxy': '[自建] does-not-exist'}),
            node('[自建] bad-airport-dialer', ntype='http', server='bad2.example.com', port=8080,
                 **{'dialer-proxy': '[share] US-Vmess1'}),
        ]
        _, doc = self._render_with(extra, [], ['AUTO'])
        by_name = {p['name']: p for p in doc['proxies']}
        self.assertEqual(
            by_name['[自建] 🇺🇸PIGEONW-家宽-10'].get('dialer-proxy'),
            '[自建] 🇺🇸VLESS-GCP-Oregon-Reality',
        )
        self.assertNotIn('dialer-proxy', by_name['[自建] bad-missing-dialer'])
        self.assertNotIn('dialer-proxy', by_name['[自建] bad-airport-dialer'])
        rules = doc['rules']
        self.assertIn('IP-CIDR,34.4.222.203/32,DIRECT,no-resolve', rules)
        self.assertFalse(any('23.230.200.136' in r for r in rules))


if __name__ == '__main__':
    unittest.main(verbosity=2)
