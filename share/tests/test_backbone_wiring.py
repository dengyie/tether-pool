#!/usr/bin/env python3
"""Phase-2 backbone wiring: server.py integration of the two new modules.

Covers the cross-module seams that the unit suites do not:
  * /ingest/traffic batch_id pass-through -> idempotent double delivery
  * an idempotent batch over the per-report cap is rejected (400), not truncated
  * SHARE_BACKBONE_INGRESS pilot gate -> entry nodes appear only for pilots

Reuses AccountHarness (real HTTP server, isolated SHARE_STATE_DIR).
"""

import json
import io
import os
import re
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from test_share import AccountHarness


class BackboneIngestWiringTests(AccountHarness):
    def _node_token(self):
        import tokens as tk
        _, token = tk.create_token(tk.nodes_file(), 'node-a')
        return token

    def _ingest(self, token, payload):
        return self._req(
            '/ingest/traffic',
            data=json.dumps(payload).encode(),
            headers={'Authorization': f'Bearer {token}',
                     'Content-Type': 'application/json'})

    def test_batch_id_makes_ingest_idempotent(self):
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')
        node_token = self._node_token()
        payload = {'node': 'n1', 'batch_id': 'b-1',
                   'updates': [{'user': 'demo1', 'up': 100, 'down': 900}]}

        status, _, body = self._ingest(node_token, payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['accepted'], 1)

        # identical replay: deduplicated, quota untouched
        status, _, body = self._ingest(node_token, payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'ok': True, 'accepted': 0,
                                            'skipped': [], 'duplicate': True})

        status, headers, _ = self._req(f'/sub/{demo_token}')
        self.assertIn('download=1000', headers.get('subscription-userinfo'))

    def test_batch_over_cap_is_rejected_not_truncated(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf, quota_gb='1')
        node_token = self._node_token()
        updates = [{'user': 'demo1', 'up': 1, 'down': 1} for _ in range(1001)]
        status, _, body = self._ingest(
            node_token, {'batch_id': 'b-big', 'updates': updates})
        self.assertEqual(status, 400)
        self.assertIn('shard', json.loads(body)['error'])

    def test_invalid_byte_line_is_skipped(self):
        ck, csrf = self._login()
        self._create_demo_user(ck, csrf, quota_gb='1')
        node_token = self._node_token()
        status, _, body = self._ingest(node_token, {'updates': [
            {'user': 'demo1', 'up': 'oops', 'down': 5},
            {'user': 'demo1', 'up': 1, 'down': 2}]})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result['accepted'], 1)
        self.assertIn({'user': 'demo1', 'reason': 'invalid'}, result['skipped'])


class BackboneIngressPilotTests(AccountHarness):
    ENTRY = {
        'entry_id': 'hk-1', 'region': 'hk', 'protocol': 'vless_reality',
        'server': 'entry.example.com', 'port': 443, 'sni': 'www.example.com',
        'public_key': 'jNXHt1yRo0vDuchQlIP6Z0ZvjT3KtzVI-T4E7RoLJS0',
        'short_id': 'a1b2c3d4',
    }

    def _pilot_env(self, pilots='demo1'):
        os.environ['SHARE_BACKBONE_INGRESS'] = '1'
        os.environ['SHARE_BACKBONE_PILOT_USERS'] = pilots
        os.environ['SHARE_BACKBONE_API_BASE'] = 'http://127.0.0.1:1'

    def tearDown(self):
        for key in ('SHARE_BACKBONE_INGRESS', 'SHARE_BACKBONE_PILOT_USERS',
                    'SHARE_BACKBONE_API_BASE'):
            os.environ.pop(key, None)
        super().tearDown()

    def _patch_manifest(self):
        import ingress
        self._orig = ingress.fetch_manifest
        ingress.fetch_manifest = lambda cfg, **kw: ([dict(self.ENTRY)], 'fresh', 'test')
        self.addCleanup(lambda: setattr(ingress, 'fetch_manifest', self._orig))

    def test_startup_manifest_probe_failure_is_non_blocking(self):
        import ingress
        import server as srv

        os.environ['SHARE_BACKBONE_INGRESS'] = '1'
        os.environ['SHARE_BACKBONE_API_BASE'] = 'http://127.0.0.1:1'
        output = io.StringIO()
        with patch.object(ingress, 'fetch_manifest', return_value=([], 'unavailable', 'error:timeout')):
            with redirect_stdout(output):
                srv.probe_manifest_at_startup()
        self.assertIn('startup probe failed', output.getvalue())
        self.assertIn('continuing without ingress entries', output.getvalue())

    def test_start_manifest_probe_returns_before_network_probe_finishes(self):
        import ingress
        import server as srv

        os.environ['SHARE_BACKBONE_INGRESS'] = '1'
        entered = threading.Event()
        release = threading.Event()

        def slow_probe(*args, **kwargs):
            entered.set()
            release.wait(2.0)
            return [], 'unavailable', 'error:timeout'

        with patch.object(ingress, 'fetch_manifest', side_effect=slow_probe):
            started = time.monotonic()
            srv.start_manifest_probe()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5)
            self.assertTrue(entered.wait(0.5))
        release.set()

    def test_pilot_user_gets_entry_nodes_and_others_do_not(self):
        self._patch_manifest()
        self._pilot_env(pilots='demo1')
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')

        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn('[入口] hk-hk-1', text)
        self.assertIn('mango-ingress', text)
        # the entry's per-user credential is derived, not a shared secret
        self.assertNotIn('MANGO-RELAY', text)

        # a second user outside the pilot list never sees the entry
        status, _, body = self._req('/admin/users', data=(
            f'csrf={csrf}&username=other1&password=otherpass123&quota_gb=1'
            '&expire_days=0&reset_day=1&notes=').encode(),
            headers=self._auth(ck))
        self.assertEqual(status, 200)
        other_token = re.search(rb'/sub/([A-Za-z0-9_-]+)', body).group(1).decode()
        status, _, body = self._req(f'/sub/{other_token}')
        self.assertEqual(status, 200)
        self.assertNotIn('[入口]', body.decode())

    def test_feature_off_is_byte_identical(self):
        """Disabled (default) renders carry no entry nodes at all."""
        self._patch_manifest()  # patched but feature stays off
        os.environ.pop('SHARE_BACKBONE_INGRESS', None)
        os.environ['SHARE_BACKBONE_PILOT_USERS'] = 'demo1'
        ck, csrf = self._login()
        demo_token = self._create_demo_user(ck, csrf, quota_gb='1')
        status, _, body = self._req(f'/sub/{demo_token}')
        self.assertEqual(status, 200)
        self.assertNotIn('[入口]', body.decode())


if __name__ == '__main__':
    unittest.main()
