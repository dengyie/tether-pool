#!/usr/bin/env python3
"""Node-agent reliability tests: spool/dedupe ids/drain/backlog/sharding.

Loads agent.py straight from the repo path without grpcio (the module defers
that import), isolates the spool dir in a tempdir and stubs out the network.
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

AGENT_PATH = (Path(__file__).resolve().parent.parent / 'scripts'
              / 'node-agent' / 'agent.py')


class AgentReliabilityTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('node_agent_under_test', AGENT_PATH)
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'spool'
        self.state.mkdir()
        self.env = mock.patch.dict(os.environ, {'AGENT_STATE_DIR': str(self.state)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.agent._DRAIN_BACKOFF.update, failures=0, next_at=0.0)
        self.agent.query_stats = mock.Mock(return_value={'alice': (10, 20)})

    def _updates(self, n):
        return [{'user': f'u{i}', 'up': 1, 'down': 2} for i in range(n)]

    def _pending(self, batch_id, updates=None):
        return self.agent.write_pending(
            self.state, 'n1', updates if updates is not None else self._updates(2),
            batch_id, created=1000.0)

    # -- spool & ids ---------------------------------------------------------

    def test_batch_id_unique_per_collection(self):
        ids = []

        def fake_post(base, token, node, updates, batch_id=None, meta=None):
            ids.append(batch_id)
            return len(updates), ''

        self.agent.post_ingest = fake_post
        for _ in range(2):
            result = self.agent.run_cycle(None, 'http://station', 'tok', 'n1')
            self.assertEqual(result['accepted'], 1)
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(list(self.state.glob('pending-*.json')), [])

    def test_spool_writes_atomic_record_without_temp_leftovers(self):
        path = self._pending('batch-1')
        self.assertEqual(path.name, 'pending-batch-1.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(data['batch_id'], 'batch-1')
        self.assertEqual(data['node'], 'n1')
        self.assertEqual(data['created'], 1000)
        self.assertEqual(data['updates'], self._updates(2))
        self.assertEqual(list(self.state.glob('*.tmp')), [])

    # -- drain / backoff -----------------------------------------------------

    def test_successful_drain_deletes_pending_file(self):
        path = self._pending('batch-2')
        self.agent.post_ingest = mock.Mock(return_value=(9, ''))
        result = self.agent.drain_pending('http://station', 'tok', 'n1', self.state)
        self.assertEqual((result['files'], result['sent'], result['accepted']), (1, 1, 9))
        self.assertTrue(result['ok'])
        self.assertFalse(path.exists())

    def test_failed_drain_keeps_file_and_defers_next_round(self):
        path = self._pending('batch-3')
        posts = []

        def fake_post(base, token, node, updates, batch_id=None, meta=None):
            posts.append(batch_id)
            return 0, 'HTTP 500: down'

        self.agent.post_ingest = fake_post
        result = self.agent.run_cycle(None, 'http://station', 'tok', 'n1',
                                      interval=10, now=1000.0)
        self.assertEqual(result['failed'], 1)
        self.assertIn('HTTP 500', result['error'])
        self.assertTrue(path.exists())
        # second round inside the backoff window: drain is deferred (no retry),
        # but collection still runs (backoff only gates the drain retry)
        again = self.agent.run_cycle(None, 'http://station', 'tok', 'n1',
                                     interval=10, now=1005.0)
        self.assertTrue(again['deferred'])
        self.assertEqual(posts, ['batch-3'])  # no retry of batch-3
        self.assertEqual(len(list(self.state.glob('pending-*.json'))), 3)  # old + newly spooled

    def test_corrupt_pending_is_quarantined_and_does_not_wedge_drain(self):
        corrupt = self._pending('bad-1')
        corrupt.write_text('{not json', encoding='utf-8')
        good = self._pending('good-2')
        self.agent.post_ingest = mock.Mock(return_value=(5, ''))
        result = self.agent.drain_pending('http://station', 'tok', 'n1', self.state)
        # the corrupt file is renamed aside, the good file behind it still drains
        self.assertFalse(result['ok'])
        self.assertIn('quarantined', result['error'])
        self.assertFalse(corrupt.exists())
        self.assertTrue((self.state / 'corrupt-bad-1.json').exists())
        self.assertFalse(good.exists())  # drained despite the corrupt leader
        self.assertEqual(result['sent'], 1)

    def test_backlog_skips_query_stats(self):
        for i in range(3):
            self._pending(f'queued-{i}')
        self.agent._DRAIN_BACKOFF.update(failures=2, next_at=2000.0)
        self.agent.query_stats.side_effect = AssertionError('must not reset')
        result = self.agent.run_cycle(None, 'http://station', 'tok', 'n1',
                                      pending_max=3, interval=60, now=1000.0)
        self.assertTrue(result['skipped_collect'])
        self.assertEqual(result['backlog'], 3)
        self.assertEqual(len(list(self.state.glob('pending-*.json'))), 3)
        self.agent.query_stats.assert_not_called()

    # -- sharding & network --------------------------------------------------

    def test_shards_get_indexed_batch_ids(self):
        seen = []

        def fake_post(base, token, node, updates, batch_id=None, meta=None):
            seen.append((batch_id, len(updates)))
            return len(updates), ''

        self.agent.post_ingest = fake_post
        accepted, err = self.agent.send_updates(
            'http://station', 'tok', 'n1', self._updates(1200), 'base-id', 500)
        self.assertEqual(err, '')
        self.assertEqual(accepted, 1200)
        self.assertEqual(seen, [('base-id-0', 500), ('base-id-1', 500),
                                ('base-id-2', 200)])

    def test_post_failure_returns_error_not_exception(self):
        def boom(*args, **kwargs):
            raise OSError('network down')

        with mock.patch.object(urllib.request, 'urlopen', side_effect=boom):
            accepted, err = self.agent.post_ingest(
                'http://station', 'tok', 'n1', self._updates(1), batch_id='b')
        self.assertEqual(accepted, 0)
        self.assertIn('HTTP 0', err)
        self.assertIn('network down', err)

    def test_post_payload_carries_batch_id(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n=None):
                return b'{"ok": true, "accepted": 2, "skipped": []}'

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured['body'] = json.loads(req.data.decode('utf-8'))
            captured['timeout'] = timeout
            return Response()

        with mock.patch.object(urllib.request, 'urlopen', fake_urlopen):
            accepted, err = self.agent.post_ingest(
                'http://station', 'tok', 'n1', self._updates(2), batch_id='b-0')
        self.assertEqual((accepted, err), (2, ''))
        self.assertEqual(captured['body']['batch_id'], 'b-0')
        self.assertEqual(captured['timeout'], 15)


if __name__ == '__main__':
    unittest.main()
