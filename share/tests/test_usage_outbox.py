import json
import os
import sys
import tempfile
import unittest
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

# Keep this file runnable directly (``python3 tests/test_usage_outbox.py``)
# without requiring the caller to set PYTHONPATH=src.
SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import traffic_ingest
import usage_outbox


class UsageOutboxTests(unittest.TestCase):
    def test_default_off_does_not_enqueue(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(usage_outbox.enqueue_after_ingest(Path(td), 'entry-1', [{'user': 'mango', 'up': 1, 'down': 2}], 'b1'))
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_batch_id_is_deterministic_and_order_independent(self):
        left = usage_outbox.deterministic_batch_id('entry-1', [{'user': 'b', 'up': 2, 'down': 1}, {'user': 'a', 'up': 4, 'down': 3}], 'src-1')
        right = usage_outbox.deterministic_batch_id('entry-1', [{'user': 'a', 'up': 4, 'down': 3}, {'user': 'b', 'up': 2, 'down': 1}], 'src-1')
        self.assertEqual(left, right)

    def test_failed_delivery_keeps_batch_and_success_removes_it(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            path = usage_outbox.enqueue(directory, 'entry-1', [{'user': 'mango', 'up': 10, 'down': 20}], source_batch_id='src-1', now=1765584000)
            self.assertIsNotNone(path)
            cfg = usage_outbox.OutboxConfig(True, directory, 'http://pool', 'token')
            failed = usage_outbox.flush(cfg, post=lambda *_: (_ for _ in ()).throw(OSError('offline')))
            self.assertEqual((failed.delivered, failed.pending), (0, 1))
            self.assertTrue(path.exists())
            seen = []
            delivered = usage_outbox.flush(cfg, post=lambda _cfg, payload: seen.append(payload) or {'duplicate': False})
            self.assertEqual((delivered.delivered, delivered.pending), (1, 0))
            self.assertEqual(seen[0]['records'][0]['bytes_in'], 20)
            self.assertEqual(seen[0]['records'][0]['bytes_out'], 10)
            self.assertFalse(path.exists())

    def test_double_delivery_uses_same_batch_id(self):
        with tempfile.TemporaryDirectory() as td:
            path = usage_outbox.enqueue(Path(td), 'entry-1', [{'user': 'mango', 'up': 10, 'down': 20}], source_batch_id='src-1')
            payload = json.loads(path.read_text())
            self.assertEqual(payload['batch_id'], usage_outbox.deterministic_batch_id('entry-1', [{'user': 'mango', 'up': 10, 'down': 20}], 'src-1'))
            sent = []
            cfg = usage_outbox.OutboxConfig(True, Path(td), 'http://pool', 'token')
            usage_outbox.flush(cfg, post=lambda _cfg, body: sent.append(body) or {'duplicate': False})
            usage_outbox.enqueue(Path(td), 'entry-1', [{'user': 'mango', 'up': 10, 'down': 20}], source_batch_id='src-1')
            result = usage_outbox.flush(cfg, post=lambda _cfg, body: sent.append(body) or {'duplicate': True})
            self.assertEqual([item['batch_id'] for item in sent], [payload['batch_id'], payload['batch_id']])
            self.assertEqual((result.delivered, result.skipped, result.pending), (0, 1, 0))

    def test_successful_local_ingest_enqueues_without_changing_quota_semantics(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'SHARE_USAGE_OUTBOX': '1'}, clear=True):
            state = Path(td)
            users_path = state / 'users.json'
            users_path.write_text(json.dumps([{
                'username': 'mango', 'used_bytes': 7, 'reset_day': 1,
                'cycle_start': int(time.time()) + 86400,
            }]), encoding='utf-8')
            guard = type('Guard', (), {'skip': False})()

            def load(path):
                return json.loads(path.read_text(encoding='utf-8'))

            def save(path, rows):
                path.write_text(json.dumps(rows), encoding='utf-8')

            result = traffic_ingest.add_usage(
                users_path,
                [{'user': 'mango', 'up': 10, 'down': 20}],
                'entry-1',
                now=int(time.time()),
                batch_id='source-batch-1',
                load_fn=load,
                save_fn=save,
                locked_fn=lambda _path: nullcontext(),
                monthly_reset_fn=lambda _record, _now: False,
                snapshot_guard=guard,
            )
            self.assertEqual(result['accepted'], 1)
            self.assertEqual(load(users_path)[0]['used_bytes'], 37)
            queued = usage_outbox.pending_files(state / 'usage-outbox')
            self.assertEqual(len(queued), 1)
            self.assertEqual(json.loads(queued[0].read_text())['records'][0]['bytes_out'], 10)
            line = json.loads((state / 'traffic-ingest.log').read_text(encoding='utf-8').splitlines()[0])
            self.assertEqual(
                line['batch_id'],
                usage_outbox.deterministic_batch_id(
                    'entry-1', [{'user': 'mango', 'up': 10, 'down': 20}], 'source-batch-1'),
            )


if __name__ == '__main__':
    unittest.main()
